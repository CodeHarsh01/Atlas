"""
Unit Tests for Technical Indicators.
Validates EMA, RSI (Wilder's), ATR, Volume SMA, and 20-Day Breakout without look-ahead bias.
"""

import pytest
import numpy as np
import pandas as pd
from modules.indicators import TechnicalIndicators


@pytest.fixture
def sample_ohlcv():
    """Generates synthetic OHLCV dataframe of 60 trading days."""
    dates = pd.date_range(start="2024-01-01", periods=60, freq="B")
    np.random.seed(42)

    # Base price trend
    trend = np.linspace(100.0, 160.0, 60)
    noise = np.random.normal(0, 1.5, 60)
    close = trend + noise
    open_p = close - np.random.uniform(-1, 1, 60)
    high = np.maximum(open_p, close) + np.random.uniform(0.5, 2.0, 60)
    low = np.minimum(open_p, close) - np.random.uniform(0.5, 2.0, 60)
    volume = np.random.randint(100000, 500000, 60)

    df = pd.DataFrame({
        "Open": open_p,
        "High": high,
        "Low": low,
        "Close": close,
        "Volume": volume
    }, index=dates)
    return df


def test_calculate_ema(sample_ohlcv):
    ema10 = TechnicalIndicators.calculate_ema(sample_ohlcv["Close"], span=10)
    assert len(ema10) == len(sample_ohlcv)
    # EMA should smooth price and be reasonably close to recent close
    assert abs(ema10.iloc[-1] - sample_ohlcv["Close"].iloc[-1]) < 15.0


def test_calculate_rsi(sample_ohlcv):
    rsi = TechnicalIndicators.calculate_rsi(sample_ohlcv["Close"], period=14)
    # First 14 days should be NaN
    assert rsi.iloc[:14].isna().all()
    # Subsequent values must lie between 0 and 100
    valid_rsi = rsi.dropna()
    assert (valid_rsi >= 0.0).all()
    assert (valid_rsi <= 100.0).all()
    # In an uptrend, RSI should be generally > 50
    assert valid_rsi.mean() > 50.0


def test_calculate_atr(sample_ohlcv):
    atr = TechnicalIndicators.calculate_atr(sample_ohlcv, period=14)
    # First 14 days NaN
    assert atr.iloc[:14].isna().all()
    valid_atr = atr.dropna()
    # ATR must always be strictly positive
    assert (valid_atr > 0.0).all()


def test_prev_highest_high_no_lookahead(sample_ohlcv):
    """
    CRITICAL: Previous 20-day high must strictly exclude today's high!
    """
    df = sample_ohlcv.copy()
    # Artificially set a massive spike today
    today_idx = df.index[25]
    df.loc[today_idx, "High"] = 9999.0

    prev_high = TechnicalIndicators.calculate_prev_highest_high(df["High"], window=20)

    # On today_idx, the 20-day high should NOT be 9999.0
    assert prev_high.loc[today_idx] < 9000.0

    # On the NEXT day, the previous 20-day high should now reflect 9999.0
    next_idx = df.index[26]
    assert prev_high.loc[next_idx] >= 9999.0


def test_volume_sma(sample_ohlcv):
    vol_sma = TechnicalIndicators.calculate_volume_sma(sample_ohlcv["Volume"], window=20)
    assert vol_sma.iloc[:19].isna().all()
    assert pd.notna(vol_sma.iloc[19])
    # Must equal arithmetic mean of first 20 volume values
    expected = sample_ohlcv["Volume"].iloc[:20].mean()
    assert pytest.approx(vol_sma.iloc[19], 0.01) == expected


def test_add_all_indicators(sample_ohlcv):
    df_ind = TechnicalIndicators.add_all_indicators(
        sample_ohlcv,
        ema_fast=10,
        ema_slow=20,
        rsi_period=14,
        atr_period=14,
        vol_window=20,
        breakout_window=20
    )
    expected_cols = ["EMA_10", "EMA_20", "RSI_14", "ATR_14", "VOL_SMA_20", "PREV_HIGH_20", "DAILY_RET_PCT"]
    for c in expected_cols:
        assert c in df_ind.columns
