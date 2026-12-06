"""Unit tests for EMA and Wilder RMA ATR indicators."""

from __future__ import annotations

import pandas as pd
import pytest

from bot.indicators import add_indicators, compute_atr, compute_ema, compute_true_range


def test_compute_ema_matches_pandas_ewm() -> None:
    series = pd.Series([100.0, 102.0, 101.0, 105.0, 107.0, 106.0])
    ema = compute_ema(series, span=3)
    # Manual recurrence: alpha = 2 / (3 + 1) = 0.5
    expected = [100.0]
    for val in series.iloc[1:]:
        expected.append(0.5 * val + 0.5 * expected[-1])
    assert list(ema.round(6)) == pytest.approx(expected, rel=1e-6)


def test_compute_true_range_and_wilder_atr() -> None:
    high = pd.Series([110.0, 112.0, 115.0, 113.0])
    low = pd.Series([100.0, 104.0, 108.0, 105.0])
    close = pd.Series([105.0, 111.0, 110.0, 108.0])

    tr = compute_true_range(high, low, close)
    # Bar 0: 110 - 100 = 10
    # Bar 1: max(112-104=8, |112-105|=7, |104-105|=1) = 8
    # Bar 2: max(115-108=7, |115-111|=4, |108-111|=3) = 7
    # Bar 3: max(113-105=8, |113-110|=3, |105-110|=5) = 8
    assert list(tr) == pytest.approx([10.0, 8.0, 7.0, 8.0])

    atr = compute_atr(high, low, close, length=14)
    alpha = 1.0 / 14.0
    expected_atr = [10.0]
    for t in [8.0, 7.0, 8.0]:
        expected_atr.append(alpha * t + (1.0 - alpha) * expected_atr[-1])
    assert list(atr) == pytest.approx(expected_atr, rel=1e-9)


def test_add_indicators_columns() -> None:
    df = pd.DataFrame(
        {
            "open": [100.0, 101.0, 102.0],
            "high": [103.0, 104.0, 105.0],
            "low": [99.0, 100.0, 101.0],
            "close": [102.0, 103.0, 104.0],
            "volume": [1000, 1200, 1100],
        }
    )
    out = add_indicators(df, fast_ema=2, slow_ema=3, trend_ema=4, atr_length=2)
    for col in ("ema_fast", "ema_slow", "ema_trend", "atr"):
        assert col in out.columns
        assert not out[col].isna().any()
