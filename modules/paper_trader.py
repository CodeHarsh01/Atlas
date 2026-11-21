"""
ATLAS V2 - Paper Trading Engine Module
Executes simulated paper trades with realistic execution rules:
- Next-session Open execution with conservative slippage
- ATR-based dynamic stop-loss and 1:2 profit target
- Fractional risk position sizing with capital & portfolio risk limits
- Gap-down / Gap-up and simultaneous trigger resolution
- Non-duplication and restart-safe persistence in SQLite
"""

import math
import uuid
import logging
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple
import pandas as pd

from config.settings import CONFIG, TradingConfig
from config.nifty50_stocks import get_stock_info
from modules.database import DatabaseManager

logger = logging.getLogger("ATLAS.PAPER")


class PaperTradingEngine:
    """Manages virtual position lifecycle, order sizing, slippage, and P&L accounting."""

    def __init__(self, config: Optional[TradingConfig] = None, db_manager: Optional[DatabaseManager] = None):
        self.config = config or CONFIG
        self.db = db_manager or DatabaseManager()

    # -------------------------------------------------------------
    # Position Sizing & Portfolio Risk Management
    # -------------------------------------------------------------
    def calculate_position_size(
        self,
        entry_price: float,
        stop_loss: float,
        current_equity: float,
        available_cash: float
    ) -> Tuple[int, Dict[str, Any]]:
        """
        Calculates safe share quantity:
        Risk Amount = current_equity * risk_per_trade_pct
        Quantity = floor(Risk Amount / (entry_price - stop_loss))
        Enforces cash sufficiency, portfolio risk limit, and whole share bounds.
        """
        risk_per_share = entry_price - stop_loss
        if risk_per_share <= 0:
            return 0, {"reason": "Invalid stop loss >= entry price"}

        # 1. Base risk budget
        target_risk_amt = current_equity * self.config.risk_per_trade_pct
        raw_quantity = math.floor(target_risk_amt / risk_per_share)

        if raw_quantity <= 0:
            return 0, {
                "reason": f"Calculated quantity is 0 (risk amount ₹{target_risk_amt:.2f} < per-share risk ₹{risk_per_share:.2f})"
            }

        # 2. Portfolio cumulative risk check
        open_positions = self.db.get_open_positions()
        current_portfolio_risk = sum(
            (p["entry_price"] - p["stop_loss"]) * p["quantity"]
            for p in open_positions
            if p["entry_price"] > p["stop_loss"]
        )
        max_allowed_portfolio_risk = current_equity * self.config.max_portfolio_risk_pct
        remaining_risk_budget = max_allowed_portfolio_risk - current_portfolio_risk

        if remaining_risk_budget <= 0:
            return 0, {
                "reason": f"Portfolio risk limit reached (current: ₹{current_portfolio_risk:.2f}, max: ₹{max_allowed_portfolio_risk:.2f})"
            }

        # Constrain quantity by remaining portfolio risk budget
        max_qty_by_risk = math.floor(remaining_risk_budget / risk_per_share)
        quantity = min(raw_quantity, max_qty_by_risk)

        # 3. Cash check (including estimated slippage & entry transaction fee)
        cost_per_share = entry_price * (1.0 + self.config.slippage_pct + self.config.transaction_cost_pct)
        if cost_per_share <= 0:
            return 0, {"reason": "Invalid entry cost calculation"}

        max_qty_by_cash = math.floor(available_cash / cost_per_share)
        quantity = min(quantity, max_qty_by_cash)

        if quantity < 1:
            return 0, {
                "reason": f"Insufficient available cash (Required for 1 share: ₹{cost_per_share:.2f}, Available: ₹{available_cash:.2f})"
            }

        total_capital_needed = quantity * cost_per_share
        trade_risk = quantity * risk_per_share

        return quantity, {
            "quantity": quantity,
            "target_risk_amt": target_risk_amt,
            "trade_risk": trade_risk,
            "capital_needed": total_capital_needed,
            "risk_per_share": risk_per_share
        }

    # -------------------------------------------------------------
    # Order Execution & New Entries
    # -------------------------------------------------------------
    def process_new_signals(self, signal_date: str, next_session_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Executes eligible BUY signals at next session's Open price.
        Enforces maximum open positions (3) and duplicate stock checks.
        """
        executed_trades = []
        open_positions = self.db.get_open_positions()

        if len(open_positions) >= self.config.max_open_positions:
            logger.info("Maximum open positions (%d) reached. Skipping new entries.", self.config.max_open_positions)
            self.db.log_event("PAPER_TRADER", "CAPACITY_FULL", "INFO", f"Already holding {len(open_positions)} open positions")
            return executed_trades

        # Fetch signals from database
        signals_df = self.db.get_latest_signals(signal_date)
        if signals_df.empty:
            logger.info("No signals found in database for date %s", signal_date)
            return executed_trades

        buy_signals = signals_df[signals_df["signal"] == "BUY"].sort_values(by="ranking_score", ascending=False)
        if buy_signals.empty:
            logger.info("No BUY signals found for date %s", signal_date)
            return executed_trades

        portfolio_state = self.db.get_portfolio_state()
        current_equity = portfolio_state["starting_capital"] + portfolio_state["realized_pnl"]
        available_cash = portfolio_state["available_cash"]

        for _, sig in buy_signals.iterrows():
            if len(open_positions) >= self.config.max_open_positions:
                break

            symbol = sig["symbol"]
            if self.db.is_symbol_open(symbol):
                logger.info("Position already open for %s. Skipping duplicate.", symbol)
                continue

            # Need next session market data to execute at Open
            stock_data = self.db.get_market_data(symbol)
            if stock_data.empty:
                logger.warning("No market data for %s to simulate execution.", symbol)
                continue

            dates = stock_data.index.strftime("%Y-%m-%d").tolist()
            if signal_date not in dates:
                logger.warning("Signal date %s not in market data for %s", signal_date, symbol)
                continue

            sig_idx = dates.index(signal_date)
            if sig_idx + 1 >= len(dates):
                logger.info("Next session data not yet available for %s. Postponing execution.", symbol)
                continue

            exec_date = dates[sig_idx + 1]
            if next_session_date and exec_date != next_session_date:
                logger.info("Next date in data (%s) does not match target next session (%s).", exec_date, next_session_date)
                continue

            next_candle = stock_data.iloc[sig_idx + 1]
            raw_open = float(next_candle["Open"])
            if raw_open <= 0:
                logger.warning("Invalid open price %.2f for %s on %s", raw_open, symbol, exec_date)
                continue

            # Apply entry slippage (buy order executes slightly higher)
            entry_price = round(raw_open * (1.0 + self.config.slippage_pct), 2)

            # Signal date ATR for stop loss
            atr_val = float(sig["atr"]) if pd.notna(sig.get("atr")) and sig["atr"] > 0 else (entry_price * 0.02)
            stop_loss = round(entry_price - (self.config.stop_loss_atr_mult * atr_val), 2)
            target = round(entry_price + (self.config.risk_reward_ratio * (entry_price - stop_loss)), 2)

            qty, sizing_info = self.calculate_position_size(entry_price, stop_loss, current_equity, available_cash)
            if qty < 1:
                logger.info("Skipping trade for %s: %s", symbol, sizing_info.get("reason", "Zero quantity"))
                continue

            trade_id = f"TRD_{symbol.replace('.NS', '')}_{exec_date.replace('-', '')}_{uuid.uuid4().hex[:4].upper()}"
            stock_info = get_stock_info(symbol)
            company_name = stock_info["name"] if stock_info else symbol

            trade_record = {
                "trade_id": trade_id,
                "symbol": symbol,
                "company": company_name,
                "entry_date": exec_date,
                "entry_price": entry_price,
                "quantity": qty,
                "stop_loss": stop_loss,
                "initial_stop_loss": stop_loss,
                "target": target,
                "status": "OPEN",
                "strategy_version": "ATLAS_V2_TREND_BREAKOUT"
            }

            self.db.insert_trade(trade_record)
            executed_trades.append(trade_record)
            open_positions.append(trade_record)

            # Deduct cash for next sizing calculation
            trade_cost = qty * entry_price * (1.0 + self.config.slippage_pct + self.config.transaction_cost_pct)
            available_cash -= trade_cost

            logger.info(
                "EXECUTED PAPER BUY: %s | Qty: %d @ ₹%.2f | SL: ₹%.2f | TGT: ₹%.2f | Date: %s",
                symbol, qty, entry_price, stop_loss, target, exec_date
            )
            self.db.log_event(
                "PAPER_TRADER", "TRADE_ENTRY", "SUCCESS",
                f"Entered {symbol} Qty={qty} @ ₹{entry_price:.2f}, SL=₹{stop_loss:.2f}, TGT=₹{target:.2f}"
            )

        return executed_trades

    # -------------------------------------------------------------
    # Position Lifecycle & Exit Resolution
    # -------------------------------------------------------------
    def evaluate_and_exit_positions(self, current_date: str) -> List[Dict[str, Any]]:
        """
        Evaluates active open positions against the daily candle of current_date:
        1. Gap down below stop loss -> exit at Open
        2. Gap up above target -> exit at Open
        3. Simultaneous touch of SL and Target -> conservative rule: STOP-LOSS hit first
        4. Intraday Low <= Stop Loss -> exit at Stop Loss
        5. Intraday High >= Target -> exit at Target
        6. Holding period >= max_holding_days -> exit at Close
        """
        open_positions = self.db.get_open_positions()
        closed_trades = []

        if not open_positions:
            return closed_trades

        logger.info("Evaluating %d open positions for exits on %s...", len(open_positions), current_date)

        for pos in open_positions:
            symbol = pos["symbol"]
            df = self.db.get_market_data(symbol)
            if df.empty:
                continue

            dates = df.index.strftime("%Y-%m-%d").tolist()
            if current_date not in dates:
                continue

            # Don't evaluate exit on the entry day itself
            if current_date <= pos["entry_date"]:
                continue

            candle = df.loc[current_date]
            if isinstance(candle, pd.DataFrame):
                candle = candle.iloc[-1]

            open_p = float(candle["Open"])
            high_p = float(candle["High"])
            low_p = float(candle["Low"])
            close_p = float(candle["Close"])

            entry_p = float(pos["entry_price"])
            stop_loss = float(pos["stop_loss"])
            target = float(pos["target"])
            qty = int(pos["quantity"])

            # Increment holding period
            holding_days = int(pos.get("holding_days", 0)) + 1
            pos["holding_days"] = holding_days

            exit_price: Optional[float] = None
            exit_reason: Optional[str] = None

            # 1. Opening Gap Down below Stop-loss
            if open_p <= stop_loss:
                raw_exit = open_p
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "GAP_DOWN_STOP_LOSS"

            # 2. Opening Gap Up above Target
            elif open_p >= target:
                raw_exit = open_p
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "GAP_UP_TARGET"

            # 3. Simultaneous touch during the candle
            elif low_p <= stop_loss and high_p >= target:
                # Conservative rule: assume stop-loss triggered first
                raw_exit = stop_loss
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "SIMULTANEOUS_TOUCH_STOP_LOSS_FIRST"

            # 4. Normal Stop-loss hit intraday
            elif low_p <= stop_loss:
                raw_exit = stop_loss
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "STOP_LOSS_HIT"

            # 5. Normal Target hit intraday
            elif high_p >= target:
                raw_exit = target
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "TARGET_HIT"

            # 6. Maximum holding period reached
            elif holding_days >= self.config.max_holding_days:
                raw_exit = close_p
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "MAX_HOLDING_PERIOD_REACHED"

            if exit_price is not None and exit_reason is not None:
                # Compute P&L and charges
                gross_pnl = round((exit_price - entry_p) * qty, 2)
                entry_turnover = entry_p * qty
                exit_turnover = exit_price * qty
                charges = round((entry_turnover + exit_turnover) * self.config.transaction_cost_pct, 2)
                net_pnl = round(gross_pnl - charges, 2)
                return_pct = round((net_pnl / entry_turnover) * 100.0, 2) if entry_turnover > 0 else 0.0

                pos["exit_date"] = current_date
                pos["exit_price"] = exit_price
                pos["gross_pnl"] = gross_pnl
                pos["charges"] = charges
                pos["net_pnl"] = net_pnl
                pos["return_pct"] = return_pct
                pos["exit_reason"] = exit_reason
                pos["status"] = "CLOSED"

                self.db.update_trade(pos)
                closed_trades.append(pos)

                logger.info(
                    "CLOSED TRADE: %s | Exit: ₹%.2f | Reason: %s | Net P&L: ₹%.2f (%.2f%%)",
                    symbol, exit_price, exit_reason, net_pnl, return_pct
                )
                self.db.log_event(
                    "PAPER_TRADER", "TRADE_EXIT", "SUCCESS",
                    f"Closed {symbol} via {exit_reason} @ ₹{exit_price:.2f}, Net P&L=₹{net_pnl:.2f}"
                )
            else:
                # Update holding days in database
                self.db.update_trade(pos)

        return closed_trades

    # -------------------------------------------------------------
    # Equity Snapshot Management
    # -------------------------------------------------------------
    def update_daily_equity_snapshot(self, date: str) -> Dict[str, Any]:
        """
        Calculates marks-to-market total portfolio equity and saves snapshot:
        Total Equity = Starting Capital + Realized P&L + Unrealized P&L
        """
        portfolio_state = self.db.get_portfolio_state()
        starting_cap = portfolio_state["starting_capital"]
        realized_pnl = portfolio_state["realized_pnl"]

        # Calculate unrealized P&L from open positions using closing price of date
        unrealized_pnl = 0.0
        open_positions = portfolio_state["open_positions"]

        for pos in open_positions:
            df = self.db.get_market_data(pos["symbol"])
            if not df.empty:
                dates = df.index.strftime("%Y-%m-%d").tolist()
                if date in dates:
                    curr_close = float(df.loc[date]["Close"])
                else:
                    curr_close = float(df.iloc[-1]["Close"])
                unrealized = (curr_close - pos["entry_price"]) * pos["quantity"]
                unrealized_pnl += unrealized

        total_equity = starting_cap + realized_pnl + unrealized_pnl
        net_pnl = realized_pnl + unrealized_pnl

        # Calculate drawdown against peak equity
        snapshots_df = self.db.get_equity_curve()
        peak_equity = max(starting_cap, total_equity)
        if not snapshots_df.empty and "total_equity" in snapshots_df.columns:
            historical_peak = snapshots_df["total_equity"].max()
            peak_equity = max(peak_equity, historical_peak)

        drawdown = round(((peak_equity - total_equity) / peak_equity) * 100.0, 2) if peak_equity > 0 else 0.0

        snapshot = {
            "date": date,
            "starting_capital": starting_cap,
            "available_cash": round(portfolio_state["available_cash"], 2),
            "total_equity": round(total_equity, 2),
            "realized_pnl": round(realized_pnl, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "net_pnl": round(net_pnl, 2),
            "open_positions_count": len(open_positions),
            "drawdown": drawdown
        }

        self.db.save_portfolio_snapshot(snapshot)
        return snapshot
