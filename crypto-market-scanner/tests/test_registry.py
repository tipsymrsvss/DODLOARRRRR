
import math

from registry import (
    compute_ema,
    compute_rsi,
    compute_atr,
    _compute_adx_di,
    format_signal_message,
    get_strategy,
)


def candles(n=260, direction=1):
    rows = []
    price = 100.0

    for i in range(n):
        op = price
        price *= (1 + direction * 0.001)
        close = price
        high = max(op, close) * 1.002
        low = min(op, close) * 0.998

        rows.append([
            i * 900_000,
            op,
            high,
            low,
            close,
            1000 + (i % 7) * 10
        ])

    rows.append([
        n * 900_000,
        price,
        price * 1.001,
        price * 0.999,
        price,
        1000
    ])

    return rows


def test_ema_length_and_value():
    out = compute_ema([1, 2, 3, 4, 5], 3)
    assert len(out) == 3
    assert math.isfinite(out[-1])


def test_rsi_bounds():
    value = compute_rsi([float(x) for x in range(1, 40)], 14)
    assert value is not None and 0 <= value <= 100


def test_atr_positive():
    value = compute_atr(candles(40)[:-1], 14)
    assert value is not None and value > 0


def test_strategy_is_registered():
    assert callable(get_strategy("htf_ema_rsi_atr_v2"))


def test_telegram_html_is_escaped():
    msg = format_signal_message({
        "side": "LONG",
        "symbol": "<BTC&>",
        "reason": "<script>",
        "price": 100,
        "stop_loss": 98,
        "take_profit": 104,
    })

    assert "&lt;BTC&amp;&gt;" in msg
    assert "&lt;script&gt;" in msg


def test_strategy_handles_short_history():
    fn = get_strategy("htf_ema_rsi_atr_v2")
    assert fn(
        "BTC/USDT:USDT",
        candles(20),
        "15m",
        candles(80),
        "1h",
        {}
    ) is None


def test_adx_di_returns_finite_values():
    result = _compute_adx_di(candles(80)[:-1], 14)
    assert result is not None
    assert all(math.isfinite(x) for x in result)
    assert 0 <= result[0] <= 100


def test_v3_strategy_is_registered():
    assert callable(get_strategy("htf_ema_rsi_atr_v3"))
