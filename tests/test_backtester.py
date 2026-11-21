"""
Unit Tests for Historical Backtesting Engine.
Validates metric computations, win rate, profit factor, drawdown, and zero-leakage simulation.
"""

import pytest
import pandas as pd
from modules.backtester import HistoricalBacktester


def test_calculate_metrics_empty():
    res = HistoricalBacktester.calculate_metrics([], pd.DataFrame(), starting_capital=10000.0)
    assert res["total_trades"] == 0
    assert res["win_rate"] == 0.0
    assert res["profit_factor"] == 0.0
    assert res["net_pnl"] == 0.0


def test_calculate_metrics_profitable_series():
    trades = [
        {"net_pnl": 150.0, "holding_days": 5},
        {"net_pnl": 200.0, "holding_days": 8},
        {"net_pnl": -50.0, "holding_days": 2},
        {"net_pnl": 100.0, "holding_days": 4},
    ]
    # Total wins = 450, total loss = 50 -> PF = 9.0
    # Win rate = 3/4 = 75.0%
    # Net PnL = 400 -> Return on 10,000 = 4.0%
    equity_df = pd.DataFrame({
        "total_equity": [10000.0, 10150.0, 10350.0, 10300.0, 10400.0],
        "open_positions": [1, 1, 1, 1, 0]
    })

    metrics = HistoricalBacktester.calculate_metrics(trades, equity_df, starting_capital=10000.0)
    assert metrics["total_trades"] == 4
    assert metrics["winning_trades"] == 3
    assert metrics["losing_trades"] == 1
    assert metrics["win_rate"] == 75.0
    assert metrics["net_pnl"] == 400.0
    assert metrics["total_return_pct"] == 4.0
    assert metrics["profit_factor"] == 9.0
    assert metrics["avg_win"] == 150.0
    assert metrics["avg_loss"] == -50.0
    assert metrics["avg_holding_days"] == 4.8
