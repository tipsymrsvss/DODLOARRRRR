"""Walk-forward, candle-based backtest for the configured scanner strategies.

Examples:
  python backtest.py --symbols BTC/USDT:USDT ETH/USDT:USDT --days 180
  python backtest.py --top 20 --days 365 --capital 1000 --risk 0.01

Entries occur at the next candle open. Fees and adverse slippage are charged on
both sides. If SL and TP are both touched in one candle, SL wins (conservative).
This is research tooling, not an execution simulator or profit guarantee.
"""
from __future__ import annotations
import argparse
import asyncio
import csv
import json
import math
import os
from datetime import datetime, timezone
from typing import Any

import ccxt.async_support as ccxt
import yaml
from registry import get_strategy

DAY_MS = 86_400_000


def tf_ms(tf: str) -> int:
    units = {"m": 60_000, "h": 3_600_000, "d": DAY_MS, "w": 604_800_000}
    if not isinstance(tf, str) or len(tf) < 2 or tf[-1] not in units:
        raise ValueError(f"Unsupported timeframe: {tf}")
    n = int(tf[:-1])
    if n <= 0:
        raise ValueError(f"Invalid timeframe: {tf}")
    return n * units[tf[-1]]


async def fetch_history(exchange: Any, symbol: str, timeframe: str, since: int,
                        until: int, limit: int = 1000) -> list[list]:
    step, rows, cursor = tf_ms(timeframe), [], since
    while cursor < until:
        batch = await exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=limit)
        if not batch:
            break
        last_ts = rows[-1][0] if rows else -1
        batch = [r for r in batch if last_ts < r[0] < until]
        if not batch:
            break
        rows.extend(batch)
        next_cursor = rows[-1][0] + step
        if next_cursor <= cursor:
            raise RuntimeError(f"OHLCV pagination stalled for {symbol} {timeframe}")
        cursor = next_cursor
        # Some exchanges cap the returned page below the requested limit.
        # Continue until the cursor reaches `until` or the endpoint stops advancing.
    # Remove duplicates and malformed rows while preserving chronology.
    unique = {int(r[0]): r for r in rows if len(r) >= 6 and all(math.isfinite(float(x)) for x in r[:6])}
    return [unique[k] for k in sorted(unique)]


def make_trade(symbol: str, strategy: str, side: str, signal_candle: list,
               entry_bar: list, signal: dict, base_ms: int,
               fee: float, slippage: float, max_bars: int,
               candles: list[list], entry_index: int) -> dict:
    raw_entry = float(entry_bar[1])
    fill = raw_entry * (1 + slippage if side == "LONG" else 1 - slippage)
    signal_price = float(signal["price"])
    sl_dist = abs(signal_price - float(signal["stop_loss"]))
    tp_dist = abs(float(signal["take_profit"]) - signal_price)
    if fill <= 0 or sl_dist <= 0 or tp_dist <= 0:
        raise ValueError("Invalid entry or risk distances")
    sl = fill - sl_dist if side == "LONG" else fill + sl_dist
    tp = fill + tp_dist if side == "LONG" else fill - tp_dist

    exit_raw = None
    exit_ts = None
    outcome = "TIME_EXIT"
    end = min(len(candles), entry_index + max_bars)
    for bar in candles[entry_index:end]:
        hi, lo = float(bar[2]), float(bar[3])
        if side == "LONG":
            hit_sl, hit_tp = lo <= sl, hi >= tp
        else:
            hit_sl, hit_tp = hi >= sl, lo <= tp
        if hit_sl:  # pessimistic tie-break when both levels print in same candle
            exit_raw, exit_ts, outcome = sl, int(bar[0]), "LOSS"
            break
        if hit_tp:
            exit_raw, exit_ts, outcome = tp, int(bar[0]), "WIN"
            break
    if exit_raw is None:
        last = candles[end - 1]
        exit_raw, exit_ts = float(last[4]), int(last[0])

    exit_fill = exit_raw * (1 - slippage if side == "LONG" else 1 + slippage)
    gross = ((exit_fill - fill) / fill if side == "LONG" else (fill - exit_fill) / fill)
    # Approximate quote-currency fee on entry and exit notionals.
    net = gross - fee - fee * (exit_fill / fill)
    risk_fraction = sl_dist / fill
    r_multiple = net / risk_fraction
    return {
        "symbol": symbol, "strategy": strategy, "side": side,
        "signal_time": datetime.fromtimestamp(signal_candle[0] / 1000, timezone.utc).isoformat(),
        "entry_time": datetime.fromtimestamp(entry_bar[0] / 1000, timezone.utc).isoformat(),
        "entry": round(fill, 12), "stop_loss": round(sl, 12), "take_profit": round(tp, 12),
        "exit_time": datetime.fromtimestamp(exit_ts / 1000, timezone.utc).isoformat(),
        "exit": round(exit_fill, 12), "outcome": outcome,
        "gross_return_pct": gross * 100, "net_return_pct": net * 100,
        "risk_pct": risk_fraction * 100, "r_multiple": r_multiple,
        "bars_held": max(1, int((exit_ts - entry_bar[0]) // base_ms) + 1),
    }


def summarize(trades: list[dict], starting_capital: float, risk_pct: float) -> dict:
    if not trades:
        return {"trades": 0, "starting_capital": starting_capital, "ending_equity": starting_capital}
    equity, peak, max_dd = starting_capital, starting_capital, 0.0
    wins = losses = 0
    gross_profit = gross_loss = 0.0
    curve = []
    for t in sorted(trades, key=lambda x: (x["entry_time"], x["symbol"])):
        r = float(t["r_multiple"])
        pnl = equity * risk_pct * r
        t["pnl_quote"] = pnl
        t["equity_after"] = equity + pnl
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak if peak else 0.0)
        curve.append({"time": t["exit_time"], "equity": equity})
        if t["outcome"] == "WIN": wins += 1
        elif t["outcome"] == "LOSS": losses += 1
        if pnl > 0: gross_profit += pnl
        elif pnl < 0: gross_loss += abs(pnl)
    n = len(trades)
    long_n = sum(t["side"] == "LONG" for t in trades)
    short_n = n - long_n
    net_pnl = equity - starting_capital
    return {
        "trades": n, "wins": wins, "losses": losses,
        "time_exits": n - wins - losses,
        "win_rate_pct": wins / n * 100,
        "starting_capital": starting_capital, "ending_equity": equity,
        "net_profit": net_pnl, "net_return_pct": net_pnl / starting_capital * 100,
        "max_drawdown_pct": max_dd * 100,
        "profit_factor": gross_profit / gross_loss if gross_loss else (None if gross_profit == 0 else "Infinity"),
        "average_r": sum(float(t["r_multiple"]) for t in trades) / n,
        "average_net_trade_pct": sum(float(t["net_return_pct"]) for t in trades) / n,
        "long_trades": long_n, "short_trades": short_n,
        "long_win_rate_pct": (sum(t["outcome"] == "WIN" for t in trades if t["side"] == "LONG") / long_n * 100) if long_n else 0,
        "short_win_rate_pct": (sum(t["outcome"] == "WIN" for t in trades if t["side"] == "SHORT") / short_n * 100) if short_n else 0,
        "equity_curve": curve,
    }


def parse_args():
    p = argparse.ArgumentParser(description="Backtest configured scanner strategies")
    p.add_argument("--symbols", nargs="+", help="CCXT symbols, e.g. BTC/USDT:USDT")
    p.add_argument("--top", type=int, default=0, help="Use top N liquid swap symbols when --symbols omitted")
    p.add_argument("--days", type=int, default=180)
    p.add_argument("--fee", type=float, default=0.0006, help="Taker fee per side; 0.0006 = 0.06%%")
    p.add_argument("--slippage", type=float, default=0.0002, help="Adverse slippage per fill")
    p.add_argument("--capital", type=float, default=1000.0)
    p.add_argument("--risk", type=float, default=0.01, help="Fraction of current equity risked per trade")
    p.add_argument("--max-hold-bars", type=int, default=96)
    p.add_argument("--output", default="backtest_results")
    return p.parse_args()


async def run():
    args = parse_args()
    if args.days < 1 or args.capital <= 0 or not 0 < args.risk <= 0.05:
        raise SystemExit("Use days>=1, capital>0 and risk between 0 and 0.05")
    if args.max_hold_bars < 1 or args.top < 0:
        raise SystemExit("Use max-hold-bars>=1 and top>=0")
    if not 0 <= args.fee < 0.1 or not 0 <= args.slippage < 0.1:
        raise SystemExit("Fee and slippage must be fractions between 0 and 0.1")
    with open("config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    ex_cfg, scfg = cfg.get("exchange", {}), cfg.get("scanner", {})
    exchange_id = ex_cfg.get("id", "kucoinfutures")
    if not hasattr(ccxt, exchange_id):
        raise SystemExit(f"Unknown CCXT exchange: {exchange_id}")
    options = {"defaultType": "swap"} if ex_cfg.get("only_swap", True) else {}
    exchange = getattr(ccxt, exchange_id)({"enableRateLimit": True, "options": options})
    timeframe, htf = scfg.get("timeframe", "15m"), scfg.get("htf_timeframe", "1h")
    base_ms, htf_ms = tf_ms(timeframe), tf_ms(htf) if htf else None
    until = exchange.milliseconds()
    since = until - args.days * DAY_MS
    strategy_entries = [(e["name"], get_strategy(e["name"]), e.get("params", {}))
                        for e in scfg.get("strategies", []) if e.get("name")]
    if not strategy_entries:
        raise SystemExit("No strategies configured in config.yaml")
    trades = []
    try:
        await exchange.load_markets()
        symbols = args.symbols or []
        if not symbols and args.top > 0:
            tickers = await exchange.fetch_tickers()
            ranked = []
            for sym, market in exchange.markets.items():
                if market.get("active") is False or market.get("quote") != ex_cfg.get("quote", "USDT"):
                    continue
                if ex_cfg.get("only_swap", True) and not (market.get("swap") or market.get("linear")):
                    continue
                ticker = tickers.get(sym) or {}
                qv = ticker.get("quoteVolume") or ticker.get("turnover") or 0
                try: qv = float(qv)
                except (TypeError, ValueError): qv = 0
                if qv >= float(ex_cfg.get("min_quote_volume_24h", 0)):
                    ranked.append((sym, qv))
            symbols = [x[0] for x in sorted(ranked, key=lambda x: x[1], reverse=True)[:args.top]]
        if not symbols:
            raise SystemExit("Provide --symbols or set --top to a positive number")

        for symbol in symbols:
            print(f"[DATA] {symbol}: downloading {timeframe}" + (f" + {htf}" if htf else ""))
            base = await fetch_history(exchange, symbol, timeframe, since - 250 * base_ms, until)
            higher = await fetch_history(exchange, symbol, htf, since - 250 * htf_ms, until) if htf and htf_ms else []
            # Keep only fully closed candles. Last row may still be forming.
            base = [r for r in base if r[0] + base_ms <= until]
            higher = [r for r in higher if r[0] + htf_ms <= until] if htf_ms else []
            if len(base) < 220 or (htf and len(higher) < 55):
                print(f"[WARN] {symbol}: insufficient history ({len(base)} base, {len(higher)} HTF)")
                continue
            for name, fn, params in strategy_entries:
                candidates = []
                busy_until_index = -1
                start_idx = max(220, next((i for i, r in enumerate(base) if r[0] >= since), 220))
                for i in range(start_idx, len(base) - 1):
                    if i <= busy_until_index:
                        continue
                    signal_ts = base[i][0] + base_ms
                    # The strategy intentionally drops its last row (live forming candle).
                    base_window = base[:i + 1] + [base[i]]
                    h_window = None
                    if htf_ms:
                        h_closed = [r for r in higher if r[0] + htf_ms <= signal_ts]
                        if not h_closed:
                            continue
                        h_window = h_closed + [h_closed[-1]]
                    sig = fn(symbol, base_window, timeframe, h_window, htf, params)
                    if not sig:
                        continue
                    trade = make_trade(symbol, name, sig["side"], base[i], base[i + 1], sig,
                                       base_ms, args.fee, args.slippage, args.max_hold_bars,
                                       base, i + 1)
                    candidates.append(trade)
                    exit_ts = datetime.fromisoformat(trade["exit_time"]).timestamp() * 1000
                    busy_until_index = next((j for j in range(i + 1, len(base)) if base[j][0] >= exit_ts), len(base) - 1)
                trades.extend(candidates)
    finally:
        await exchange.close()

    if not trades:
        print("No trades generated. Expand history/symbols or review strategy filters.")
        return
    trades.sort(key=lambda t: (t["entry_time"], t["symbol"], t["strategy"]))
    summary = summarize(trades, args.capital, args.risk)
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    csv_path, json_path = args.output + "_trades.csv", args.output + "_summary.json"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(trades[0].keys()))
        writer.writeheader(); writer.writerows(trades)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("\n========== BACKTEST SUMMARY ==========")
    for key in ("trades", "wins", "losses", "time_exits", "win_rate_pct", "starting_capital",
                "ending_equity", "net_profit", "net_return_pct", "max_drawdown_pct", "profit_factor",
                "average_r", "long_trades", "short_trades", "long_win_rate_pct", "short_win_rate_pct"):
        if key in summary:
            val = summary[key]
            print(f"{key}: {val:.2f}" if isinstance(val, float) else f"{key}: {val}")
    print(f"Saved: {csv_path} and {json_path}")


if __name__ == "__main__":
    asyncio.run(run())
