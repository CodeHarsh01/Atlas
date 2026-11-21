"""
ATLAS V2 - Google Sheets Synchronization Module
Synchronizes local SQLite source of truth with Google Spreadsheet via gspread.
Creates worksheets automatically with correct headers and performs safe batch updates.
Supports both file-based and inline environment variable credentials.
"""

import json
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple
import pandas as pd

from config.settings import CONFIG, TradingConfig
from modules.database import DatabaseManager

logger = logging.getLogger("ATLAS.GSHEETS")


class GoogleSheetsSync:
    """Manages secure communication and syncing with Google Sheets."""

    # Worksheet definitions and headers
    WORKSHEET_SCHEMAS = {
        "Dashboard": [
            "Metric", "Value"
        ],
        "Trade Log": [
            "Trade ID", "Symbol", "Company", "Entry Date", "Exit Date",
            "Entry Price", "Exit Price", "Quantity", "Stop Loss", "Target",
            "Gross P&L", "Charges", "Net P&L", "Return %", "Holding Days",
            "Exit Reason", "Status"
        ],
        "Open Positions": [
            "Trade ID", "Symbol", "Entry Date", "Entry Price", "Quantity",
            "Current Price", "Stop Loss", "Target", "Unrealized P&L", "Holding Days"
        ],
        "Daily Signals": [
            "Date", "Symbol", "Company", "Close", "EMA 50", "EMA 200",
            "RSI", "ATR", "Volume", "Average Volume", "Breakout Level",
            "Market Filter", "Signal", "Signal Reason", "Ranking Score"
        ],
        "Equity Curve": [
            "Date", "Starting Equity", "Realized P&L", "Unrealized P&L",
            "Total Equity", "Drawdown"
        ],
        "System Logs": [
            "Timestamp", "Module", "Event", "Status", "Message"
        ]
    }

    def __init__(self, config: Optional[TradingConfig] = None, db_manager: Optional[DatabaseManager] = None):
        self.config = config or CONFIG
        self.db = db_manager or DatabaseManager()
        self.client = None
        self.spreadsheet = None

    def authenticate(self) -> Tuple[bool, str]:
        """
        Authenticates with Google Cloud service account.
        Returns:
            Tuple of (success_bool, message)
        """
        try:
            import gspread
            from google.oauth2.service_account import Credentials

            scopes = [
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive"
            ]

            credentials = None

            # 1. Try file path
            if self.config.google_service_account_file:
                creds_path = Path(self.config.google_service_account_file)
                if creds_path.is_file():
                    credentials = Credentials.from_service_account_file(str(creds_path), scopes=scopes)
                    logger.info("Loaded service account credentials from file: %s", creds_path)
                else:
                    return False, f"Credentials file not found at: {creds_path}"

            # 2. Try JSON environment string
            elif self.config.google_service_account_json:
                info = json.loads(self.config.google_service_account_json)
                credentials = Credentials.from_service_account_info(info, scopes=scopes)
                logger.info("Loaded service account credentials from GOOGLE_SERVICE_ACCOUNT_JSON.")

            if not credentials:
                return False, "No Google Service Account credentials configured in .env (GOOGLE_SERVICE_ACCOUNT_FILE or GOOGLE_SERVICE_ACCOUNT_JSON)."

            self.client = gspread.authorize(credentials)
            return True, "Successfully authenticated with Google Cloud."

        except Exception as e:
            msg = f"Google Sheets authentication error: {str(e)}"
            logger.error(msg)
            return False, msg

    def open_or_create_spreadsheet(self) -> Tuple[bool, str]:
        """Opens existing spreadsheet or creates a new one."""
        if not self.client:
            auth_ok, msg = self.authenticate()
            if not auth_ok:
                return False, msg

        sheet_name = self.config.google_sheet_name
        try:
            self.spreadsheet = self.client.open(sheet_name)
            logger.info("Found existing Google Spreadsheet: %s", sheet_name)
        except Exception:
            try:
                logger.info("Spreadsheet '%s' not found. Creating a new one...", sheet_name)
                self.spreadsheet = self.client.create(sheet_name)
            except Exception as e:
                return False, f"Failed to open or create spreadsheet '{sheet_name}': {str(e)}"

        # Ensure all required worksheets exist with schema headers
        self._ensure_worksheets()
        return True, f"Connected to spreadsheet: {sheet_name}"

    def _ensure_worksheets(self) -> None:
        """Checks and creates all required worksheets with standardized headers."""
        if not self.spreadsheet:
            return

        existing = [ws.title for ws in self.spreadsheet.worksheets()]

        for ws_name, headers in self.WORKSHEET_SCHEMAS.items():
            if ws_name not in existing:
                logger.info("Creating missing worksheet: %s", ws_name)
                ws = self.spreadsheet.add_worksheet(title=ws_name, rows=500, cols=len(headers) + 2)
                ws.append_row(headers)
            else:
                # Check if sheet has headers
                ws = self.spreadsheet.worksheet(ws_name)
                current_rows = ws.row_values(1)
                if not current_rows:
                    ws.append_row(headers)

    def sync_all(self) -> Dict[str, Any]:
        """
        Executes complete synchronization from SQLite to Google Sheets:
        1. Dashboard summary metrics
        2. Trade Log
        3. Open Positions
        4. Daily Signals
        5. Equity Curve
        6. System Logs
        """
        if not self.config.enable_google_sheets_sync:
            msg = "Google Sheets synchronization is disabled (ENABLE_GOOGLE_SHEETS_SYNC=False)."
            logger.info(msg)
            return {"status": "SKIPPED", "message": msg}

        ok, msg = self.open_or_create_spreadsheet()
        if not ok:
            logger.warning("Google Sheets sync skipped: %s", msg)
            self.db.log_event("GOOGLE_SHEETS", "SYNC_FAIL", "WARNING", msg)
            return {"status": "FAILED", "message": msg}

        results = {}
        try:
            # 1. Sync Dashboard
            results["dashboard"] = self._sync_dashboard()

            # 2. Sync Trade Log
            results["trades"] = self._sync_trade_log()

            # 3. Sync Open Positions
            results["open_positions"] = self._sync_open_positions()

            # 4. Sync Daily Signals
            results["signals"] = self._sync_signals()

            # 5. Sync Equity Curve
            results["equity_curve"] = self._sync_equity_curve()

            # 6. Sync System Logs
            results["logs"] = self._sync_system_logs()

            logger.info("Google Sheets synchronization completed successfully.")
            self.db.log_event("GOOGLE_SHEETS", "SYNC_SUCCESS", "SUCCESS", "All worksheets synchronized.")
            return {"status": "SUCCESS", "details": results}

        except Exception as e:
            err = f"Error during Google Sheets synchronization: {str(e)}"
            logger.error(err)
            self.db.log_event("GOOGLE_SHEETS", "SYNC_ERROR", "ERROR", err)
            return {"status": "ERROR", "message": err}

    def _sync_dashboard(self) -> int:
        ws = self.spreadsheet.worksheet("Dashboard")
        portfolio = self.db.get_portfolio_state()
        trades = self.db.get_completed_trades()
        pnls = [t["net_pnl"] for t in trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]

        total_trades = len(trades)
        win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
        profit_factor = (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else (99.0 if wins else 0.0)

        # Unrealized P&L
        unrealized = 0.0
        for pos in portfolio["open_positions"]:
            df = self.db.get_market_data(pos["symbol"])
            if not df.empty:
                last_price = float(df.iloc[-1]["Close"])
                unrealized += (last_price - pos["entry_price"]) * pos["quantity"]

        total_equity = portfolio["starting_capital"] + portfolio["realized_pnl"] + unrealized
        net_pnl = portfolio["realized_pnl"] + unrealized
        ret_pct = (net_pnl / portfolio["starting_capital"]) * 100.0

        rows = [
            ["Metric", "Value"],
            ["Starting Virtual Capital", f"₹{portfolio['starting_capital']:,.2f}"],
            ["Current Virtual Equity", f"₹{total_equity:,.2f}"],
            ["Available Cash", f"₹{portfolio['available_cash']:,.2f}"],
            ["Realized P&L", f"₹{portfolio['realized_pnl']:,.2f}"],
            ["Unrealized P&L", f"₹{unrealized:,.2f}"],
            ["Net P&L", f"₹{net_pnl:,.2f}"],
            ["Return Percentage", f"{ret_pct:.2f}%"],
            ["Total Completed Trades", total_trades],
            ["Win Rate", f"{win_rate:.2f}%"],
            ["Profit Factor", f"{profit_factor:.2f}"],
            ["Active Open Positions", portfolio["open_positions_count"]],
            ["Last Synchronized", pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")]
        ]

        ws.clear()
        ws.update("A1", rows)
        return len(rows)

    def _sync_trade_log(self) -> int:
        ws = self.spreadsheet.worksheet("Trade Log")
        trades = self.db.get_completed_trades()
        rows = [self.WORKSHEET_SCHEMAS["Trade Log"]]
        for t in trades:
            rows.append([
                t["trade_id"], t["symbol"], t.get("company", ""), t["entry_date"], t.get("exit_date", ""),
                t["entry_price"], t.get("exit_price", ""), t["quantity"], t["stop_loss"], t["target"],
                t.get("gross_pnl", 0.0), t.get("charges", 0.0), t.get("net_pnl", 0.0), t.get("return_pct", 0.0),
                t.get("holding_days", 0), t.get("exit_reason", ""), t["status"]
            ])
        ws.clear()
        ws.update("A1", rows)
        return len(rows)

    def _sync_open_positions(self) -> int:
        ws = self.spreadsheet.worksheet("Open Positions")
        positions = self.db.get_open_positions()
        rows = [self.WORKSHEET_SCHEMAS["Open Positions"]]
        for p in positions:
            df = self.db.get_market_data(p["symbol"])
            curr_price = float(df.iloc[-1]["Close"]) if not df.empty else p["entry_price"]
            unrealized = round((curr_price - p["entry_price"]) * p["quantity"], 2)
            rows.append([
                p["trade_id"], p["symbol"], p["entry_date"], p["entry_price"], p["quantity"],
                curr_price, p["stop_loss"], p["target"], unrealized, p.get("holding_days", 0)
            ])
        ws.clear()
        ws.update("A1", rows)
        return len(rows)

    def _sync_signals(self) -> int:
        ws = self.spreadsheet.worksheet("Daily Signals")
        signals_df = self.db.get_latest_signals()
        rows = [self.WORKSHEET_SCHEMAS["Daily Signals"]]
        if not signals_df.empty:
            for _, s in signals_df.iterrows():
                rows.append([
                    s["date"], s["symbol"], s.get("company", ""), s["close"],
                    s.get("ema50", ""), s.get("ema200", ""), s.get("rsi", ""),
                    s.get("atr", ""), s.get("volume", ""), s.get("avg_volume", ""),
                    s.get("breakout_level", ""), s.get("market_filter", ""),
                    s["signal"], s.get("signal_reason", ""), s.get("ranking_score", 0.0)
                ])
        ws.clear()
        ws.update("A1", rows)
        return len(rows)

    def _sync_equity_curve(self) -> int:
        ws = self.spreadsheet.worksheet("Equity Curve")
        eq_df = self.db.get_equity_curve()
        rows = [self.WORKSHEET_SCHEMAS["Equity Curve"]]
        if not eq_df.empty:
            for _, r in eq_df.iterrows():
                rows.append([
                    r["date"], r["starting_capital"], r["realized_pnl"],
                    r["unrealized_pnl"], r["total_equity"], r["drawdown"]
                ])
        ws.clear()
        ws.update("A1", rows)
        return len(rows)

    def _sync_system_logs(self) -> int:
        ws = self.spreadsheet.worksheet("System Logs")
        logs_df = self.db.get_recent_logs(limit=200)
        rows = [self.WORKSHEET_SCHEMAS["System Logs"]]
        if not logs_df.empty:
            for _, l in logs_df.iterrows():
                rows.append([
                    l["timestamp"], l["module"], l["event"], l["status"], l["message"]
                ])
        ws.clear()
        ws.update("A1", rows)
        return len(rows)
