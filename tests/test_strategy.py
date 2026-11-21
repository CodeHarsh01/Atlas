"""
Unit Tests for Trading Strategy.
Tests Trend + Breakout conditions, market filter logic, and ranking score computation.
"""

import pytest
import pandas as pd
import numpy as np
from modules.strategy import TrendBreakoutStrategy
from config.settings import TradingConfig


@pytest.fixture
def test_config():
    return TradingConfig(
        starting_capital=10000.0,
        risk_per_trade_pct=0.005,
        max_open_positions=3,
        ema_fast=50,
        ema_slow=200,
        rsi_min=50.0,
        rsi_max=70.0,
        volume_breakout_mult=1.5
    )


@pytest.fixture
def mock_stock_df():
    """Generates 250 days of trending stock data with all indicators pre-calculated."""
    dates = pd.date_range("2024-01-01", periods=250, freq="B")
    df = pd.DataFrame(index=dates)

    # Perfect breakout conditions on the last day:
    # Close > EMA 50 > EMA 200, 50 <= RSI <= 70, Close > 20D High, Vol > 1.5x Avg Vol
    df["Close"] = 200.0
    df["Open"] = 198.0
    df["High"] = 202.0
    df["Low"] = 197.0
    df["Volume"] = 300000
    df["EMA_50"] = 180.0
    df["EMA_200"] = 160.0
    df["RSI_14"] = 62.0
    df["ATR_14"] = 4.0
    df["VOL_SMA_20"] = 150000.0
    df["PREV_HIGH_20"] = 195.0
    df["DAILY_RET_PCT"] = 2.0
    return df


def test_evaluate_stock_signal_all_conditions_met(test_config, mock_stock_df):
    strat = TrendBreakoutStrategy(config=test_config)
    res = strat.evaluate_stock_signal("TEST.NS", mock_stock_df, market_bullish=True)

    assert res["signal"] == "BUY"
    assert res["ranking_score"] > 0
    assert "conditions met" in res["signal_reason"].lower()


def test_evaluate_stock_signal_market_bearish_fails(test_config, mock_stock_df):
    strat = TrendBreakoutStrategy(config=test_config)
    res = strat.evaluate_stock_signal("TEST.NS", mock_stock_df, market_bullish=False)

    assert res["signal"] == "NO TRADE"
    assert "market filter" in res["signal_reason"].lower()


def test_evaluate_stock_signal_rsi_overbought_fails(test_config, mock_stock_df):
    strat = TrendBreakoutStrategy(config=test_config)
    df = mock_stock_df.copy()
    df.loc[df.index[-1], "RSI_14"] = 78.0  # Above 70 max

    res = strat.evaluate_stock_signal("TEST.NS", df, market_bullish=True)
    assert res["signal"] == "NO TRADE"
    assert "rsi" in res["signal_reason"].lower()


def test_evaluate_stock_signal_volume_insufficient_fails(test_config, mock_stock_df):
    strat = TrendBreakoutStrategy(config=test_config)
    df = mock_stock_df.copy()
    # Vol 160,000 is < 1.5 * 150,000 (225,000)
    df.loc[df.index[-1], "Volume"] = 160000

    res = strat.evaluate_stock_signal("TEST.NS", df, market_bullish=True)
    assert res["signal"] == "NO TRADE"
    assert "volume" in res["signal_reason"].lower()


def test_evaluate_stock_signal_no_breakout_fails(test_config, mock_stock_df):
    strat = TrendBreakoutStrategy(config=test_config)
    df = mock_stock_df.copy()
    # Close 190 is <= 20D high of 195
    df.loc[df.index[-1], "Close"] = 190.0

    res = strat.evaluate_stock_signal("TEST.NS", df, market_bullish=True)
    assert res["signal"] == "NO TRADE"
    assert "20d high" in res["signal_reason"].lower()
