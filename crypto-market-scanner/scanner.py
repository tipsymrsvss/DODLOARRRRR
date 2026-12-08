import asyncio
import json
import math
import os
import time
from typing import Any, Dict, List, Optional, Set
import ccxt.async_support as ccxt_async
import yaml

from registry import get_alert, get_strategy, send_telegram_text


def load_config(path: str = "config.yaml") -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_seen_signals(path: str) -> Set[str]:
    if not path or not os.path.exists(path):
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return {str(item) for item in data}
    except Exception as exc:
        print(f"[WARN] Failed loading state file {path}: {exc}")
    return set()


def save_seen_signals(path: str, seen: Set[str], max_items: int = 8000) -> None:
    if not path:
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    trimmed = sorted(list(seen))[-max_items:]
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def build_exchange(exchange_cfg: Dict[str, Any]):
    exchange_id = exchange_cfg.get("id", "kucoinfutures")
    only_swap = bool(exchange_cfg.get("only_swap", True))
    exchange_cls = getattr(ccxt_async, exchange_id)
    options: Dict[str, Any] = {}
    if only_swap and exchange_id not in ("kucoinfutures",):
        options["defaultType"] = "swap"
    return exchange_cls({
        "enableRateLimit": True,
        "options": options,
    })


async def fetch_with_retry_async(
    coro_factory,
    retries: int = 3,
    retry_delay_sec: float = 0.6,
):
    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            return await coro_factory()
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(retry_delay_sec * attempt)
    if last_exc is not None:
        raise last_exc
    return None


def _extract_quote_volume(ticker: Dict[str, Any], market: Dict[str, Any]) -> float:
    for key in ("quoteVolume", "turnover"):
        val = ticker.get(key)
        if val is not None:
            try:
                fval = float(val)
                if math.isfinite(fval) and fval > 0:
                    return fval
            except (TypeError, ValueError):
                pass

    last_price = ticker.get("last")
    base_vol = ticker.get("baseVolume")
    if last_price is not None and base_vol is not None:
        try:
            cs = float(market.get("contractSize") or 1.0)
            qvol = float(last_price) * float(base_vol) * cs
            if math.isfinite(qvol) and qvol > 0:
                return qvol
        except (TypeError, ValueError):
            pass
    return 0.0


async def get_candidate_symbols(exchange, exchange_cfg: Dict[str, Any]) -> List[str]:
    quote = exchange_cfg.get("quote", "USDT")
    min_vol = float(exchange_cfg.get("min_quote_volume_24h", 1_500_000.0))
    only_swap = bool(exchange_cfg.get("only_swap", True))
    max_symbols = exchange_cfg.get("max_symbols")
    blacklist = {str(s).upper() for s in exchange_cfg.get("blacklist", [])}
    retries = int(exchange_cfg.get("retries", 3))
    retry_delay = float(exchange_cfg.get("retry_delay_sec", 0.6))

    markets = await fetch_with_retry_async(exchange.load_markets, retries=retries, retry_delay_sec=retry_delay)
    tickers: Dict[str, Any] = {}
    if exchange.has.get("fetchTickers"):
        try:
            tickers = await fetch_with_retry_async(exchange.fetch_tickers, retries=retries, retry_delay_sec=retry_delay) or {}
        except Exception as exc:
            print(f"[WARN] fetch_tickers failed, fallback to market volume: {exc}")
            tickers = {}

    ranked: List[tuple[str, float]] = []
    for symbol, market in (markets or {}).items():
        if symbol.upper() in blacklist:
            continue
        if market.get("active") is False:
            continue
        if market.get("quote") != quote:
            continue
        # only_swap means perpetual swaps; exclude dated linear futures.
        if only_swap and not market.get("swap"):
            continue

        ticker = tickers.get(symbol) or {}
        vol_quote = _extract_quote_volume(ticker, market)
        if vol_quote >= min_vol:
            ranked.append((symbol, vol_quote))

    ranked.sort(key=lambda item: item[1], reverse=True)
    symbols = [symbol for symbol, _ in ranked]
    if max_symbols is not None:
        return symbols[: int(max_symbols)]
    return symbols


def dispatch_alerts(signals: List[Dict[str, Any]], alert_cfgs: List[Dict[str, Any]]) -> None:
    if not signals:
        return
    for alert_cfg in alert_cfgs:
        if not alert_cfg.get("enabled", True):
            continue
        name = alert_cfg.get("name")
        if not name:
            continue
        try:
            sender = get_alert(name)
            sender(signals, alert_cfg)
        except Exception as exc:
            print(f"[WARN] Alert {name} failed: {exc}")


def send_execution_log(
    scanner_cfg: Dict[str, Any],
    alert_cfgs: List[Dict[str, Any]],
    symbol_count: int,
    signal_count: int,
    elapsed_sec: float,
    errors: List[str],
) -> None:
    send_heartbeat = bool(scanner_cfg.get("send_heartbeat", True))
    log_errors = bool(scanner_cfg.get("log_errors_to_telegram", True))

    if not send_heartbeat and not (log_errors and errors):
        return

    tg_cfg = next((a for a in alert_cfgs if a.get("name") == "telegram" and a.get("enabled", True)), None)
    if not tg_cfg:
        return

    token_env = tg_cfg.get("bot_token_env", "TELEGRAM_BOT_TOKEN")
    chat_env = tg_cfg.get("chat_id_env", "TELEGRAM_CHAT_ID")
    timeframe = scanner_cfg.get("timeframe", "15m")

    lines = [
        "<b>Scanner Log</b>",
        f"TF: <code>{timeframe}</code> | Symbols: <code>{symbol_count}</code>",
        f"Signals: <code>{signal_count}</code> | Duration: <code>{elapsed_sec:.2f}s</code>",
    ]

    if log_errors and errors:
        lines.append(f"Errors: <code>{len(errors)}</code>")
        for err in errors[:5]:
            lines.append(f"• <code>{err[:140]}</code>")

    try:
        send_telegram_text(
            "\n".join(lines),
            bot_token_env=token_env,
            chat_id_env=chat_env,
            cfg=tg_cfg,
        )
    except Exception as exc:
        print(f"[WARN] Failed sending log to Telegram: {exc}")


async def run_from_config_async(config_path: str = "config.yaml") -> List[Dict[str, Any]]:
    started_at = time.perf_counter()
    cfg = load_config(config_path)
    exchange_cfg = cfg.get("exchange", {})
    scanner_cfg = cfg.get("scanner", {})
    alert_cfgs = cfg.get("alerts", [])

    timeframe = scanner_cfg.get("timeframe", "15m")
    htf_timeframe = scanner_cfg.get("htf_timeframe", "1h")
    ohlcv_limit = int(scanner_cfg.get("ohlcv_limit", 220))
    htf_limit = int(scanner_cfg.get("htf_limit", 120))
    state_file = scanner_cfg.get("state_file", "seen_signals.json")

    concurrency = max(1, int(exchange_cfg.get("concurrency", 5)))
    delay_sec = float(exchange_cfg.get("delay_sec", 0.12))
    retries = int(exchange_cfg.get("retries", 3))
    retry_delay = float(exchange_cfg.get("retry_delay_sec", 0.6))

    seen_signals = load_seen_signals(state_file)
    strategy_entries = []
    for entry in scanner_cfg.get("strategies", []):
        name = entry.get("name")
        if not name:
            continue
        params = entry.get("params", {}) or {}
        if not isinstance(params, dict):
            raise ValueError(f"Strategy params must be a mapping: {name}")
        strategy_entries.append((name, get_strategy(name), params))
    if not strategy_entries:
        raise ValueError("No valid strategies configured under scanner.strategies")

    exchange = build_exchange(exchange_cfg)
    emitted: List[Dict[str, Any]] = []
    errors: List[str] = []
    symbols: List[str] = []
    sem = asyncio.Semaphore(concurrency)

    try:
        symbols = await get_candidate_symbols(exchange, exchange_cfg)

        async def process_symbol(symbol: str) -> None:
            async with sem:
                try:
                    ohlcv = await fetch_with_retry_async(
                        lambda s=symbol: exchange.fetch_ohlcv(s, timeframe=timeframe, limit=ohlcv_limit),
                        retries=retries,
                        retry_delay_sec=retry_delay,
                    )
                    if not ohlcv:
                        return

                    htf_ohlcv: Optional[List[list]] = None
                    if htf_timeframe:
                        htf_ohlcv = await fetch_with_retry_async(
                            lambda s=symbol: exchange.fetch_ohlcv(s, timeframe=htf_timeframe, limit=htf_limit),
                            retries=retries,
                            retry_delay_sec=retry_delay,
                        )

                    # Strategies exclude the currently-forming candle internally.
                    # Reject malformed market data before evaluating indicators.
                    if len(ohlcv) < 10 or any(len(row) < 6 for row in ohlcv):
                        return
                    if any(float(row[2]) < float(row[3]) for row in ohlcv):
                        raise ValueError("Malformed OHLCV: high below low")

                    for strat_name, strat_fn, strat_params in strategy_entries:
                        sig = strat_fn(symbol, ohlcv, timeframe, htf_ohlcv, htf_timeframe, strat_params)
                        if not sig:
                            continue
                        required = ("side", "price", "stop_loss", "take_profit", "timestamp")
                        if any(key not in sig for key in required):
                            raise ValueError(f"{strat_name} returned an incomplete signal")
                        if sig["side"] not in ("LONG", "SHORT"):
                            raise ValueError(f"{strat_name} returned invalid side: {sig['side']}")
                        price, stop, target = map(float, (sig["price"], sig["stop_loss"], sig["take_profit"]))
                        if not all(math.isfinite(x) and x > 0 for x in (price, stop, target)):
                            raise ValueError(f"{strat_name} returned invalid price levels")
                        if sig["side"] == "LONG" and not stop < price < target:
                            raise ValueError(f"{strat_name} returned invalid LONG SL/TP geometry")
                        if sig["side"] == "SHORT" and not target < price < stop:
                            raise ValueError(f"{strat_name} returned invalid SHORT SL/TP geometry")

                        candle_ts = sig.get("timestamp", ohlcv[-1][0])
                        side = sig.get("side", "SIGNAL")
                        dedup_key = f"{symbol}:{timeframe}:{strat_name}:{candle_ts}:{side}"

                        if dedup_key not in seen_signals:
                            seen_signals.add(dedup_key)
                            emitted.append(sig)
                except Exception as exc:
                    msg = f"{symbol}: {exc}"
                    errors.append(msg)
                    print(f"[WARN] {msg}")
                finally:
                    if delay_sec > 0:
                        await asyncio.sleep(delay_sec)

        await asyncio.gather(*(process_symbol(sym) for sym in symbols))
        dispatch_alerts(emitted, alert_cfgs)
        save_seen_signals(state_file, seen_signals)
    finally:
        await exchange.close()

    elapsed = time.perf_counter() - started_at
    print(f"[INFO] Scanned {len(symbols)} symbols | Signals: {len(emitted)} | Errors: {len(errors)} | Time: {elapsed:.2f}s")
    send_execution_log(
        scanner_cfg=scanner_cfg,
        alert_cfgs=alert_cfgs,
        symbol_count=len(symbols),
        signal_count=len(emitted),
        elapsed_sec=elapsed,
        errors=errors,
    )
    return emitted


def main() -> None:
    asyncio.run(run_from_config_async("config.yaml"))


if __name__ == "__main__":
    main()
