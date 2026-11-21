"""
Unit tests for Broker Interface and PaperBroker implementation.
Tests order placement, position tracking, capital deductions, and constraints via Google Sheets.
"""

import pytest
from unittest.mock import MagicMock
from modules.broker_interface import BaseBroker, PaperBroker
from modules.google_sheets import GoogleSheetsStorage
from config.settings import TradingConfig


class MockStorage:
    def __init__(self):
        self.positions = []
        self.trades = []
        self.available_cash = 10000.0

    def get_portfolio_state(self):
        return {
            "starting_capital": 10000.0,
            "available_cash": self.available_cash,
            "total_equity": 10000.0,
            "realized_pnl": 0.0,
            "unrealized_pnl": 0.0,
            "open_positions": self.positions
        }

    def get_open_positions(self):
        return list(self.positions)

    def save_open_position(self, trade):
        trade_id = f"TRD_{len(self.positions) + 1:04d}"
        t = dict(trade)
        t["trade_id"] = trade_id
        self.positions.append(t)
        self.available_cash -= (t["entry_price"] * t["quantity"])
        return trade_id

    def get_market_data(self, symbol):
        import pandas as pd
        return pd.DataFrame([{"Close": 2500.0}])

    def get_completed_trades(self):
        return self.trades


def test_paper_broker_connect_and_balance():
    mock_storage = MockStorage()
    broker = PaperBroker(storage=mock_storage)

    assert broker.is_connected is True
    balance = broker.get_account_balance()
    assert balance["starting_capital"] == 10000.0
    assert balance["available_cash"] == 10000.0


def test_paper_broker_order_placement_and_rejections():
    mock_storage = MockStorage()
    custom_config = TradingConfig(max_open_positions=2)
    broker = PaperBroker(storage=mock_storage, config=custom_config)

    # 1. Invalid quantity
    rej1 = broker.place_order(symbol="RELIANCE.NS", quantity=0, order_type="MARKET", side="BUY", price=2500.0)
    assert rej1["status"] == "REJECTED"

    # 2. Insufficient cash
    rej2 = broker.place_order(symbol="RELIANCE.NS", quantity=100, order_type="MARKET", side="BUY", price=2500.0)
    assert rej2["status"] == "REJECTED"
    assert "Insufficient virtual cash" in rej2["reason"]

    # 3. Successful buy
    res3 = broker.place_order(symbol="TCS.NS", quantity=2, order_type="MARKET", side="BUY", price=3500.0)
    assert res3["status"] == "FILLED"
    assert res3["symbol"] == "TCS.NS"
    assert len(broker.get_positions()) == 1

    # 4. Duplicate position rejection
    rej4 = broker.place_order(symbol="TCS.NS", quantity=1, order_type="MARKET", side="BUY", price=3500.0)
    assert rej4["status"] == "REJECTED"
    assert "already open" in rej4["reason"]

    # 5. Second valid position
    res5 = broker.place_order(symbol="INFY.NS", quantity=1, order_type="MARKET", side="BUY", price=1500.0)
    assert res5["status"] == "FILLED"
    assert len(broker.get_positions()) == 2

    # 6. Max positions reached
    rej6 = broker.place_order(symbol="HDFCBANK.NS", quantity=1, order_type="MARKET", side="BUY", price=1600.0)
    assert rej6["status"] == "REJECTED"
    assert "Max open positions" in rej6["reason"]
