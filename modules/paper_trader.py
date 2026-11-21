"""
ATLAS V2 - Paper Trading Engine Module (Google Sheets Architecture)
Executes simulated paper trades with realistic execution rules:
- Next-session Open execution with conservative slippage
- ATR-based dynamic stop-loss and 1:2 profit target
- Fractional risk position sizing with capital & portfolio risk limits
- Gap-down / Gap-up and simultaneous trigger resolution
- Non-duplication and verified persistence in Google Sheets (sole database)
"""

import math
import uuid
import logging
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple
import pandas as pd

from config.settings import CONFIG, TradingConfig
from config.nifty50_stocks import get_stock_info
from modules.google_sheets import GoogleSheetsStorage

logger = logging.getLogger("ATLAS.PAPER")


class PaperTradingEngine:
    """Manages virtual position lifecycle, order sizing, slippage, and P&L accounting."""

    def __init__(self, config: Optional[TradingConfig] = None, storage: Optional[GoogleSheetsStorage] = None):
        self.config = config or CONFIG
        self.storage = storage or GoogleSheetsStorage()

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

        target_risk_amt = current_equity * self.config.risk_per_trade_pct
        raw_quantity = math.floor(target_risk_amt / risk_per_share)

        if raw_quantity <= 0:
            return 0, {
                "reason": f"Calculated quantity is 0 (risk amount ₹{target_risk_amt:.2f} < per-share risk ₹{risk_per_share:.2f})"
            }

        open_positions = self.storage.get_open_positions()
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

        max_qty_by_risk = math.floor(remaining_risk_budget / risk_per_share)
        quantity = min(raw_quantity, max_qty_by_risk)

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

    def process_new_signals(self, signal_date: str, next_session_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Executes eligible BUY signals at next session's Open price.
        Enforces maximum open positions (3) and duplicate stock checks in Google Sheets.
        """
        executed_trades = []
        open_positions = self.storage.get_open_positions()

        if len(open_positions) >= self.config.max_open_positions:
            logger.info("Maximum open positions (%d) reached. Skipping new entries.", self.config.max_open_positions)
            self.storage.log_event("PAPER_TRADER", "CAPACITY_FULL", "INFO", f"Already holding {len(open_positions)} open positions")
            return executed_trades

        signals_df = self.storage.get_latest_signals(signal_date)
        if signals_df.empty:
            logger.info("No signals found in Google Sheets for date %s", signal_date)
            return executed_trades

        # Filter for BUY signals
        buy_signals = signals_df[signals_df["Signal"] == "BUY"].sort_values(by="Ranking Score", ascending=False)
        if buy_signals.empty:
            logger.info("No BUY signals found for date %s", signal_date)
            return executed_trades

        portfolio_state = self.storage.get_portfolio_state()
        current_equity = portfolio_state["starting_capital"] + portfolio_state["realized_pnl"]
        available_cash = portfolio_state["available_cash"]

        for _, sig in buy_signals.iterrows():
            if len(open_positions) >= self.config.max_open_positions:
                break

            symbol = sig["Symbol"]
            if self.storage.is_symbol_open(symbol):
                logger.info("Position already open for %s in Google Sheets. Skipping duplicate.", symbol)
                continue

            stock_data = self.storage.get_market_data(symbol)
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
                continue

            next_candle = stock_data.iloc[sig_idx + 1]
            raw_open = float(next_candle["Open"])
            if raw_open <= 0:
                continue

            entry_price = round(raw_open * (1.0 + self.config.slippage_pct), 2)
            atr_val = float(sig["ATR"]) if pd.notna(sig.get("ATR")) and float(sig["ATR"]) > 0 else (entry_price * 0.02)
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

            # Insert and verify in Google Sheets
            self.storage.insert_trade(trade_record)
            executed_trades.append(trade_record)
            open_positions.append(trade_record)

            trade_cost = qty * entry_price * (1.0 + self.config.slippage_pct + self.config.transaction_cost_pct)
            available_cash -= trade_cost

            logger.info(
                "EXECUTED PAPER BUY: %s | Qty: %d @ ₹%.2f | SL: ₹%.2f | TGT: ₹%.2f | Date: %s",
                symbol, qty, entry_price, stop_loss, target, exec_date
            )
            self.storage.log_event(
                "PAPER_TRADER", "TRADE_ENTRY", "SUCCESS",
                f"Entered {symbol} Qty={qty} @ ₹{entry_price:.2f}, SL=₹{stop_loss:.2f}, TGT=₹{target:.2f}"
            )

        return executed_trades

    def evaluate_and_exit_positions(self, current_date: str) -> List[Dict[str, Any]]:
        """
        Evaluates active open positions from Google Sheets against today's candle:
        1. Gap down below stop loss -> exit at Open
        2. Gap up above target -> exit at Open
        3. Simultaneous touch of SL and Target -> conservative rule: STOP-LOSS hit first
        4. Intraday Low <= Stop Loss -> exit at Stop Loss
        5. Intraday High >= Target -> exit at Target
        6. Holding period >= max_holding_days -> exit at Close
        """
        open_positions = self.storage.get_open_positions()
        closed_trades = []
        remaining_positions = []

        if not open_positions:
            return closed_trades

        logger.info("Evaluating %d open positions for exits on %s...", len(open_positions), current_date)

        for pos in open_positions:
            symbol = pos["symbol"]
            df = self.storage.get_market_data(symbol)
            if df.empty:
                remaining_positions.append(pos)
                continue

            dates = df.index.strftime("%Y-%m-%d").tolist()
            if current_date not in dates:
                remaining_positions.append(pos)
                continue

            if current_date <= pos["entry_date"]:
                remaining_positions.append(pos)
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

            holding_days = int(pos.get("holding_days", 0)) + 1
            pos["holding_days"] = holding_days

            # Update current mark-to-market
            pos["current_price"] = close_p
            unreal = round((close_p - entry_p) * qty, 2)
            pos["unrealized_pnl"] = unreal
            pos["return_pct"] = round((unreal / (entry_p * qty)) * 100.0, 2) if (entry_p * qty) > 0 else 0.0

            exit_price: Optional[float] = None
            exit_reason: Optional[str] = None

            if open_p <= stop_loss:
                raw_exit = open_p
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "GAP_DOWN_STOP_LOSS"

            elif open_p >= target:
                raw_exit = open_p
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "GAP_UP_TARGET"

            elif low_p <= stop_loss and high_p >= target:
                raw_exit = stop_loss
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "SIMULTANEOUS_TOUCH_STOP_LOSS_FIRST"

            elif low_p <= stop_loss:
                raw_exit = stop_loss
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "STOP_LOSS_HIT"

            elif high_p >= target:
                raw_exit = target
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "TARGET_HIT"

            elif holding_days >= self.config.max_holding_days:
                raw_exit = close_p
                exit_price = round(raw_exit * (1.0 - self.config.slippage_pct), 2)
                exit_reason = "MAX_HOLDING_PERIOD_REACHED"

            if exit_price is not None and exit_reason is not None:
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

                # Update Trade Log in Google Sheets to CLOSED
                self.storage.update_trade_log_closed(pos)
                closed_trades.append(pos)

                logger.info(
                    "CLOSED TRADE: %s | Exit: ₹%.2f | Reason: %s | Net P&L: ₹%.2f (%.2f%%)",
                    symbol, exit_price, exit_reason, net_pnl, return_pct
                )
                self.storage.log_event(
                    "PAPER_TRADER", "TRADE_EXIT", "SUCCESS",
                    f"Closed {symbol} via {exit_reason} @ ₹{exit_price:.2f}, Net P&L=₹{net_pnl:.2f}"
                )
            else:
                remaining_positions.append(pos)

        # Batch update remaining active positions in Google Sheets
        self.storage.update_open_positions_batch(remaining_positions)
        return closed_trades

    def update_daily_equity_snapshot(self, date: str) -> Dict[str, Any]:
        """Calculates portfolio equity and records snapshot to Google Sheets."""
        portfolio_state = self.storage.get_portfolio_state()
        starting_cap = portfolio_state["starting_capital"]
        realized_pnl = portfolio_state["realized_pnl"]

        unrealized_pnl = 0.0
        open_positions = portfolio_state["open_positions"]

        for pos in open_positions:
            df = self.storage.get_market_data(pos["symbol"])
            if not df.empty:
                dates = df.index.strftime("%Y-%m-%d").tolist()
                curr_close = float(df.loc[date]["Close"]) if date in dates else float(df.iloc[-1]["Close"])
                unrealized = (curr_close - pos["entry_price"]) * pos["quantity"]
                unrealized_pnl += unrealized

        total_equity = round(starting_cap + realized_pnl + unrealized_pnl, 2)
        net_pnl = round(realized_pnl + unrealized_pnl, 2)

        snapshots_df = self.storage.get_equity_curve()
        peak_equity = max(starting_cap, total_equity)
        if not snapshots_df.empty and "Total Equity" in snapshots_df.columns:
            historical_peak = pd.to_numeric(snapshots_df["Total Equity"], errors="coerce").max()
            if pd.notna(historical_peak):
                peak_equity = max(peak_equity, historical_peak)

        drawdown = round(((peak_equity - total_equity) / peak_equity) * 100.0, 2) if peak_equity > 0 else 0.0

        snapshot = {
            "date": date,
            "starting_capital": starting_cap,
            "available_cash": round(portfolio_state["available_cash"], 2),
            "total_equity": total_equity,
            "realized_pnl": round(realized_pnl, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "net_pnl": net_pnl,
            "open_positions_count": len(open_positions),
            "drawdown": drawdown
        }

        self.storage.save_portfolio_snapshot(snapshot)
        self.storage.sync_dashboard_tab()
        return snapshot
