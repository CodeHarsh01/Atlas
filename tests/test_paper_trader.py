"""
Unit Tests for Paper Trading Engine & Order Execution Logic (Google Sheets Architecture).
Tests position sizing, capital management, stop-loss / target executions,
gap-down handling, and simultaneous triggers.
"""

import pytest
import pandas as pd
from config.settings import TradingConfig
from modules.google_sheets import GoogleSheetsStorage
from modules.paper_trader import PaperTradingEngine
from tests.test_google_sheets import MockGspreadClient


@pytest.fixture
def mock_storage():
    """Provides an isolated mock Google Sheets storage for each test."""
    cfg = TradingConfig(
        starting_capital=10000.0,
        risk_per_trade_pct=0.005,  # ₹50 max risk on ₹10,000 equity
        max_open_positions=3,
        max_holding_days=15,
        max_portfolio_risk_pct=0.02,  # ₹200 max cumulative portfolio risk
        slippage_pct=0.0005,
        transaction_cost_pct=0.0015,
        google_sheet_name="Test Trading DB"
    )
    client = MockGspreadClient()
    return GoogleSheetsStorage(config=cfg, client=client)


@pytest.fixture
def trader(mock_storage):
    return PaperTradingEngine(config=mock_storage.config, storage=mock_storage)


def test_position_sizing_basic(trader):
    # Entry = ₹100, Stop Loss = ₹90 -> Risk per share = ₹10
    # Current Equity = ₹10,000 * 0.005 = ₹50 target risk
    # Quantity = floor(50 / 10) = 5 shares
    qty, info = trader.calculate_position_size(
        entry_price=100.0,
        stop_loss=90.0,
        current_equity=10000.0,
        available_cash=5000.0
    )
    assert qty == 5
    assert info["trade_risk"] == 50.0


def test_position_sizing_zero_quantity_skipped(trader):
    # Entry = ₹1000, Stop Loss = ₹900 -> Risk per share = ₹100
    # Target risk = ₹50 -> Quantity = floor(50 / 100) = 0 shares
    qty, info = trader.calculate_position_size(
        entry_price=1000.0,
        stop_loss=900.0,
        current_equity=10000.0,
        available_cash=5000.0
    )
    assert qty == 0
    assert "quantity is 0" in info["reason"].lower()


def test_position_sizing_cash_constraint(trader):
    # Target risk allows 10 shares, but cash available is only ₹250 (Share price ₹100)
    qty, info = trader.calculate_position_size(
        entry_price=100.0,
        stop_loss=95.0,
        current_equity=10000.0,
        available_cash=250.0
    )
    assert qty == 2


def test_duplicate_trade_prevention(trader, mock_storage):
    trade = {
        "trade_id": "TRD_001",
        "symbol": "RELIANCE.NS",
        "entry_date": "2024-01-01",
        "entry_price": 2500.0,
        "quantity": 2,
        "stop_loss": 2400.0,
        "target": 2700.0,
        "status": "OPEN",
        "holding_days": 0
    }
    mock_storage.insert_trade(trade)

    assert mock_storage.is_symbol_open("RELIANCE.NS") is True
    assert mock_storage.is_symbol_open("TCS.NS") is False


def test_exit_stop_loss_hit(trader, mock_storage):
    pos = {
        "trade_id": "TRD_SL",
        "symbol": "TEST.NS",
        "entry_date": "2024-01-01",
        "entry_price": 100.0,
        "quantity": 10,
        "stop_loss": 95.0,
        "target": 110.0,
        "status": "OPEN",
        "holding_days": 1
    }
    mock_storage.insert_trade(pos)

    df = pd.DataFrame({
        "Open": [100.0, 98.0],
        "High": [102.0, 99.0],
        "Low": [99.0, 94.0],
        "Close": [101.0, 96.0],
        "Volume": [10000, 10000]
    }, index=pd.to_datetime(["2024-01-01", "2024-01-02"]))
    mock_storage.save_market_data(df, "TEST.NS")

    closed = trader.evaluate_and_exit_positions("2024-01-02")
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "STOP_LOSS_HIT"
    assert closed[0]["status"] == "CLOSED"
    assert closed[0]["net_pnl"] < 0


def test_exit_target_hit(trader, mock_storage):
    pos = {
        "trade_id": "TRD_TGT",
        "symbol": "TEST.NS",
        "entry_date": "2024-01-01",
        "entry_price": 100.0,
        "quantity": 10,
        "stop_loss": 95.0,
        "target": 110.0,
        "status": "OPEN",
        "holding_days": 1
    }
    mock_storage.insert_trade(pos)

    df = pd.DataFrame({
        "Open": [100.0, 102.0],
        "High": [102.0, 112.0],  # Breaches target 110.0
        "Low": [99.0, 101.0],
        "Close": [101.0, 111.0],
        "Volume": [10000, 10000]
    }, index=pd.to_datetime(["2024-01-01", "2024-01-02"]))
    mock_storage.save_market_data(df, "TEST.NS")

    closed = trader.evaluate_and_exit_positions("2024-01-02")
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "TARGET_HIT"
    assert closed[0]["net_pnl"] > 0


def test_gap_down_execution(trader, mock_storage):
    pos = {
        "trade_id": "TRD_GAP_DN",
        "symbol": "TEST.NS",
        "entry_date": "2024-01-01",
        "entry_price": 100.0,
        "quantity": 10,
        "stop_loss": 95.0,
        "target": 110.0,
        "status": "OPEN",
        "holding_days": 1
    }
    mock_storage.insert_trade(pos)

    # Opens with gap down at 92.0 (below SL 95.0)
    df = pd.DataFrame({
        "Open": [100.0, 92.0],
        "High": [101.0, 94.0],
        "Low": [99.0, 91.0],
        "Close": [100.0, 93.0],
        "Volume": [10000, 10000]
    }, index=pd.to_datetime(["2024-01-01", "2024-01-02"]))
    mock_storage.save_market_data(df, "TEST.NS")

    closed = trader.evaluate_and_exit_positions("2024-01-02")
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "GAP_DOWN_STOP_LOSS"
    assert closed[0]["exit_price"] < 93.0


def test_simultaneous_touch_conservative_rule(trader, mock_storage):
    """
    If both Low <= Stop Loss and High >= Target on the same daily candle,
    the engine MUST assume stop loss was hit first.
    """
    pos = {
        "trade_id": "TRD_SIMUL",
        "symbol": "TEST.NS",
        "entry_date": "2024-01-01",
        "entry_price": 100.0,
        "quantity": 10,
        "stop_loss": 95.0,
        "target": 110.0,
        "status": "OPEN",
        "holding_days": 1
    }
    mock_storage.insert_trade(pos)

    # Volatility day: Open=100, High=115 (Target), Low=90 (SL)
    df = pd.DataFrame({
        "Open": [100.0, 100.0],
        "High": [101.0, 115.0],
        "Low": [99.0, 90.0],
        "Close": [100.0, 105.0],
        "Volume": [10000, 50000]
    }, index=pd.to_datetime(["2024-01-01", "2024-01-02"]))
    mock_storage.save_market_data(df, "TEST.NS")

    closed = trader.evaluate_and_exit_positions("2024-01-02")
    assert len(closed) == 1
    assert "STOP_LOSS" in closed[0]["exit_reason"]
    assert closed[0]["net_pnl"] < 0
