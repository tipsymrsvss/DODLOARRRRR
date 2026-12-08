# Crypto Futures Signal Scanner

Signal-only KuCoin Futures market scanner and historical backtester. It does not place orders.

## Repository layout — keep these files at the repository root

```text
.
├── .github/workflows/scanner.yml
├── .github/workflows/backtest.yml
├── .github/workflows/tests.yml
├── tests/test_registry.py
├── scanner.py
├── registry.py
├── backtest.py
├── config.yaml
├── requirements.txt
└── seen_signals.json
```

Do not put the Python files inside a `scanner-pro/` subfolder unless you also change every workflow path. These workflows intentionally run from the repository root and do not set `working-directory`.

## GitHub setup

Add two repository Actions secrets under Settings → Secrets and variables → Actions:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

Never paste tokens into source files or commit them. If a token was ever exposed, revoke it with BotFather and create a new one.

## Workflows

- **Crypto Market Scanner**: runs every 15 minutes and can be started manually. It scans once and exits; it does not run as a permanent loop.
- **Historical Backtest**: manually start it from Actions. Default period is 90 days; choose more days after a successful first run. Download CSV/JSON under the run's Artifacts.
- **Python Tests**: compiles Python files and runs pytest on pushes and pull requests to `main` or `master`.

## Local setup

```bash
python -m pip install -r requirements.txt
python scanner.py
python -m pip install pytest
python -m py_compile scanner.py registry.py backtest.py
python -m pytest -q
```

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` as environment variables before running locally if Telegram alerts are desired.

## Backtest examples

```bash
python backtest.py --top 10 --days 90 --capital 1000 --risk 0.01
python backtest.py --symbols BTC/USDT:USDT ETH/USDT:USDT --days 180
```

The backtest models taker fees and adverse slippage, but not funding, liquidation, partial fills, market impact, portfolio margin, or correlated simultaneous exposure. Historical results are not a profit guarantee.
