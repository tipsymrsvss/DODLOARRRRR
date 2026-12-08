# Crypto Futures Signal Scanner — Hardened Edition

A **signal-only** KuCoin Futures scanner. It does not place orders. The existing
`htf_ema_rsi_atr_v2` strategy is retained and its filters are made more selective;
no claim of profitability or a specific win rate is made without a completed out-of-sample test.

## What changed

- Kept the original 15m entry / 1h trend-confirmation architecture.
- Added a rising/falling EMA100 slope check and candle-close-location filter.
- Uses stricter volume, volatility, candle-close-location and extension filters to reduce weak setups; this can reduce signal count and is not proof of a higher win rate.
- Scans all active eligible USDT perpetual swap markets above the configured 24h quote-volume threshold; there is no TOP-100 cap.
- Validates returned signal direction and SL/TP geometry before alerting.
- Telegram credentials are environment-only; no token or chat ID belongs in YAML.
- Escapes externally sourced text for Telegram HTML mode.
- Serializes scheduled GitHub Actions runs to avoid concurrent state-file commits.
- Added a walk-forward historical backtest with next-candle-open entries, taker fees,
  adverse slippage, conservative stop-first handling on same-candle SL/TP collisions,
  time exits, CSV trades and JSON summary.

## Install

Python 3.11+ is recommended.

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

## Run scanner locally

Set environment variables first (PowerShell example):

```powershell
$env:TELEGRAM_BOT_TOKEN="YOUR_ROTATED_TOKEN"
$env:TELEGRAM_CHAT_ID="YOUR_CHAT_ID"
python scanner.py
```

For GitHub Actions, add repository secrets named exactly:
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

**Security:** if a token was ever committed or shared, revoke it with BotFather
and generate a new one. Removing it from the current file does not erase Git history.

## Backtest

Specific markets:

```bash
python backtest.py --symbols BTC/USDT:USDT ETH/USDT:USDT --days 365 --capital 1000 --risk 0.01
```

Top liquid markets by current 24h volume:

```bash
python backtest.py --top 20 --days 365 --capital 1000 --risk 0.01
```

Optional execution-cost controls:

```bash
python backtest.py --symbols BTC/USDT:USDT --days 365 --fee 0.0006 --slippage 0.0003 --max-hold-bars 96
```

Outputs:
- `backtest_results_trades.csv`: each simulated trade
- `backtest_results_summary.json`: aggregate metrics and equity curve

`--fee` and `--slippage` are fractions per fill (`0.0006` = 0.06%).
`--risk 0.01` means 1% of equity risked per trade. This is a research
approximation: it does not model funding, liquidation, exchange queue position,
partial fills, market impact, portfolio margin, or correlated simultaneous exposure.
The reported compounded equity curve is therefore not a live-account forecast.

## Important testing protocol

1. Test several liquid symbols and multiple market regimes.
2. Keep the latest 20–30% of history out of strategy tuning (out-of-sample).
3. Compare the original parameters with changed parameters; do not optimize on
   the same period used to report final performance.
4. Include realistic taker fees and slippage; rerun with costs doubled as a stress test.
5. Paper trade before considering any live use.

A high win rate alone is not sufficient. Review net return, profit factor,
maximum drawdown, average R, trade count, and long/short breakdown together.

## GitHub Actions workflows

The repository includes three workflows under `.github/workflows/`:

- **Crypto Market Scanner** (`scanner.yml`): runs every 15 minutes and can also be started manually from the Actions tab. It stores the de-duplication state in `seen_signals.json`.
- **Python Tests** (`tests.yml`): runs compilation checks and the pytest suite on pushes and pull requests to `main` or `master`.
- **Historical Backtest** (`backtest.yml`): start it manually from Actions, choose either explicit CCXT symbols or the top liquid markets, and download the CSV/JSON reports from the run's Artifacts.

Before running the scanner workflow, add these repository Actions secrets under **Settings → Secrets and variables → Actions**:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

The backtest workflow uses the same Telegram secrets to send its summary after a successful run. It downloads historical market data from the configured exchange and can take several minutes; results are simulations, not live-trading performance guarantees.
