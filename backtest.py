
"""
Historical Backtest for Crypto Scanner

Features:
- Multi-symbol historical backtest
- LONG / SHORT strategies
- Entry at next candle open
- Fees and slippage on both sides
- Conservative SL/TP handling
- Net return percentage per trade
- Total compounded equity return
- Win rate, profit factor and drawdown
- Average winning and losing trade percentages
- Best and worst trade
- CSV and JSON reports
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
    units = {
        "m": 60_000,
        "h": 3_600_000,
        "d": DAY_MS,
        "w": 604_800_000,
    }

    if not isinstance(tf, str) or len(tf) < 2 or tf[-1] not in units:
        raise ValueError(f"Unsupported timeframe: {tf}")

    n = int(tf[:-1])

    if n <= 0:
        raise ValueError(f"Invalid timeframe: {tf}")

    return n * units[tf[-1]]


async def fetch_history(
    exchange: Any,
    symbol: str,
    timeframe: str,
    since: int,
    until: int,
    limit: int = 1000,
) -> list[list]:

    step = tf_ms(timeframe)
    rows = []
    cursor = since

    while cursor < until:

        batch = await exchange.fetch_ohlcv(
            symbol,
            timeframe,
            since=cursor,
            limit=limit,
        )

        if not batch:
            break

        last_ts = rows[-1][0] if rows else -1

        batch = [
            r for r in batch
            if last_ts < r[0] < until
        ]

        if not batch:
            break

        rows.extend(batch)

        next_cursor = rows[-1][0] + step

        if next_cursor <= cursor:
            raise RuntimeError(
                f"OHLCV pagination stalled for {symbol} {timeframe}"
            )

        cursor = next_cursor

    unique = {
        int(r[0]): r
        for r in rows
        if len(r) >= 6
        and all(math.isfinite(float(x)) for x in r[:6])
    }

    return [unique[k] for k in sorted(unique)]


def make_trade(
    symbol: str,
    strategy: str,
    side: str,
    signal_candle: list,
    entry_bar: list,
    signal: dict,
    base_ms: int,
    fee: float,
    slippage: float,
    max_bars: int,
    candles: list[list],
    entry_index: int,
) -> dict:

    raw_entry = float(entry_bar[1])

    fill = raw_entry * (
        1 + slippage if side == "LONG"
        else 1 - slippage
    )

    signal_price = float(signal["price"])

    sl_dist = abs(
        signal_price - float(signal["stop_loss"])
    )

    tp_dist = abs(
        float(signal["take_profit"]) - signal_price
    )

    if fill <= 0 or sl_dist <= 0 or tp_dist <= 0:
        raise ValueError("Invalid entry or risk distances")

    sl = (
        fill - sl_dist if side == "LONG"
        else fill + sl_dist
    )

    tp = (
        fill + tp_dist if side == "LONG"
        else fill - tp_dist
    )

    exit_raw = None
    exit_ts = None
    outcome = "TIME_EXIT"

    end = min(
        len(candles),
        entry_index + max_bars,
    )

    for bar in candles[entry_index:end]:

        hi = float(bar[2])
        lo = float(bar[3])

        if side == "LONG":
            hit_sl = lo <= sl
            hit_tp = hi >= tp
        else:
            hit_sl = hi >= sl
            hit_tp = lo <= tp

        # Conservative rule: SL wins if both are touched.
        if hit_sl:
            exit_raw = sl
            exit_ts = int(bar[0])
            outcome = "LOSS"
            break

        if hit_tp:
            exit_raw = tp
            exit_ts = int(bar[0])
            outcome = "WIN"
            break

    if exit_raw is None:

        last = candles[end - 1]

        exit_raw = float(last[4])
        exit_ts = int(last[0])

    exit_fill = exit_raw * (
        1 - slippage if side == "LONG"
        else 1 + slippage
    )

    if side == "LONG":
        gross = (exit_fill - fill) / fill
    else:
        gross = (fill - exit_fill) / fill

    # Entry and exit fees.
    net = gross - fee - fee * (exit_fill / fill)

    risk_fraction = sl_dist / fill

    r_multiple = net / risk_fraction

    return {
        "symbol": symbol,
        "strategy": strategy,
        "side": side,

        "signal_time": datetime.fromtimestamp(
            signal_candle[0] / 1000,
            timezone.utc,
        ).isoformat(),

        "entry_time": datetime.fromtimestamp(
            entry_bar[0] / 1000,
            timezone.utc,
        ).isoformat(),

        "entry": round(fill, 12),
        "stop_loss": round(sl, 12),
        "take_profit": round(tp, 12),

        "exit_time": datetime.fromtimestamp(
            exit_ts / 1000,
            timezone.utc,
        ).isoformat(),

        "exit": round(exit_fill, 12),

        "outcome": outcome,

        "gross_return_pct": gross * 100,
        "net_return_pct": net * 100,

        "risk_pct": risk_fraction * 100,
        "r_multiple": r_multiple,

        "bars_held": max(
            1,
            int((exit_ts - entry_bar[0]) // base_ms) + 1,
        ),
    }


def summarize(
    trades: list[dict],
    starting_capital: float,
    risk_pct: float,
) -> dict:

    if not trades:
        return {
            "trades": 0,
            "starting_capital": starting_capital,
            "ending_equity": starting_capital,
            "net_profit": 0,
            "net_return_pct": 0,
        }

    equity = starting_capital
    peak = starting_capital
    max_dd = 0.0

    wins = 0
    losses = 0

    gross_profit = 0.0
    gross_loss = 0.0

    curve = []

    winning_returns = []
    losing_returns = []
    all_returns = []

    ordered_trades = sorted(
        trades,
        key=lambda x: (x["entry_time"], x["symbol"]),
    )

    for trade in ordered_trades:

        r = float(trade["r_multiple"])
        trade_return = float(trade["net_return_pct"])

        pnl = equity * risk_pct * r

        trade["pnl_quote"] = round(pnl, 8)
        trade["equity_after"] = round(equity + pnl, 8)

        equity += pnl

        peak = max(peak, equity)

        drawdown = (
            (peak - equity) / peak
            if peak else 0.0
        )

        max_dd = max(max_dd, drawdown)

        curve.append({
            "time": trade["exit_time"],
            "equity": equity,
        })

        all_returns.append(trade_return)

        if trade["outcome"] == "WIN":
            wins += 1
            winning_returns.append(trade_return)

        elif trade["outcome"] == "LOSS":
            losses += 1
            losing_returns.append(trade_return)

        if pnl > 0:
            gross_profit += pnl

        elif pnl < 0:
            gross_loss += abs(pnl)

    n = len(trades)

    long_trades = [
        t for t in trades
        if t["side"] == "LONG"
    ]

    short_trades = [
        t for t in trades
        if t["side"] == "SHORT"
    ]

    net_pnl = equity - starting_capital

    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > 0
        else (
            None if gross_profit == 0
            else "Infinity"
        )
    )

    return {
        "trades": n,
        "wins": wins,
        "losses": losses,

        "time_exits": n - wins - losses,

        "win_rate_pct": wins / n * 100,

        "starting_capital": starting_capital,
        "ending_equity": equity,

        "net_profit": net_pnl,
        "net_return_pct": (
            net_pnl / starting_capital * 100
        ),

        "max_drawdown_pct": max_dd * 100,

        "profit_factor": profit_factor,

        "average_r": sum(
            float(t["r_multiple"])
            for t in trades
        ) / n,

        "average_net_trade_pct": (
            sum(all_returns) / n
        ),

        "average_win_pct": (
            sum(winning_returns) / len(winning_returns)
            if winning_returns else 0
        ),

        "average_loss_pct": (
            sum(losing_returns) / len(losing_returns)
            if losing_returns else 0
        ),

        "best_trade_pct": max(all_returns),
        "worst_trade_pct": min(all_returns),

        "long_trades": len(long_trades),
        "short_trades": len(short_trades),

        "long_win_rate_pct": (
            sum(
                t["outcome"] == "WIN"
                for t in long_trades
            ) / len(long_trades) * 100
            if long_trades else 0
        ),

        "short_win_rate_pct": (
            sum(
                t["outcome"] == "WIN"
                for t in short_trades
            ) / len(short_trades) * 100
            if short_trades else 0
        ),

        "equity_curve": curve,
    }


def parse_args():

    parser = argparse.ArgumentParser(
        description="Backtest configured scanner strategies"
    )

    parser.add_argument(
        "--symbols",
        nargs="+",
        help="CCXT symbols, e.g. BTC/USDT:USDT",
    )

    parser.add_argument(
        "--top",
        type=int,
        default=0,
        help="Use top N liquid swap symbols",
    )

    parser.add_argument(
        "--days",
        type=int,
        default=180,
    )

    parser.add_argument(
        "--fee",
        type=float,
        default=0.0006,
        help="Taker fee per side",
    )

    parser.add_argument(
        "--slippage",
        type=float,
        default=0.0002,
        help="Adverse slippage per fill",
    )

    parser.add_argument(
        "--capital",
        type=float,
        default=1000.0,
    )

    parser.add_argument(
        "--risk",
        type=float,
        default=0.01,
        help="Equity risk fraction per trade",
    )

    parser.add_argument(
        "--max-hold-bars",
        type=int,
        default=96,
    )

    parser.add_argument(
        "--output",
        default="backtest_results",
    )

    return parser.parse_args()


async def run():

    args = parse_args()

    if (
        args.days < 1
        or args.capital <= 0
        or not 0 < args.risk <= 0.05
    ):
        raise SystemExit(
            "Use days>=1, capital>0 and risk between 0 and 0.05"
        )

    if args.max_hold_bars < 1 or args.top < 0:
        raise SystemExit(
            "Use max-hold-bars>=1 and top>=0"
        )

    if (
        not 0 <= args.fee < 0.1
        or not 0 <= args.slippage < 0.1
    ):
        raise SystemExit(
            "Fee and slippage must be between 0 and 0.1"
        )

    with open("config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    ex_cfg = cfg.get("exchange", {})
    scfg = cfg.get("scanner", {})

    exchange_id = ex_cfg.get(
        "id",
        "kucoinfutures",
    )

    if not hasattr(ccxt, exchange_id):
        raise SystemExit(
            f"Unknown CCXT exchange: {exchange_id}"
        )

    options = (
        {"defaultType": "swap"}
        if ex_cfg.get("only_swap", True)
        else {}
    )

    exchange = getattr(ccxt, exchange_id)({
        "enableRateLimit": True,
        "options": options,
    })

    timeframe = scfg.get("timeframe", "15m")
    htf = scfg.get("htf_timeframe", "1h")

    base_ms = tf_ms(timeframe)
    htf_ms = tf_ms(htf) if htf else None

    until = exchange.milliseconds()
    since = until - args.days * DAY_MS

    strategy_entries = [
        (
            entry["name"],
            get_strategy(entry["name"]),
            entry.get("params", {}),
        )
        for entry in scfg.get("strategies", [])
        if entry.get("name")
    ]

    if not strategy_entries:
        raise SystemExit(
            "No strategies configured in config.yaml"
        )

    trades = []

    try:

        await exchange.load_markets()

        symbols = args.symbols or []

        if not symbols and args.top > 0:

            tickers = await exchange.fetch_tickers()

            ranked = []

            for symbol, market in exchange.markets.items():

                if market.get("active") is False:
                    continue

                if market.get("quote") != ex_cfg.get("quote", "USDT"):
                    continue

                if ex_cfg.get("only_swap", True):
                    if not (
                        market.get("swap")
                        or market.get("linear")
                    ):
                        continue

                ticker = tickers.get(symbol) or {}

                quote_volume = (
                    ticker.get("quoteVolume")
                    or ticker.get("turnover")
                    or 0
                )

                try:
                    quote_volume = float(quote_volume)
                except (TypeError, ValueError):
                    quote_volume = 0

                if quote_volume >= float(
                    ex_cfg.get("min_quote_volume_24h", 0)
                ):
                    ranked.append(
                        (symbol, quote_volume)
                    )

            symbols = [
                item[0]
                for item in sorted(
                    ranked,
                    key=lambda x: x[1],
                    reverse=True,
                )[:args.top]
            ]

        if not symbols:
            raise SystemExit(
                "Provide --symbols or set --top to a positive number"
            )

        for symbol in symbols:

            print(
                f"[DATA] {symbol}: downloading {timeframe}"
                + (f" + {htf}" if htf else "")
            )

            base = await fetch_history(
                exchange,
                symbol,
                timeframe,
                since - 250 * base_ms,
                until,
            )

            higher = (
                await fetch_history(
                    exchange,
                    symbol,
                    htf,
                    since - 250 * htf_ms,
                    until,
                )
                if htf and htf_ms
                else []
            )

            # Keep only fully closed candles.
            base = [
                row for row in base
                if row[0] + base_ms <= until
            ]

            if htf_ms:
                higher = [
                    row for row in higher
                    if row[0] + htf_ms <= until
                ]

            if len(base) < 220 or (
                htf and len(higher) < 55
            ):
                print(
                    f"[WARN] {symbol}: insufficient history "
                    f"({len(base)} base, {len(higher)} HTF)"
                )
                continue

            for name, fn, params in strategy_entries:

                candidates = []
                busy_until_index = -1

                start_idx = max(
                    220,
                    next(
                        (
                            i for i, row in enumerate(base)
                            if row[0] >= since
                        ),
                        220,
                    ),
                )

                for i in range(
                    start_idx,
                    len(base) - 1,
                ):

                    if i <= busy_until_index:
                        continue

                    signal_ts = base[i][0] + base_ms

                    # Strategy intentionally drops the last forming candle.
                    base_window = base[:i + 1] + [base[i]]

                    h_window = None

                    if htf_ms:

                        h_closed = [
                            row for row in higher
                            if row[0] + htf_ms <= signal_ts
                        ]

                        if not h_closed:
                            continue

                        h_window = h_closed + [h_closed[-1]]

                    signal = fn(
                        symbol,
                        base_window,
                        timeframe,
                        h_window,
                        htf,
                        params,
                    )

                    if not signal:
                        continue

                    trade = make_trade(
                        symbol,
                        name,
                        signal["side"],
                        base[i],
                        base[i + 1],
                        signal,
                        base_ms,
                        args.fee,
                        args.slippage,
                        args.max_hold_bars,
                        base,
                        i + 1,
                    )

                    candidates.append(trade)

                    exit_ts = (
                        datetime.fromisoformat(
                            trade["exit_time"]
                        ).timestamp() * 1000
                    )

                    busy_until_index = next(
                        (
                            j for j in range(i + 1, len(base))
                            if base[j][0] >= exit_ts
                        ),
                        len(base) - 1,
                    )

                trades.extend(candidates)

    finally:
        await exchange.close()

    if not trades:
        print(
            "No trades generated. Expand history/symbols "
            "or review strategy filters."
        )
        return

    trades.sort(
        key=lambda t: (
            t["entry_time"],
            t["symbol"],
            t["strategy"],
        )
    )

    summary = summarize(
        trades,
        args.capital,
        args.risk,
    )

    os.makedirs(
        os.path.dirname(args.output) or ".",
        exist_ok=True,
    )

    csv_path = args.output + "_trades.csv"
    json_path = args.output + "_summary.json"

    with open(
        csv_path,
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=list(trades[0].keys()),
        )

        writer.writeheader()
        writer.writerows(trades)

    with open(
        json_path,
        "w",
        encoding="utf-8",
    ) as f:

        json.dump(
            summary,
            f,
            ensure_ascii=False,
            indent=2,
        )

    # ==============================
    # FINAL BACKTEST REPORT
    # ==============================

    print("\n========== BACKTEST SUMMARY ==========")

    print(f"Total Trades: {summary['trades']}")
    print(f"Wins: {summary['wins']}")
    print(f"Losses: {summary['losses']}")
    print(f"Time Exits: {summary['time_exits']}")

    print(
        f"\nWin Rate: {summary['win_rate_pct']:.2f}%"
    )

    print("\n========== PROFIT REPORT ==========")

    print(
        f"Starting Capital: ${summary['starting_capital']:.2f}"
    )

    print(
        f"Ending Capital: ${summary['ending_equity']:.2f}"
    )

    print(
        f"Net Profit: ${summary['net_profit']:+.2f}"
    )

    print(
        f"Net Return: {summary['net_return_pct']:+.2f}%"
    )

    print(
        f"Average Trade Return: "
        f"{summary['average_net_trade_pct']:+.2f}%"
    )

    print(
        f"Average Winning Trade: "
        f"{summary['average_win_pct']:+.2f}%"
    )

    print(
        f"Average Losing Trade: "
        f"{summary['average_loss_pct']:+.2f}%"
    )

    print(
        f"Best Trade: {summary['best_trade_pct']:+.2f}%"
    )

    print(
        f"Worst Trade: {summary['worst_trade_pct']:+.2f}%"
    )

    print("\n========== RISK REPORT ==========")

    print(
        f"Profit Factor: {summary['profit_factor']}"
    )

    print(
        f"Max Drawdown: {summary['max_drawdown_pct']:.2f}%"
    )

    print(
        f"Average R: {summary['average_r']:.2f}"
    )

    print("\n========== DIRECTION REPORT ==========")

    print(
        f"LONG Trades: {summary['long_trades']}"
    )

    print(
        f"LONG Win Rate: {summary['long_win_rate_pct']:.2f}%"
    )

    print(
        f"SHORT Trades: {summary['short_trades']}"
    )

    print(
        f"SHORT Win Rate: {summary['short_win_rate_pct']:.2f}%"
    )

    print("\n====================================")

    print(f"Saved: {csv_path} and {json_path}")


if __name__ == "__main__":
    asyncio.run(run())
