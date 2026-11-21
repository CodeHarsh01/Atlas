"""
ATLAS V2 - Historical Backtester Module
Simulates historical execution over multi-year periods with strict zero-leakage rules:
- Signal on Day T close -> Entry on Day T+1 Open
- Exact position sizing and portfolio constraints as live paper engine
- Conservative simultaneous touch handling (SL assumed first)
- Slippage and Indian equity delivery transaction cost deductions
- Chronological In-Sample / Out-of-Sample performance reporting & benchmark comparison
"""

import math
import logging
from typing import Dict, List, Optional, Any, Tuple
import numpy as np
import pandas as pd

from config.settings import CONFIG, TradingConfig
from config.nifty50_stocks import get_nifty50_tickers, INDEX_TICKER, get_stock_info
from modules.indicators import TechnicalIndicators
from modules.database import DatabaseManager

logger = logging.getLogger("ATLAS.BACKTEST")


class HistoricalBacktester:
    """Rigorous historical event-driven backtesting engine."""

    def __init__(self, config: Optional[TradingConfig] = None, db_manager: Optional[DatabaseManager] = None):
        self.config = config or CONFIG
        self.db = db_manager or DatabaseManager()

    def run_simulation(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        train_test_split_ratio: float = 0.7
    ) -> Dict[str, Any]:
        """
        Runs comprehensive multi-year simulation across all stored Nifty 50 stocks.
        Splits timeline into In-Sample (Train) and Out-of-Sample (Test).
        """
        logger.info("Initializing historical backtest simulation (%s to %s)...", start_date or "beginning", end_date or "end")

        # 1. Load benchmark Nifty 50 index data
        nifty_df = self.db.get_market_data(INDEX_TICKER, start_date=start_date, end_date=end_date)
        if nifty_df.empty or len(nifty_df) < self.config.ema_slow:
            raise ValueError(f"Insufficient index data for {INDEX_TICKER}. Please run data collection first.")

        nifty_df = TechnicalIndicators.add_all_indicators(
            nifty_df,
            ema_fast=self.config.ema_fast,
            ema_slow=self.config.ema_slow,
            rsi_period=self.config.rsi_period,
            atr_period=self.config.atr_period,
            vol_window=self.config.volume_ma_period,
            breakout_window=self.config.breakout_period
        )

        all_dates = nifty_df.index.strftime("%Y-%m-%d").tolist()
        # Warmup period for EMA 200
        trading_dates = all_dates[self.config.ema_slow:]
        if len(trading_dates) < 50:
            raise ValueError(f"Insufficient trading sessions after warmup: {len(trading_dates)}")

        # 2. Preload and precompute indicators for all stocks
        stock_data: Dict[str, pd.DataFrame] = {}
        for ticker in get_nifty50_tickers():
            df = self.db.get_market_data(ticker, start_date=start_date, end_date=end_date)
            if not df.empty and len(df) >= self.config.ema_slow:
                stock_data[ticker] = TechnicalIndicators.add_all_indicators(
                    df,
                    ema_fast=self.config.ema_fast,
                    ema_slow=self.config.ema_slow,
                    rsi_period=self.config.rsi_period,
                    atr_period=self.config.atr_period,
                    vol_window=self.config.volume_ma_period,
                    breakout_window=self.config.breakout_period
                )

        logger.info("Loaded indicator history for %d stocks across %d trading sessions.", len(stock_data), len(trading_dates))

        # 3. Simulate day-by-day
        capital = self.config.starting_capital
        available_cash = capital
        open_positions: List[Dict[str, Any]] = []
        all_trades: List[Dict[str, Any]] = []
        equity_history: List[Dict[str, Any]] = []

        # Track pending signals from Day T to execute on Day T+1 Open
        pending_buy_orders: List[Dict[str, Any]] = []

        for day_idx, current_date in enumerate(trading_dates):
            # A. Process Pending Entries from previous day's signal on Day T+1 Open
            if pending_buy_orders:
                for order in pending_buy_orders:
                    if len(open_positions) >= self.config.max_open_positions:
                        break
                    symbol = order["symbol"]
                    if any(p["symbol"] == symbol for p in open_positions):
                        continue

                    df = stock_data.get(symbol)
                    if df is None:
                        continue
                    dates_list = df.index.strftime("%Y-%m-%d").tolist()
                    if current_date not in dates_list:
                        continue

                    today_candle = df.loc[current_date]
                    if isinstance(today_candle, pd.DataFrame):
                        today_candle = today_candle.iloc[-1]

                    raw_open = float(today_candle["Open"])
                    if raw_open <= 0:
                        continue

                    # Apply entry slippage
                    entry_price = round(raw_open * (1.0 + self.config.slippage_pct), 2)
                    atr_val = order.get("atr", entry_price * 0.02)
                    stop_loss = round(entry_price - (self.config.stop_loss_atr_mult * atr_val), 2)
                    target = round(entry_price + (self.config.risk_reward_ratio * (entry_price - stop_loss)), 2)

                    # Position sizing
                    current_equity = capital + sum(
                        (p["entry_price"] - p["stop_loss"]) * p["quantity"] for p in open_positions
                    )  # conservative equity base
                    risk_per_share = entry_price - stop_loss
                    if risk_per_share <= 0:
                        continue

                    target_risk = capital * self.config.risk_per_trade_pct
                    raw_qty = math.floor(target_risk / risk_per_share)
                    cost_per_share = entry_price * (1.0 + self.config.slippage_pct + self.config.transaction_cost_pct)
                    max_cash_qty = math.floor(available_cash / cost_per_share)
                    quantity = min(raw_qty, max_cash_qty)

                    if quantity >= 1:
                        trade = {
                            "trade_id": f"BT_{symbol}_{current_date}_{len(all_trades)+1}",
                            "symbol": symbol,
                            "entry_date": current_date,
                            "entry_price": entry_price,
                            "quantity": quantity,
                            "stop_loss": stop_loss,
                            "target": target,
                            "holding_days": 0,
                            "status": "OPEN"
                        }
                        open_positions.append(trade)
                        available_cash -= quantity * cost_per_share

                pending_buy_orders.clear()

            # B. Evaluate Exits for Open Positions on current_date
            remaining_positions: List[Dict[str, Any]] = []
            for pos in open_positions:
                symbol = pos["symbol"]
                df = stock_data.get(symbol)
                if df is None or current_date not in df.index.strftime("%Y-%m-%d"):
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

                entry_p = pos["entry_price"]
                stop_loss = pos["stop_loss"]
                target = pos["target"]
                qty = pos["quantity"]
                holding_days = pos["holding_days"] + 1
                pos["holding_days"] = holding_days

                exit_price: Optional[float] = None
                exit_reason: Optional[str] = None

                # Gap down below stop loss
                if open_p <= stop_loss:
                    exit_price = round(open_p * (1.0 - self.config.slippage_pct), 2)
                    exit_reason = "GAP_DOWN_STOP_LOSS"
                # Gap up above target
                elif open_p >= target:
                    exit_price = round(open_p * (1.0 - self.config.slippage_pct), 2)
                    exit_reason = "GAP_UP_TARGET"
                # Simultaneous touch -> conservative SL first
                elif low_p <= stop_loss and high_p >= target:
                    exit_price = round(stop_loss * (1.0 - self.config.slippage_pct), 2)
                    exit_reason = "SIMULTANEOUS_TOUCH_STOP_LOSS"
                # Intraday low hit stop loss
                elif low_p <= stop_loss:
                    exit_price = round(stop_loss * (1.0 - self.config.slippage_pct), 2)
                    exit_reason = "STOP_LOSS_HIT"
                # Intraday high hit target
                elif high_p >= target:
                    exit_price = round(target * (1.0 - self.config.slippage_pct), 2)
                    exit_reason = "TARGET_HIT"
                # Max holding days reached
                elif holding_days >= self.config.max_holding_days:
                    exit_price = round(close_p * (1.0 - self.config.slippage_pct), 2)
                    exit_reason = "MAX_HOLDING_DAYS"

                if exit_price is not None:
                    gross_pnl = round((exit_price - entry_p) * qty, 2)
                    turnover = (entry_p * qty) + (exit_price * qty)
                    charges = round(turnover * self.config.transaction_cost_pct, 2)
                    net_pnl = round(gross_pnl - charges, 2)
                    ret_pct = round((net_pnl / (entry_p * qty)) * 100.0, 2) if (entry_p * qty) > 0 else 0.0

                    pos["exit_date"] = current_date
                    pos["exit_price"] = exit_price
                    pos["gross_pnl"] = gross_pnl
                    pos["charges"] = charges
                    pos["net_pnl"] = net_pnl
                    pos["return_pct"] = ret_pct
                    pos["exit_reason"] = exit_reason
                    pos["status"] = "CLOSED"

                    available_cash += (exit_price * qty) - charges
                    capital += net_pnl
                    all_trades.append(pos)
                else:
                    remaining_positions.append(pos)

            open_positions = remaining_positions

            # C. Record Daily Portfolio Equity
            unrealized_pnl = 0.0
            for pos in open_positions:
                df = stock_data.get(pos["symbol"])
                if df is not None and current_date in df.index.strftime("%Y-%m-%d"):
                    c_p = float(df.loc[current_date]["Close"])
                    unrealized_pnl += (c_p - pos["entry_price"]) * pos["quantity"]

            total_equity = available_cash + sum(p["entry_price"] * p["quantity"] for p in open_positions) + unrealized_pnl
            equity_history.append({
                "date": current_date,
                "total_equity": round(total_equity, 2),
                "available_cash": round(available_cash, 2),
                "open_positions": len(open_positions)
            })

            # D. Scan Universe at End of Day for Next Day Entries
            nifty_row = nifty_df.loc[current_date]
            if isinstance(nifty_row, pd.DataFrame):
                nifty_row = nifty_row.iloc[-1]

            nifty_close = float(nifty_row["Close"])
            nifty_ema50 = float(nifty_row[f"EMA_{self.config.ema_fast}"])
            market_bullish = nifty_close > nifty_ema50

            if market_bullish and len(open_positions) < self.config.max_open_positions:
                daily_candidates = []
                for ticker, df in stock_data.items():
                    if any(p["symbol"] == ticker for p in open_positions):
                        continue
                    if current_date not in df.index.strftime("%Y-%m-%d"):
                        continue

                    row = df.loc[current_date]
                    if isinstance(row, pd.DataFrame):
                        row = row.iloc[-1]

                    close = float(row["Close"])
                    ema50 = float(row[f"EMA_{self.config.ema_fast}"])
                    ema200 = float(row[f"EMA_{self.config.ema_slow}"])
                    rsi = float(row[f"RSI_{self.config.rsi_period}"])
                    atr = float(row[f"ATR_{self.config.atr_period}"])
                    volume = int(row["Volume"])
                    avg_vol = float(row[f"VOL_SMA_{self.config.volume_ma_period}"])
                    prev_h = float(row[f"PREV_HIGH_{self.config.breakout_period}"])

                    if pd.isna(ema50) or pd.isna(ema200) or pd.isna(rsi) or pd.isna(atr) or pd.isna(avg_vol) or pd.isna(prev_h):
                        continue

                    if (
                        close > ema50 and
                        ema50 > ema200 and
                        (self.config.rsi_min <= rsi <= self.config.rsi_max) and
                        close > prev_h and
                        (volume > self.config.volume_breakout_mult * avg_vol)
                    ):
                        rel_v = volume / avg_vol if avg_vol > 0 else 1.0
                        score = rel_v * 0.4 + ((close - prev_h) / prev_h) * 0.3 + ((close - ema50) / ema50) * 0.3
                        daily_candidates.append({
                            "symbol": ticker,
                            "signal_date": current_date,
                            "atr": atr,
                            "score": score
                        })

                daily_candidates.sort(key=lambda x: x["score"], reverse=True)
                # Store top candidates for next session
                pending_buy_orders = daily_candidates[:self.config.max_open_positions]

        # 4. Generate Performance Analytics
        trades_df = pd.DataFrame(all_trades)
        equity_df = pd.DataFrame(equity_history)
        if not equity_df.empty:
            equity_df["Date"] = pd.to_datetime(equity_df["date"])
            equity_df.set_index("Date", inplace=True)

        # Benchmark calculation
        start_nifty = float(nifty_df.loc[trading_dates[0]]["Close"])
        end_nifty = float(nifty_df.loc[trading_dates[-1]]["Close"])
        benchmark_return_pct = round(((end_nifty - start_nifty) / start_nifty) * 100.0, 2)

        # Train / Test chronological split metrics
        split_idx = int(len(trading_dates) * train_test_split_ratio)
        split_date = trading_dates[split_idx]

        in_sample_trades = [t for t in all_trades if t.get("exit_date", t["entry_date"]) < split_date]
        out_sample_trades = [t for t in all_trades if t["entry_date"] >= split_date]

        total_metrics = self.calculate_metrics(all_trades, equity_df, self.config.starting_capital)
        in_sample_metrics = self.calculate_metrics(in_sample_trades, equity_df[equity_df["date"] < split_date], self.config.starting_capital)
        out_sample_metrics = self.calculate_metrics(out_sample_trades, equity_df[equity_df["date"] >= split_date], self.config.starting_capital)

        report = {
            "period_start": trading_dates[0],
            "period_end": trading_dates[-1],
            "total_sessions": len(trading_dates),
            "split_date": split_date,
            "starting_capital": self.config.starting_capital,
            "benchmark_symbol": INDEX_TICKER,
            "benchmark_return_pct": benchmark_return_pct,
            "overall_metrics": total_metrics,
            "in_sample_metrics": in_sample_metrics,
            "out_sample_metrics": out_sample_metrics,
            "trades_df": trades_df,
            "equity_df": equity_df
        }

        logger.info(
            "Backtest finished: Total Trades=%d, Net Return=%.2f%% (Benchmark Nifty=%.2f%%)",
            total_metrics.get("total_trades", 0), total_metrics.get("total_return_pct", 0.0), benchmark_return_pct
        )
        return report

    @staticmethod
    def calculate_metrics(trades: List[Dict[str, Any]], equity_df: pd.DataFrame, starting_capital: float) -> Dict[str, Any]:
        """Calculates professional quantitative performance metrics."""
        total_trades = len(trades)
        if total_trades == 0:
            return {
                "total_trades": 0, "net_pnl": 0.0, "total_return_pct": 0.0,
                "win_rate": 0.0, "profit_factor": 0.0, "max_drawdown_pct": 0.0,
                "winning_trades": 0, "losing_trades": 0, "avg_win": 0.0, "avg_loss": 0.0,
                "avg_holding_days": 0.0, "exposure_pct": 0.0
            }

        pnls = [t["net_pnl"] for t in trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]

        total_win = sum(wins)
        total_loss = abs(sum(losses))
        profit_factor = round(total_win / total_loss, 2) if total_loss > 0 else (99.0 if total_win > 0 else 0.0)

        win_rate = round((len(wins) / total_trades) * 100.0, 2)
        net_pnl = round(sum(pnls), 2)
        total_return_pct = round((net_pnl / starting_capital) * 100.0, 2)

        avg_win = round(np.mean(wins), 2) if wins else 0.0
        avg_loss = round(np.mean(losses), 2) if losses else 0.0
        avg_holding = round(np.mean([t["holding_days"] for t in trades]), 1) if trades else 0.0

        # Drawdown from equity series
        max_drawdown_pct = 0.0
        exposure_pct = 0.0
        if not equity_df.empty and "total_equity" in equity_df.columns:
            rolling_max = equity_df["total_equity"].cummax()
            dd = (rolling_max - equity_df["total_equity"]) / rolling_max * 100.0
            max_drawdown_pct = round(dd.max(), 2)

            if "open_positions" in equity_df.columns:
                in_market_days = (equity_df["open_positions"] > 0).sum()
                exposure_pct = round((in_market_days / len(equity_df)) * 100.0, 2)

        return {
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": win_rate,
            "net_pnl": net_pnl,
            "total_return_pct": total_return_pct,
            "profit_factor": profit_factor,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "avg_holding_days": avg_holding,
            "max_drawdown_pct": max_drawdown_pct,
            "exposure_pct": exposure_pct
        }
