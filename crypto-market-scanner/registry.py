import html
import math
import os
from typing import Any, Callable, Dict, List, Optional
import requests


StrategyFunc = Callable[
    [str, List[list], str, Optional[List[list]], str, Dict[str, Any]],
    Optional[Dict[str, Any]],
]
AlertSenderFunc = Callable[[List[Dict[str, Any]], Dict[str, Any]], None]

STRATEGY_REGISTRY: Dict[str, StrategyFunc] = {}
ALERT_REGISTRY: Dict[str, AlertSenderFunc] = {}


def register_strategy(name: str) -> Callable[[StrategyFunc], StrategyFunc]:
    def decorator(func: StrategyFunc) -> StrategyFunc:
        STRATEGY_REGISTRY[name] = func
        return func
    return decorator


def register_alert(name: str) -> Callable[[AlertSenderFunc], AlertSenderFunc]:
    def decorator(func: AlertSenderFunc) -> AlertSenderFunc:
        ALERT_REGISTRY[name] = func
        return func
    return decorator


def get_strategy(name: str) -> StrategyFunc:
    if name not in STRATEGY_REGISTRY:
        raise KeyError(f"Unknown strategy: {name}")
    return STRATEGY_REGISTRY[name]


def get_alert(name: str) -> AlertSenderFunc:
    if name not in ALERT_REGISTRY:
        raise KeyError(f"Unknown alert sender: {name}")
    return ALERT_REGISTRY[name]


def resolve_telegram_credentials(
    cfg: Optional[Dict[str, Any]] = None,
    bot_token_env: str = "TELEGRAM_BOT_TOKEN",
    chat_id_env: str = "TELEGRAM_CHAT_ID",
) -> tuple[str, str]:
    cfg = cfg or {}
    token_env = cfg.get("bot_token_env", bot_token_env)
    chat_env = cfg.get("chat_id_env", chat_id_env)

    # Secrets are intentionally environment-only; never store credentials in config.
    bot_token = os.getenv(token_env, "").strip()
    chat_id = os.getenv(chat_env, "").strip()
    return bot_token, chat_id


def send_telegram_text(
    text: str,
    bot_token_env: str = "TELEGRAM_BOT_TOKEN",
    chat_id_env: str = "TELEGRAM_CHAT_ID",
    cfg: Optional[Dict[str, Any]] = None,
) -> None:
    bot_token, chat_id = resolve_telegram_credentials(
        cfg=cfg,
        bot_token_env=bot_token_env,
        chat_id_env=chat_id_env,
    )
    if not bot_token or not chat_id or not text:
        return

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for i in range(0, len(text), 3800):
        part = text[i : i + 3800]
        resp = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": part,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        resp.raise_for_status()


def compute_ema(values: List[float], period: int) -> List[float]:
    if len(values) < period or period <= 0:
        return []
    alpha = 2.0 / (period + 1.0)
    seed = sum(values[:period]) / float(period)
    emas = [seed]
    for price in values[period:]:
        emas.append((price - emas[-1]) * alpha + emas[-1])
    return emas


def compute_rsi(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) <= period:
        return None
    gains: List[float] = []
    losses: List[float] = []
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains[:period]) / float(period)
    avg_loss = sum(losses[:period]) / float(period)

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / float(period)
        avg_loss = (avg_loss * (period - 1) + losses[i]) / float(period)

    if avg_loss == 0.0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def compute_atr(ohlcv: List[list], period: int = 14) -> Optional[float]:
    if len(ohlcv) <= period:
        return None
    trs: List[float] = []
    for i in range(1, len(ohlcv)):
        high = float(ohlcv[i][2])
        low = float(ohlcv[i][3])
        prev_close = float(ohlcv[i - 1][4])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)

    atr = sum(trs[:period]) / float(period)
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / float(period)
    return atr


def _compute_adx_di(ohlcv: List[list], period: int = 14) -> Optional[tuple[float, float, float]]:
    """Return Wilder ADX, +DI and -DI from closed OHLCV candles."""
    if period <= 1 or len(ohlcv) < (2 * period + 2):
        return None

    tr_values: List[float] = []
    plus_dm: List[float] = []
    minus_dm: List[float] = []
    for i in range(1, len(ohlcv)):
        high, low = float(ohlcv[i][2]), float(ohlcv[i][3])
        prev_high, prev_low = float(ohlcv[i - 1][2]), float(ohlcv[i - 1][3])
        prev_close = float(ohlcv[i - 1][4])
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dm.append(up_move if up_move > down_move and up_move > 0 else 0.0)
        minus_dm.append(down_move if down_move > up_move and down_move > 0 else 0.0)
        tr_values.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))

    tr_s = sum(tr_values[:period])
    plus_s = sum(plus_dm[:period])
    minus_s = sum(minus_dm[:period])
    dx_values: List[float] = []
    last_plus_di = last_minus_di = 0.0

    for i in range(period - 1, len(tr_values)):
        if i >= period:
            tr_s = tr_s - (tr_s / period) + tr_values[i]
            plus_s = plus_s - (plus_s / period) + plus_dm[i]
            minus_s = minus_s - (minus_s / period) + minus_dm[i]
        if tr_s <= 0:
            continue
        last_plus_di = 100.0 * plus_s / tr_s
        last_minus_di = 100.0 * minus_s / tr_s
        denom = last_plus_di + last_minus_di
        dx_values.append(100.0 * abs(last_plus_di - last_minus_di) / denom if denom else 0.0)

    if len(dx_values) < period:
        return None
    adx = sum(dx_values[:period]) / period
    for dx in dx_values[period:]:
        adx = ((adx * (period - 1)) + dx) / period
    return adx, last_plus_di, last_minus_di


def format_price(value: float) -> str:
    if value <= 0 or not math.isfinite(value):
        return "0"
    if value >= 100:
        return f"{value:.2f}"
    if value >= 1:
        return f"{value:.4f}"
    return f"{value:.6f}"


def format_signal_message(signal: Dict[str, Any]) -> str:
    symbol = signal.get("symbol", "UNKNOWN")
    side = signal.get("side", "SIGNAL")
    timeframe = signal.get("timeframe", "")
    htf = signal.get("htf_timeframe", "")
    price = signal.get("price")
    sl = signal.get("stop_loss")
    tp = signal.get("take_profit")
    rr = signal.get("rr")
    rsi = signal.get("rsi")
    vol_ratio = signal.get("vol_ratio")
    reason = signal.get("reason", "")

    # Escape every externally sourced string because Telegram uses HTML parse mode.
    lines = [f"<b>{html.escape(str(side))}</b> | <code>{html.escape(str(symbol))}</code>"]
    if timeframe:
        tf_label = f"{timeframe} (HTF: {htf})" if htf else timeframe
        lines.append(f"TF: <code>{html.escape(str(tf_label))}</code>")
    if isinstance(price, (int, float)):
        lines.append(f"Entry: <code>{format_price(float(price))}</code>")
    if isinstance(sl, (int, float)):
        lines.append(f"SL: <code>{format_price(float(sl))}</code>")
    if isinstance(tp, (int, float)):
        lines.append(f"TP: <code>{format_price(float(tp))}</code>")
    if isinstance(rr, (int, float)):
        lines.append(f"R:R: <code>1:{float(rr):.1f}</code>")
    if isinstance(rsi, (int, float)):
        lines.append(f"RSI: <code>{float(rsi):.1f}</code>")
    if isinstance(vol_ratio, (int, float)):
        lines.append(f"Vol Ratio: <code>{float(vol_ratio):.2f}x</code>")
    if reason:
        lines.append(f"Reason: {html.escape(str(reason))}")
    return "\n".join(lines)


def _htf_bias(htf_ohlcv: Optional[List[list]], htf_ema_period: int) -> Optional[str]:
    if not htf_ohlcv or len(htf_ohlcv) < htf_ema_period + 2:
        return "NEUTRAL"
    closed_htf = htf_ohlcv[:-1]
    closes = [float(r[4]) for r in closed_htf]
    ema_series = compute_ema(closes, htf_ema_period)
    if not ema_series:
        return None
    last_close = closes[-1]
    last_ema = ema_series[-1]
    if last_close > last_ema:
        return "LONG"
    if last_close < last_ema:
        return "SHORT"
    return "NEUTRAL"


@register_strategy("htf_ema_rsi_atr")
def htf_ema_rsi_atr(
    symbol: str,
    ohlcv: List[list],
    timeframe: str,
    htf_ohlcv: Optional[List[list]],
    htf_timeframe: str,
    params: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    fast_period = int(params.get("fast_ema", 12))
    slow_period = int(params.get("slow_ema", 34))
    trend_period = int(params.get("trend_ema", 100))
    htf_ema_period = int(params.get("htf_ema_period", 50))
    rsi_period = int(params.get("rsi_period", 14))
    rsi_long_min = float(params.get("rsi_long_min", 52.0))
    rsi_long_max = float(params.get("rsi_long_max", 72.0))
    rsi_short_min = float(params.get("rsi_short_min", 28.0))
    rsi_short_max = float(params.get("rsi_short_max", 48.0))
    vol_period = int(params.get("vol_period", 20))
    vol_mult = float(params.get("vol_mult", 1.6))
    atr_period = int(params.get("atr_period", 14))
    sl_atr_mult = float(params.get("sl_atr_mult", 1.5))
    tp_atr_mult = float(params.get("tp_atr_mult", 3.0))
    min_atr_pct = float(params.get("min_atr_pct", 0.15))

    min_candles = max(trend_period + 6, slow_period + 6, rsi_period + 6, atr_period + 6, vol_period + 6)
    if len(ohlcv) < min_candles:
        return None

    closed_candles = ohlcv[:-1]
    closes = [float(r[4]) for r in closed_candles]
    volumes = [float(r[5]) for r in closed_candles]

    fast_series = compute_ema(closes, fast_period)
    slow_series = compute_ema(closes, slow_period)
    trend_series = compute_ema(closes, trend_period)
    if len(fast_series) < 2 or len(slow_series) < 2 or not trend_series:
        return None

    rsi_val = compute_rsi(closes, rsi_period)
    atr_val = compute_atr(closed_candles, atr_period)
    if rsi_val is None or atr_val is None or atr_val <= 0:
        return None

    avg_vol = sum(volumes[-vol_period - 1 : -1]) / float(vol_period)
    curr_vol = volumes[-1]
    if avg_vol <= 0:
        return None

    vol_ratio = curr_vol / avg_vol
    if vol_ratio < vol_mult:
        return None

    entry_price = closes[-1]
    if entry_price <= 0:
        return None

    atr_pct = (atr_val / entry_price) * 100.0
    if atr_pct < min_atr_pct:
        return None

    bias = _htf_bias(htf_ohlcv, htf_ema_period)
    last_ts = closed_candles[-1][0]

    prev_fast, curr_fast = fast_series[-2], fast_series[-1]
    prev_slow, curr_slow = slow_series[-2], slow_series[-1]
    curr_trend = trend_series[-1]

    rr = (tp_atr_mult / sl_atr_mult) if sl_atr_mult > 0 else 0.0

    long_ok = (
        bias in ("LONG", "NEUTRAL")
        and (prev_fast <= prev_slow and curr_fast > curr_slow)
        and (entry_price > curr_trend and curr_fast > curr_trend)
        and (rsi_long_min <= rsi_val <= rsi_long_max)
    )
    if long_ok:
        return {
            "symbol": symbol,
            "side": "LONG",
            "timeframe": timeframe,
            "htf_timeframe": htf_timeframe,
            "price": entry_price,
            "stop_loss": entry_price - (atr_val * sl_atr_mult),
            "take_profit": entry_price + (atr_val * tp_atr_mult),
            "rr": rr,
            "rsi": rsi_val,
            "vol_ratio": vol_ratio,
            "timestamp": last_ts,
            "reason": f"HTF {bias} + EMA {fast_period}/{slow_period} cross + EMA {trend_period}",
        }

    short_ok = (
        bias in ("SHORT", "NEUTRAL")
        and (prev_fast >= prev_slow and curr_fast < curr_slow)
        and (entry_price < curr_trend and curr_fast < curr_trend)
        and (rsi_short_min <= rsi_val <= rsi_short_max)
    )
    if short_ok:
        return {
            "symbol": symbol,
            "side": "SHORT",
            "timeframe": timeframe,
            "htf_timeframe": htf_timeframe,
            "price": entry_price,
            "stop_loss": entry_price + (atr_val * sl_atr_mult),
            "take_profit": entry_price - (atr_val * tp_atr_mult),
            "rr": rr,
            "rsi": rsi_val,
            "vol_ratio": vol_ratio,
            "timestamp": last_ts,
            "reason": f"HTF {bias} + EMA {fast_period}/{slow_period} cross + EMA {trend_period}",
        }

    return None


@register_strategy("htf_ema_rsi_atr_v2")
def htf_ema_rsi_atr_v2(
    symbol: str,
    ohlcv: List[list],
    timeframe: str,
    htf_ohlcv: Optional[List[list]],
    htf_timeframe: str,
    params: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    fast_period = int(params.get("fast_ema", 9))
    slow_period = int(params.get("slow_ema", 21))
    trend_period = int(params.get("trend_ema", 100))
    htf_ema_period = int(params.get("htf_ema_period", 50))
    rsi_period = int(params.get("rsi_period", 14))
    rsi_long_min = float(params.get("rsi_long_min", 50.0))
    rsi_long_max = float(params.get("rsi_long_max", 70.0))
    rsi_short_min = float(params.get("rsi_short_min", 30.0))
    rsi_short_max = float(params.get("rsi_short_max", 50.0))
    vol_period = int(params.get("vol_period", 20))
    vol_mult = float(params.get("vol_mult", 1.4))
    atr_period = int(params.get("atr_period", 14))
    sl_atr_mult = float(params.get("sl_atr_mult", 1.5))
    tp_atr_mult = float(params.get("tp_atr_mult", 3.0))
    min_atr_pct = float(params.get("min_atr_pct", 0.18))
    max_body_atr_mult = float(params.get("max_body_atr_mult", 2.0))
    max_ext_atr_mult = float(params.get("max_ext_atr_mult", 2.2))
    lookback_swings = int(params.get("lookback_swings", 10))
    require_trend_slope = bool(params.get("require_trend_slope", True))
    min_close_location = float(params.get("min_close_location", 0.65))
    max_vol_ratio = float(params.get("max_vol_ratio", 5.0))

    min_candles = max(
        trend_period + 6,
        slow_period + 6,
        rsi_period + 6,
        atr_period + 6,
        vol_period + 6,
        lookback_swings + 4,
    )
    if len(ohlcv) < min_candles:
        return None

    closed_candles = ohlcv[:-1]
    opens = [float(r[1]) for r in closed_candles]
    highs = [float(r[2]) for r in closed_candles]
    lows = [float(r[3]) for r in closed_candles]
    closes = [float(r[4]) for r in closed_candles]
    volumes = [float(r[5]) for r in closed_candles]

    fast_series = compute_ema(closes, fast_period)
    slow_series = compute_ema(closes, slow_period)
    trend_series = compute_ema(closes, trend_period)
    if len(fast_series) < 2 or len(slow_series) < 2 or not trend_series:
        return None

    rsi_val = compute_rsi(closes, rsi_period)
    atr_val = compute_atr(closed_candles, atr_period)
    if rsi_val is None or atr_val is None or atr_val <= 0:
        return None

    avg_vol = sum(volumes[-vol_period - 1 : -1]) / float(vol_period)
    curr_vol = volumes[-1]
    if avg_vol <= 0:
        return None

    vol_ratio = curr_vol / avg_vol
    if vol_ratio < vol_mult or vol_ratio > max_vol_ratio:
        return None

    entry_price = closes[-1]
    open_price = opens[-1]
    if entry_price <= 0:
        return None

    atr_pct = (atr_val / entry_price) * 100.0
    if atr_pct < min_atr_pct:
        return None

    candle_body = abs(entry_price - open_price)
    if candle_body > (atr_val * max_body_atr_mult):
        return None

    recent_high = max(highs[-lookback_swings - 1 : -1])
    recent_low = min(lows[-lookback_swings - 1 : -1])

    bias = _htf_bias(htf_ohlcv, htf_ema_period)
    last_ts = closed_candles[-1][0]

    prev_fast, curr_fast = fast_series[-2], fast_series[-1]
    prev_slow, curr_slow = slow_series[-2], slow_series[-1]
    curr_trend = trend_series[-1]

    max_ext_dist = atr_val * max_ext_atr_mult
    not_overextended_long = (entry_price - curr_slow) <= max_ext_dist
    not_overextended_short = (curr_slow - entry_price) <= max_ext_dist
    candle_range = max(highs[-1] - lows[-1], 1e-12)
    close_location = (entry_price - lows[-1]) / candle_range
    trend_slope_long = (not require_trend_slope) or (trend_series[-1] > trend_series[-2])
    trend_slope_short = (not require_trend_slope) or (trend_series[-1] < trend_series[-2])

    ema_bull_align = (
        (prev_fast <= prev_slow and curr_fast > curr_slow)
        or (curr_fast > curr_slow and closes[-2] <= slow_series[-2] and entry_price > curr_slow)
    )
    ema_bear_align = (
        (prev_fast >= prev_slow and curr_fast < curr_slow)
        or (curr_fast < curr_slow and closes[-2] >= slow_series[-2] and entry_price < curr_slow)
    )

    rr = (tp_atr_mult / sl_atr_mult) if sl_atr_mult > 0 else 0.0

    long_ok = (
        bias == "LONG"
        and ema_bull_align
        and not_overextended_long
        and entry_price > curr_trend
        and curr_fast > curr_trend
        and trend_slope_long
        and close_location >= min_close_location
        and entry_price > recent_high
        and (rsi_long_min <= rsi_val <= rsi_long_max)
    )
    if long_ok:
        return {
            "symbol": symbol,
            "side": "LONG",
            "timeframe": timeframe,
            "htf_timeframe": htf_timeframe,
            "price": entry_price,
            "stop_loss": entry_price - (atr_val * sl_atr_mult),
            "take_profit": entry_price + (atr_val * tp_atr_mult),
            "rr": rr,
            "rsi": rsi_val,
            "vol_ratio": vol_ratio,
            "timestamp": last_ts,
            "reason": f"HTF LONG + EMA {fast_period}/{slow_period} + SwingHigh break + EMA {trend_period}",
        }

    short_ok = (
        bias == "SHORT"
        and ema_bear_align
        and not_overextended_short
        and entry_price < curr_trend
        and curr_fast < curr_trend
        and trend_slope_short
        and close_location <= (1.0 - min_close_location)
        and entry_price < recent_low
        and (rsi_short_min <= rsi_val <= rsi_short_max)
    )
    if short_ok:
        return {
            "symbol": symbol,
            "side": "SHORT",
            "timeframe": timeframe,
            "htf_timeframe": htf_timeframe,
            "price": entry_price,
            "stop_loss": entry_price + (atr_val * sl_atr_mult),
            "take_profit": entry_price - (atr_val * tp_atr_mult),
            "rr": rr,
            "rsi": rsi_val,
            "vol_ratio": vol_ratio,
            "timestamp": last_ts,
            "reason": f"HTF SHORT + EMA {fast_period}/{slow_period} + SwingLow break + EMA {trend_period}",
        }

    return None


@register_strategy("htf_ema_rsi_atr_v3")
def htf_ema_rsi_atr_v3(
    symbol: str,
    ohlcv: List[list],
    timeframe: str,
    htf_ohlcv: Optional[List[list]],
    htf_timeframe: str,
    params: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Trend-continuation breakout strategy with ADX/DI and risk filters."""
    fast_period = int(params.get("fast_ema", 9))
    slow_period = int(params.get("slow_ema", 21))
    trend_period = int(params.get("trend_ema", 100))
    htf_period = int(params.get("htf_ema_period", 50))
    rsi_period = int(params.get("rsi_period", 14))
    atr_period = int(params.get("atr_period", 14))
    adx_period = int(params.get("adx_period", 14))
    vol_period = int(params.get("vol_period", 20))
    lookback = int(params.get("lookback_swings", 8))

    rsi_long_min = float(params.get("rsi_long_min", 52.0))
    rsi_long_max = float(params.get("rsi_long_max", 68.0))
    rsi_short_min = float(params.get("rsi_short_min", 32.0))
    rsi_short_max = float(params.get("rsi_short_max", 48.0))
    min_adx = float(params.get("min_adx", 20.0))
    min_di_gap = float(params.get("min_di_gap", 3.0))
    min_vol_ratio = float(params.get("min_vol_ratio", 1.2))
    max_vol_ratio = float(params.get("max_vol_ratio", 3.5))
    min_atr_pct = float(params.get("min_atr_pct", 0.12))
    max_body_atr = float(params.get("max_body_atr_mult", 1.5))
    max_extension_atr = float(params.get("max_ext_atr_mult", 1.5))
    min_close_location = float(params.get("min_close_location", 0.70))
    breakout_buffer_atr = float(params.get("breakout_buffer_atr", 0.05))
    min_stop_atr = float(params.get("min_stop_atr", 1.25))
    max_stop_atr = float(params.get("max_stop_atr", 2.5))
    target_rr = float(params.get("target_rr", 2.2))

    min_base = max(trend_period + 6, slow_period + 6, rsi_period + 6,
                   atr_period + 6, adx_period * 2 + 6, vol_period + 6, lookback + 4)
    if len(ohlcv) < min_base or not htf_ohlcv or len(htf_ohlcv) < htf_period + 6:
        return None

    # The scanner/backtester appends the currently forming candle; exclude it.
    candles = ohlcv[:-1]
    htf_closed = htf_ohlcv[:-1]
    opens = [float(r[1]) for r in candles]
    highs = [float(r[2]) for r in candles]
    lows = [float(r[3]) for r in candles]
    closes = [float(r[4]) for r in candles]
    volumes = [float(r[5]) for r in candles]
    price = closes[-1]
    if price <= 0:
        return None

    fast = compute_ema(closes, fast_period)
    slow = compute_ema(closes, slow_period)
    trend = compute_ema(closes, trend_period)
    htf_closes = [float(r[4]) for r in htf_closed]
    htf_ema = compute_ema(htf_closes, htf_period)
    rsi = compute_rsi(closes, rsi_period)
    atr = compute_atr(candles, atr_period)
    adx_data = _compute_adx_di(candles, adx_period)
    if (len(fast) < 4 or len(slow) < 4 or len(trend) < 4 or len(htf_ema) < 4
            or rsi is None or atr is None or atr <= 0 or adx_data is None):
        return None

    adx, plus_di, minus_di = adx_data
    if adx < min_adx:
        return None

    avg_vol = sum(volumes[-vol_period - 1:-1]) / float(vol_period)
    if avg_vol <= 0:
        return None
    vol_ratio = volumes[-1] / avg_vol
    if not min_vol_ratio <= vol_ratio <= max_vol_ratio:
        return None

    atr_pct = atr / price * 100.0
    if atr_pct < min_atr_pct:
        return None
    if abs(closes[-1] - opens[-1]) > atr * max_body_atr:
        return None

    # Require directional higher-timeframe trend, including a rising/falling EMA.
    htf_up = htf_closes[-1] > htf_ema[-1] and htf_ema[-1] > htf_ema[-4]
    htf_down = htf_closes[-1] < htf_ema[-1] and htf_ema[-1] < htf_ema[-4]
    trend_up = trend[-1] > trend[-4]
    trend_down = trend[-1] < trend[-4]

    recent_high = max(highs[-lookback - 1:-1])
    recent_low = min(lows[-lookback - 1:-1])
    candle_range = max(highs[-1] - lows[-1], 1e-12)
    close_location = (price - lows[-1]) / candle_range
    extension_long = price - slow[-1]
    extension_short = slow[-1] - price
    if target_rr <= 0 or min_stop_atr <= 0 or max_stop_atr < min_stop_atr:
        return None

    # Long: aligned trend + strong positive directional movement + confirmed close breakout.
    long_ok = (
        htf_up and trend_up and price > trend[-1] and fast[-1] > slow[-1] > trend[-1]
        and plus_di >= minus_di + min_di_gap and rsi_long_min <= rsi <= rsi_long_max
        and price > recent_high + atr * breakout_buffer_atr
        and close_location >= min_close_location
        and 0 <= extension_long <= atr * max_extension_atr
    )
    if long_ok:
        stop = min(price - atr * min_stop_atr, recent_low - atr * 0.10)
        stop_dist = price - stop
        if min_stop_atr * atr <= stop_dist <= max_stop_atr * atr:
            return {
                "symbol": symbol, "side": "LONG", "timeframe": timeframe,
                "htf_timeframe": htf_timeframe, "price": price,
                "stop_loss": stop, "take_profit": price + stop_dist * target_rr,
                "rr": target_rr, "rsi": rsi, "adx": adx, "vol_ratio": vol_ratio,
                "timestamp": candles[-1][0],
                "reason": f"V3 HTF uptrend + ADX {adx:.1f} + DI+ + confirmed swing breakout",
            }

    # Short: exact directional mirror of the long setup.
    short_ok = (
        htf_down and trend_down and price < trend[-1] and fast[-1] < slow[-1] < trend[-1]
        and minus_di >= plus_di + min_di_gap and rsi_short_min <= rsi <= rsi_short_max
        and price < recent_low - atr * breakout_buffer_atr
        and close_location <= (1.0 - min_close_location)
        and 0 <= extension_short <= atr * max_extension_atr
    )
    if short_ok:
        stop = max(price + atr * min_stop_atr, recent_high + atr * 0.10)
        stop_dist = stop - price
        if min_stop_atr * atr <= stop_dist <= max_stop_atr * atr:
            return {
                "symbol": symbol, "side": "SHORT", "timeframe": timeframe,
                "htf_timeframe": htf_timeframe, "price": price,
                "stop_loss": stop, "take_profit": price - stop_dist * target_rr,
                "rr": target_rr, "rsi": rsi, "adx": adx, "vol_ratio": vol_ratio,
                "timestamp": candles[-1][0],
                "reason": f"V3 HTF downtrend + ADX {adx:.1f} + DI- + confirmed swing breakdown",
            }
    return None


@register_alert("console")
def console_alert(signals: List[Dict[str, Any]], cfg: Dict[str, Any]) -> None:
    for sig in signals:
        print(format_signal_message(sig))
        print("-" * 32)


@register_alert("telegram")
def telegram_alert(signals: List[Dict[str, Any]], cfg: Dict[str, Any]) -> None:
    if not signals:
        return
    bot_token, chat_id = resolve_telegram_credentials(cfg=cfg)
    if not bot_token or not chat_id:
        return

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    batch_messages = bool(cfg.get("batch_messages", True))

    if batch_messages and len(signals) > 1:
        chunk: List[str] = []
        current_len = 0
        for sig in signals:
            part = format_signal_message(sig)
            if current_len + len(part) + 8 > 3800 and chunk:
                resp = requests.post(
                    url,
                    json={
                        "chat_id": chat_id,
                        "text": "\n\n".join(chunk),
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                    timeout=15,
                )
                resp.raise_for_status()
                chunk = []
                current_len = 0
            chunk.append(part)
            current_len += len(part) + 2

        if chunk:
            resp = requests.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": "\n\n".join(chunk),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            resp.raise_for_status()
        return

    for sig in signals:
        resp = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": format_signal_message(sig),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        resp.raise_for_status()
