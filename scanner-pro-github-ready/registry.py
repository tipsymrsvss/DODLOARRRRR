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
