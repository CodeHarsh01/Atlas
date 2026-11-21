"""
ATLAS V2 - Daily Reporting Module
Generates clean terminal and markdown reports of bot status, virtual portfolio,
open positions, recent trade history, and daily scanner signals.
"""

from typing import Dict, Any, Optional
import pandas as pd
from tabulate import tabulate

from config.settings import CONFIG
from modules.database import DatabaseManager


class PerformanceReporter:
    """Generates structured daily summary reports."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager()

    def generate_daily_summary(self) -> str:
        """Constructs an auditable text report of current paper trading status."""
        state = self.db.get_portfolio_state()
        open_pos = state["open_positions"]
        completed = self.db.get_completed_trades()

        # Compute unrealized P&L
        unrealized = 0.0
        pos_rows = []
        for p in open_pos:
            df = self.db.get_market_data(p["symbol"])
            curr_p = float(df.iloc[-1]["Close"]) if not df.empty else p["entry_price"]
            unreal = round((curr_p - p["entry_price"]) * p["quantity"], 2)
            unrealized += unreal
            pos_rows.append([
                p["trade_id"], p["symbol"], p["entry_date"], f"₹{p['entry_price']:.2f}",
                p["quantity"], f"₹{curr_p:.2f}", f"₹{p['stop_loss']:.2f}",
                f"₹{p['target']:.2f}", f"₹{unreal:.2f}", p.get("holding_days", 0)
            ])

        total_equity = state["starting_capital"] + state["realized_pnl"] + unrealized
        net_pnl = state["realized_pnl"] + unrealized
        ret_pct = (net_pnl / state["starting_capital"]) * 100.0

        pnls = [t["net_pnl"] for t in completed]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        win_rate = (len(wins) / len(completed) * 100.0) if completed else 0.0
        profit_factor = (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else (99.0 if wins else 0.0)

        lines = [
            "=" * 78,
            "               ATLAS V2 - NIFTY 50 SWING PAPER TRADING BOT               ",
            "=" * 78,
            f" Report Generated : {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f" Trading Mode     : PAPER TRADING ONLY (Zero Real Money)",
            "-" * 78,
            " [PORTFOLIO METRICS]",
            f" Starting Capital : ₹{state['starting_capital']:,.2f}",
            f" Current Equity   : ₹{total_equity:,.2f}",
            f" Available Cash   : ₹{state['available_cash']:,.2f}",
            f" Realized P&L     : ₹{state['realized_pnl']:+,.2f}",
            f" Unrealized P&L   : ₹{unrealized:+,.2f}",
            f" Total Net P&L    : ₹{net_pnl:+,.2f} ({ret_pct:+.2f}%)",
            f" Total Completed  : {len(completed)} trades | Win Rate: {win_rate:.1f}% | PF: {profit_factor:.2f}",
            "-" * 78,
        ]

        # Open Positions Section
        lines.append(" [ACTIVE OPEN POSITIONS]")
        if pos_rows:
            headers = ["Trade ID", "Symbol", "Entry Date", "Entry Price", "Qty", "Current", "Stop Loss", "Target", "Unrealized", "Days"]
            lines.append(tabulate(pos_rows, headers=headers, tablefmt="simple"))
        else:
            lines.append(" No active open positions currently held.")

        lines.append("-" * 78)

        # Recent Signals Section
        latest_signals = self.db.get_latest_signals()
        lines.append(" [LATEST SCANNER SIGNALS]")
        if not latest_signals.empty:
            buy_sigs = latest_signals[latest_signals["signal"] == "BUY"]
            if not buy_sigs.empty:
                sig_rows = [
                    [r["date"], r["symbol"], f"₹{r['close']:.2f}", f"₹{r['breakout_level']:.2f}", f"{r['rsi']:.1f}", f"{r['ranking_score']:.1f}", r["signal_reason"]]
                    for _, r in buy_sigs.iterrows()
                ]
                lines.append(tabulate(sig_rows, headers=["Date", "Symbol", "Close", "20D High", "RSI", "Score", "Reason"], tablefmt="simple"))
            else:
                lines.append(" No BUY signals generated (Conditions not met; cash preserved).")
        else:
            lines.append(" No scan records available.")

        lines.append("=" * 78)
        return "\n".join(lines)
