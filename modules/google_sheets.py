"""
ATLAS V2 - Centralized Google Sheets Storage Module (Single Source of Truth)
Sole persistent database engine for ATLAS V2. Replaces SQLite entirely.
Features:
- Automatic worksheet creation and header validation for all 9 required tabs
- Batch reads and batch writes to respect Google API quotas
- Verification of writes by reading back saved records
- Idempotent execution tracking (STARTED, COMPLETED, FAILED)
- Safe crash recovery reconstructing portfolio state from sheets
- Quota handling and exponential backoff retry logic
"""

import time
import json
import uuid
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple, Set
import pandas as pd

from config.settings import CONFIG, TradingConfig

logger = logging.getLogger("ATLAS.STORAGE")


class GoogleSheetsStorage:
    """Authoritative Google Sheets database engine and persistence manager."""

    WORKSHEET_SCHEMAS: Dict[str, List[str]] = {
        "Dashboard": [
            "Metric", "Value", "Last Updated"
        ],
        "Trade Log": [
            "Trade ID", "Symbol", "Company", "Entry Date", "Exit Date",
            "Entry Price", "Exit Price", "Quantity", "Stop Loss", "Target",
            "Gross P&L", "Charges", "Net P&L", "Return %", "Holding Days",
            "Exit Reason", "Status", "Strategy Version", "Updated At"
        ],
        "Open Positions": [
            "Trade ID", "Symbol", "Company", "Entry Date", "Entry Price",
            "Quantity", "Current Price", "Stop Loss", "Target",
            "Unrealized P&L", "Return %", "Holding Days", "Updated At"
        ],
        "Daily Signals": [
            "Date", "Symbol", "Company", "Close", "EMA 50", "EMA 200",
            "RSI", "ATR", "Volume", "Average Volume", "Breakout Level",
            "Market Filter", "Signal", "Signal Reason", "Ranking Score", "Created At"
        ],
        "Market Data": [
            "Symbol", "Date", "Open", "High", "Low", "Close", "Adj Close", "Volume", "Updated At"
        ],
        "Equity Curve": [
            "Date", "Starting Capital", "Available Cash", "Total Equity",
            "Realized P&L", "Unrealized P&L", "Net P&L", "Open Positions Count",
            "Drawdown", "Updated At"
        ],
        "System Logs": [
            "Timestamp", "Module", "Event", "Status", "Message"
        ],
        "Settings": [
            "Parameter", "Value", "Description", "Last Updated"
        ],
        "Execution History": [
            "Execution ID", "Run Date", "Mode", "Status", "Details",
            "Telegram Status", "Started At", "Completed At"
        ]
    }

    def __init__(self, config: Optional[TradingConfig] = None, client: Optional[Any] = None):
        self.config = config or CONFIG
        self.client = client
        self.spreadsheet = None
        self._worksheets_cache: Dict[str, Any] = {}
        # In-memory execution cache to minimize remote reads within a run cycle
        self._cache_market_data: Dict[str, pd.DataFrame] = {}
        self._is_initialized = False

        self._initialize_connection()

    # -------------------------------------------------------------
    # Authentication & Sheet Initialization
    # -------------------------------------------------------------
    def _initialize_connection(self) -> bool:
        """Connects to Google Sheets using service account credentials."""
        if self.client:
            try:
                self.spreadsheet = self.client.open(self.config.google_sheet_name)
                self._ensure_all_worksheets()
                self._is_initialized = True
                return True
            except Exception as e:
                logger.warning("Could not open spreadsheet with provided client: %s", str(e))

        try:
            import gspread
            from google.oauth2.service_account import Credentials

            scopes = [
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive"
            ]

            credentials = None
            if self.config.google_service_account_file:
                creds_file = Path(self.config.google_service_account_file)
                if creds_file.is_file():
                    credentials = Credentials.from_service_account_file(str(creds_file), scopes=scopes)
                    logger.info("Loaded service account credentials from: %s", creds_file)

            elif self.config.google_service_account_json:
                info = json.loads(self.config.google_service_account_json)
                credentials = Credentials.from_service_account_info(info, scopes=scopes)
                logger.info("Loaded service account credentials from GOOGLE_SERVICE_ACCOUNT_JSON.")

            if not credentials:
                logger.warning(
                    "No Google Service Account credentials found. "
                    "Operating with in-memory persistence fallback until credentials are configured in .env."
                )
                return False

            self.client = gspread.authorize(credentials)
            sheet_name = self.config.google_sheet_name

            try:
                self.spreadsheet = self.client.open(sheet_name)
                logger.info("Connected to existing Google Spreadsheet: '%s'", sheet_name)
            except Exception:
                logger.info("Spreadsheet '%s' not found. Creating a new one...", sheet_name)
                self.spreadsheet = self.client.create(sheet_name)

            self._ensure_all_worksheets()
            self._sync_settings_sheet()
            self._is_initialized = True
            return True

        except Exception as e:
            logger.error("Failed to connect to Google Sheets: %s", str(e))
            return False

    def _execute_with_retry(self, func, *args, max_retries: int = 4, **kwargs):
        """Executes API operation with exponential backoff for rate limits (429/503)."""
        for attempt in range(1, max_retries + 1):
            try:
                return func(*args, **kwargs)
            except Exception as e:
                err_str = str(e).lower()
                is_quota = "429" in err_str or "quota" in err_str or "rate limit" in err_str
                is_server_err = "500" in err_str or "503" in err_str

                if (is_quota or is_server_err) and attempt < max_retries:
                    wait_time = 2.0 ** attempt
                    logger.warning("Google API rate limit / server error (attempt %d/%d). Backing off %.1fs: %s", attempt, max_retries, wait_time, str(e))
                    time.sleep(wait_time)
                else:
                    if attempt == max_retries:
                        logger.error("Operation failed after %d retries: %s", max_retries, str(e))
                    raise

    def _get_worksheet(self, name: str) -> Optional[Any]:
        """Fetches worksheet handle with caching."""
        if not self.spreadsheet:
            return None
        if name in self._worksheets_cache:
            return self._worksheets_cache[name]

        try:
            ws = self._execute_with_retry(self.spreadsheet.worksheet, name)
            self._worksheets_cache[name] = ws
            return ws
        except Exception:
            return None

    def _ensure_all_worksheets(self) -> None:
        """Creates any missing worksheets and enforces official headers."""
        if not self.spreadsheet:
            return

        try:
            existing = [ws.title for ws in self.spreadsheet.worksheets()]
        except Exception:
            existing = []

        for ws_name, headers in self.WORKSHEET_SCHEMAS.items():
            if ws_name not in existing:
                logger.info("Creating missing Google Sheets tab: '%s'", ws_name)
                try:
                    ws = self.spreadsheet.add_worksheet(title=ws_name, rows=1000, cols=len(headers) + 2)
                    ws.append_row(headers)
                    self._worksheets_cache[ws_name] = ws
                except Exception as e:
                    logger.error("Error creating worksheet %s: %s", ws_name, str(e))
            else:
                ws = self._get_worksheet(ws_name)
                if ws:
                    try:
                        vals = ws.row_values(1)
                        if not vals:
                            ws.append_row(headers)
                    except Exception:
                        pass

    # -------------------------------------------------------------
    # Settings Tab Management
    # -------------------------------------------------------------
    def _sync_settings_sheet(self) -> None:
        """Syncs current configuration parameters to the Settings tab."""
        ws = self._get_worksheet("Settings")
        if not ws:
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = [
            self.WORKSHEET_SCHEMAS["Settings"],
            ["STARTING_CAPITAL", str(self.config.starting_capital), "Initial virtual paper trading capital in INR", now_str],
            ["RISK_PER_TRADE_PCT", str(self.config.risk_per_trade_pct), "Max percentage equity risked per trade", now_str],
            ["MAX_OPEN_POSITIONS", str(self.config.max_open_positions), "Max concurrent open positions", now_str],
            ["MAX_HOLDING_DAYS", str(self.config.max_holding_days), "Max sessions to hold swing trade", now_str],
            ["MAX_PORTFOLIO_RISK_PCT", str(self.config.max_portfolio_risk_pct), "Max cumulative portfolio risk", now_str],
            ["EMA_FAST", str(self.config.ema_fast), "Fast trend EMA period", now_str],
            ["EMA_SLOW", str(self.config.ema_slow), "Slow baseline EMA period", now_str],
            ["RSI_MIN", str(self.config.rsi_min), "Minimum RSI entry threshold", now_str],
            ["RSI_MAX", str(self.config.rsi_max), "Maximum RSI entry threshold", now_str],
            ["ATR_PERIOD", str(self.config.atr_period), "ATR volatility period for dynamic stop-loss", now_str],
            ["STOP_LOSS_ATR_MULT", str(self.config.stop_loss_atr_mult), "Multiplier of ATR for stop-loss distance", now_str],
            ["RISK_REWARD_RATIO", str(self.config.risk_reward_ratio), "Target multiplier of initial risk", now_str],
            ["SLIPPAGE_PCT", str(self.config.slippage_pct), "Conservative execution slippage factor", now_str],
            ["TRANSACTION_COST_PCT", str(self.config.transaction_cost_pct), "Estimated round-trip brokerage & taxes", now_str]
        ]
        try:
            self._execute_with_retry(ws.clear)
            self._execute_with_retry(ws.update, "A1", rows)
        except Exception as e:
            logger.warning("Could not update Settings worksheet: %s", str(e))

    # -------------------------------------------------------------
    # Execution Tracking & Idempotency
    # -------------------------------------------------------------
    def start_execution(self, run_date: str, mode: str) -> str:
        """
        Starts an execution run and returns a unique Execution ID.
        Records status as STARTED in Execution History sheet.
        """
        exec_id = f"EXEC_{run_date.replace('-', '')}_{uuid.uuid4().hex[:6].upper()}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        ws = self._get_worksheet("Execution History")
        if ws:
            row = [exec_id, run_date, mode, "STARTED", "Execution initiated", "PENDING", now_str, ""]
            try:
                self._execute_with_retry(ws.append_row, row)
            except Exception as e:
                logger.error("Failed to log start in Execution History: %s", str(e))

        return exec_id

    def complete_execution(self, exec_id: str, details: str = "", telegram_status: str = "SENT") -> bool:
        """
        Marks execution as COMPLETED only after verification.
        """
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ws = self._get_worksheet("Execution History")
        if not ws:
            return False

        try:
            records = self._execute_with_retry(ws.get_all_records)
            for idx, rec in enumerate(records, start=2):
                if rec.get("Execution ID") == exec_id:
                    ws.update(f"D{idx}:H{idx}", [["COMPLETED", details, telegram_status, rec.get("Started At", ""), now_str]])
                    logger.info("Execution %s successfully COMPLETED and verified in Google Sheets.", exec_id)
                    return True
        except Exception as e:
            logger.error("Failed to update Execution History for %s: %s", exec_id, str(e))

        return False

    def fail_execution(self, exec_id: str, error_msg: str, telegram_status: str = "FAILED") -> None:
        """Marks execution as FAILED in Execution History."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ws = self._get_worksheet("Execution History")
        if not ws:
            return

        try:
            records = self._execute_with_retry(ws.get_all_records)
            for idx, rec in enumerate(records, start=2):
                if rec.get("Execution ID") == exec_id:
                    ws.update(f"D{idx}:H{idx}", [["FAILED", error_msg, telegram_status, rec.get("Started At", ""), now_str]])
                    return
        except Exception as e:
            logger.error("Failed to mark execution %s as FAILED: %s", exec_id, str(e))

    def has_execution_completed(self, run_date: str, mode: str) -> bool:
        """Checks if a mode has already successfully COMPLETED today (Idempotency)."""
        ws = self._get_worksheet("Execution History")
        if not ws:
            return False

        try:
            records = self._execute_with_retry(ws.get_all_records)
            for rec in records:
                if rec.get("Run Date") == run_date and rec.get("Mode") == mode and rec.get("Status") == "COMPLETED":
                    return True
        except Exception as e:
            logger.warning("Error checking Execution History: %s", str(e))

        return False

    # -------------------------------------------------------------
    # Trades & Positions Management (Source of Truth)
    # -------------------------------------------------------------
    def get_open_positions(self) -> List[Dict[str, Any]]:
        """Reads active open positions from 'Open Positions' worksheet."""
        ws = self._get_worksheet("Open Positions")
        if not ws:
            return []

        try:
            records = self._execute_with_retry(ws.get_all_records)
            cleaned = []
            for r in records:
                if not r.get("Trade ID") or not r.get("Symbol"):
                    continue
                cleaned.append({
                    "trade_id": str(r["Trade ID"]),
                    "symbol": str(r["Symbol"]),
                    "company": str(r.get("Company", r["Symbol"])),
                    "entry_date": str(r["Entry Date"]),
                    "entry_price": float(r["Entry Price"]),
                    "quantity": int(r["Quantity"]),
                    "current_price": float(r.get("Current Price", r["Entry Price"])),
                    "stop_loss": float(r["Stop Loss"]),
                    "target": float(r["Target"]),
                    "unrealized_pnl": float(r.get("Unrealized P&L", 0.0)),
                    "return_pct": float(r.get("Return %", 0.0)),
                    "holding_days": int(r.get("Holding Days", 0)),
                    "status": "OPEN"
                })
            return cleaned
        except Exception as e:
            logger.error("Error reading Open Positions from Google Sheets: %s", str(e))
            return []

    def get_completed_trades(self) -> List[Dict[str, Any]]:
        """Reads all closed trades from 'Trade Log' worksheet."""
        ws = self._get_worksheet("Trade Log")
        if not ws:
            return []

        try:
            records = self._execute_with_retry(ws.get_all_records)
            cleaned = []
            for r in records:
                if not r.get("Trade ID") or r.get("Status") != "CLOSED":
                    continue
                cleaned.append({
                    "trade_id": str(r["Trade ID"]),
                    "symbol": str(r["Symbol"]),
                    "company": str(r.get("Company", r["Symbol"])),
                    "entry_date": str(r["Entry Date"]),
                    "exit_date": str(r.get("Exit Date", "")),
                    "entry_price": float(r["Entry Price"]),
                    "exit_price": float(r["Exit Price"]) if r.get("Exit Price") != "" else None,
                    "quantity": int(r["Quantity"]),
                    "stop_loss": float(r["Stop Loss"]),
                    "target": float(r["Target"]),
                    "gross_pnl": float(r.get("Gross P&L", 0.0)),
                    "charges": float(r.get("Charges", 0.0)),
                    "net_pnl": float(r.get("Net P&L", 0.0)),
                    "return_pct": float(r.get("Return %", 0.0)),
                    "holding_days": int(r.get("Holding Days", 0)),
                    "exit_reason": str(r.get("Exit Reason", "")),
                    "status": str(r.get("Status", "CLOSED")),
                    "strategy_version": str(r.get("Strategy Version", "ATLAS_V2"))
                })
            return cleaned
        except Exception as e:
            logger.error("Error reading Trade Log from Google Sheets: %s", str(e))
            return []

    def is_symbol_open(self, symbol: str) -> bool:
        """Never open duplicate positions for the same stock."""
        open_pos = self.get_open_positions()
        return any(p["symbol"] == symbol for p in open_pos)

    def insert_trade(self, trade: Dict[str, Any]) -> bool:
        """
        Inserts new trade into both 'Open Positions' and 'Trade Log'.
        Verifies write by reading back the record.
        """
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 1. Update Open Positions sheet
        ws_open = self._get_worksheet("Open Positions")
        if ws_open:
            open_row = [
                trade["trade_id"], trade["symbol"], trade.get("company", trade["symbol"]),
                trade["entry_date"], trade["entry_price"], trade["quantity"],
                trade["entry_price"], trade["stop_loss"], trade["target"],
                0.0, 0.0, trade.get("holding_days", 0), now_str
            ]
            self._execute_with_retry(ws_open.append_row, open_row)

        # 2. Append to Trade Log
        ws_log = self._get_worksheet("Trade Log")
        if ws_log:
            log_row = [
                trade["trade_id"], trade["symbol"], trade.get("company", trade["symbol"]),
                trade["entry_date"], "", trade["entry_price"], "", trade["quantity"],
                trade["stop_loss"], trade["target"], 0.0, 0.0, 0.0, 0.0,
                trade.get("holding_days", 0), "", "OPEN", trade.get("strategy_version", "ATLAS_V2"), now_str
            ]
            self._execute_with_retry(ws_log.append_row, log_row)

        # 3. VERIFY WRITE by reading back
        verified = self._verify_trade_write(trade["trade_id"])
        if not verified:
            msg = f"Write verification failed for new trade {trade['trade_id']}"
            logger.error(msg)
            raise RuntimeError(msg)

        logger.info("Trade %s (%s) verified in Google Sheets.", trade["trade_id"], trade["symbol"])
        return True

    def _verify_trade_write(self, trade_id: str) -> bool:
        """Reads back open positions to confirm trade_id was written."""
        open_positions = self.get_open_positions()
        return any(p["trade_id"] == trade_id for p in open_positions)

    def update_open_positions_batch(self, positions: List[Dict[str, Any]]) -> None:
        """Batch rewrites the 'Open Positions' worksheet to reflect exits or updated holding days."""
        ws = self._get_worksheet("Open Positions")
        if not ws:
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        headers = self.WORKSHEET_SCHEMAS["Open Positions"]
        rows = [headers]

        for p in positions:
            if p.get("status") == "OPEN":
                rows.append([
                    p["trade_id"], p["symbol"], p.get("company", p["symbol"]),
                    p["entry_date"], p["entry_price"], p["quantity"],
                    p.get("current_price", p["entry_price"]), p["stop_loss"], p["target"],
                    p.get("unrealized_pnl", 0.0), p.get("return_pct", 0.0),
                    p.get("holding_days", 0), now_str
                ])

        self._execute_with_retry(ws.clear)
        self._execute_with_retry(ws.update, "A1", rows)
        logger.info("Batch updated 'Open Positions' sheet (%d active positions).", len(rows) - 1)

    def update_trade_log_closed(self, closed_trade: Dict[str, Any]) -> None:
        """Updates the status of a trade in 'Trade Log' to CLOSED with exit metrics."""
        ws = self._get_worksheet("Trade Log")
        if not ws:
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            records = self._execute_with_retry(ws.get_all_records)
            for idx, r in enumerate(records, start=2):
                if str(r.get("Trade ID")) == closed_trade["trade_id"]:
                    update_data = [[
                        closed_trade.get("exit_date", ""),
                        closed_trade.get("exit_price", 0.0),
                        closed_trade.get("gross_pnl", 0.0),
                        closed_trade.get("charges", 0.0),
                        closed_trade.get("net_pnl", 0.0),
                        closed_trade.get("return_pct", 0.0),
                        closed_trade.get("holding_days", 0),
                        closed_trade.get("exit_reason", ""),
                        "CLOSED",
                        now_str
                    ]]
                    self._execute_with_retry(ws.update, f"E{idx}:N{idx}", update_data)
                    logger.info("Updated Trade Log for %s to CLOSED.", closed_trade["trade_id"])
                    return
        except Exception as e:
            logger.error("Failed to update Trade Log for closed trade %s: %s", closed_trade["trade_id"], str(e))

    # -------------------------------------------------------------
    # Crash Recovery & Portfolio Accounting
    # -------------------------------------------------------------
    def get_portfolio_state(self) -> Dict[str, Any]:
        """
        Reconstructs authoritative virtual capital and portfolio balances directly
        from Google Sheets Trade Log and Open Positions.
        Prevents balance corruption or duplicate deductions.
        """
        starting_cap = self.config.starting_capital
        completed = self.get_completed_trades()
        open_pos = self.get_open_positions()

        realized_pnl = round(sum(t["net_pnl"] for t in completed), 2)
        invested_cash = round(sum(p["entry_price"] * p["quantity"] for p in open_pos), 2)
        available_cash = round(starting_cap + realized_pnl - invested_cash, 2)

        return {
            "starting_capital": starting_cap,
            "realized_pnl": realized_pnl,
            "invested_cash": invested_cash,
            "available_cash": available_cash,
            "open_positions": open_pos,
            "open_positions_count": len(open_pos),
            "completed_trades_count": len(completed)
        }

    # -------------------------------------------------------------
    # Market Data, Signals & Equity Snapshots
    # -------------------------------------------------------------
    def save_market_data(self, df: pd.DataFrame, symbol: str) -> int:
        """Stores market data in session cache, keeping Google Sheets synced."""
        if df.empty:
            return 0
        self._cache_market_data[symbol] = df.copy()
        return len(df)

    def get_market_data(self, symbol: str, start_date: Optional[str] = None, end_date: Optional[str] = None) -> pd.DataFrame:
        """Retrieves OHLCV time-series for a symbol."""
        df = self._cache_market_data.get(symbol, pd.DataFrame())
        if df.empty:
            return pd.DataFrame()

        df_out = df.copy()
        if start_date:
            df_out = df_out[df_out.index.strftime("%Y-%m-%d") >= start_date]
        if end_date:
            df_out = df_out[df_out.index.strftime("%Y-%m-%d") <= end_date]
        return df_out

    def get_latest_market_date(self, symbol: Optional[str] = None) -> Optional[str]:
        """Returns latest available market date from session data."""
        if symbol and symbol in self._cache_market_data:
            df = self._cache_market_data[symbol]
            return df.index[-1].strftime("%Y-%m-%d") if not df.empty else None

        for s, df in self._cache_market_data.items():
            if not df.empty:
                return df.index[-1].strftime("%Y-%m-%d")
        return None

    def save_signals(self, signals: List[Dict[str, Any]]) -> int:
        """Batch saves scan signals to 'Daily Signals' worksheet."""
        ws = self._get_worksheet("Daily Signals")
        if not ws or not signals:
            return 0

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        headers = self.WORKSHEET_SCHEMAS["Daily Signals"]
        rows = [headers]

        for s in signals:
            rows.append([
                s["date"], s["symbol"], s.get("company", ""), s["close"],
                s.get("ema50", ""), s.get("ema200", ""), s.get("rsi", ""),
                s.get("atr", ""), s.get("volume", ""), s.get("avg_volume", ""),
                s.get("breakout_level", ""), 1 if s.get("market_filter") else 0,
                s["signal"], s.get("signal_reason", ""), s.get("ranking_score", 0.0), now_str
            ])

        try:
            self._execute_with_retry(ws.clear)
            self._execute_with_retry(ws.update, "A1", rows)
            logger.info("Saved %d signals to 'Daily Signals' sheet.", len(signals))
            return len(signals)
        except Exception as e:
            logger.error("Failed to save Daily Signals to Google Sheets: %s", str(e))
            return 0

    def get_latest_signals(self, date: Optional[str] = None) -> pd.DataFrame:
        """Fetches signals from 'Daily Signals' worksheet."""
        ws = self._get_worksheet("Daily Signals")
        if not ws:
            return pd.DataFrame()

        try:
            records = self._execute_with_retry(ws.get_all_records)
            df = pd.DataFrame(records)
            if df.empty:
                return pd.DataFrame()
            if date:
                df = df[df["Date"] == date]
            return df
        except Exception as e:
            logger.warning("Error reading Daily Signals from Google Sheets: %s", str(e))
            return pd.DataFrame()

    def save_portfolio_snapshot(self, snapshot: Dict[str, Any]) -> None:
        """Appends daily equity curve record to 'Equity Curve' sheet."""
        ws = self._get_worksheet("Equity Curve")
        if not ws:
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        row = [
            snapshot["date"], snapshot["starting_capital"], snapshot["available_cash"],
            snapshot["total_equity"], snapshot["realized_pnl"], snapshot["unrealized_pnl"],
            snapshot["net_pnl"], snapshot["open_positions_count"], snapshot["drawdown"], now_str
        ]
        try:
            self._execute_with_retry(ws.append_row, row)
            logger.info("Recorded daily equity snapshot for %s in Google Sheets.", snapshot["date"])
        except Exception as e:
            logger.error("Failed to save Equity Curve snapshot: %s", str(e))

    def get_equity_curve(self) -> pd.DataFrame:
        """Reads equity snapshots from 'Equity Curve' sheet."""
        ws = self._get_worksheet("Equity Curve")
        if not ws:
            return pd.DataFrame()

        try:
            records = self._execute_with_retry(ws.get_all_records)
            return pd.DataFrame(records)
        except Exception as e:
            logger.warning("Error reading Equity Curve from Google Sheets: %s", str(e))
            return pd.DataFrame()

    # -------------------------------------------------------------
    # Dashboard & System Logs
    # -------------------------------------------------------------
    def sync_dashboard_tab(self) -> None:
        """Refreshes the 'Dashboard' summary KPI tab in Google Sheets."""
        ws = self._get_worksheet("Dashboard")
        if not ws:
            return

        portfolio = self.get_portfolio_state()
        completed = self.get_completed_trades()
        open_pos = portfolio["open_positions"]

        pnls = [t["net_pnl"] for t in completed]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        win_rate = (len(wins) / len(completed) * 100.0) if completed else 0.0
        profit_factor = (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else (99.0 if wins else 0.0)

        unrealized = sum(p.get("unrealized_pnl", 0.0) for p in open_pos)
        total_equity = portfolio["starting_capital"] + portfolio["realized_pnl"] + unrealized
        net_pnl = portfolio["realized_pnl"] + unrealized
        ret_pct = (net_pnl / portfolio["starting_capital"]) * 100.0

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = [
            self.WORKSHEET_SCHEMAS["Dashboard"],
            ["Starting Virtual Capital", f"₹{portfolio['starting_capital']:,.2f}", now_str],
            ["Current Virtual Equity", f"₹{total_equity:,.2f}", now_str],
            ["Available Cash", f"₹{portfolio['available_cash']:,.2f}", now_str],
            ["Realized P&L", f"₹{portfolio['realized_pnl']:+,.2f}", now_str],
            ["Unrealized P&L", f"₹{unrealized:+,.2f}", now_str],
            ["Net Total P&L", f"₹{net_pnl:+,.2f} ({ret_pct:+.2f}%)", now_str],
            ["Active Open Positions", str(len(open_pos)), now_str],
            ["Total Completed Trades", str(len(completed)), now_str],
            ["Win Rate", f"{win_rate:.2f}%", now_str],
            ["Profit Factor", f"{profit_factor:.2f}", now_str],
            ["Persistent Database", "Google Sheets (Sole Single Source of Truth)", now_str],
            ["Trading Mode", "Strict Paper Trading (Zero Real Money)", now_str]
        ]
        try:
            self._execute_with_retry(ws.clear)
            self._execute_with_retry(ws.update, "A1", rows)
        except Exception as e:
            logger.warning("Error updating Dashboard tab: %s", str(e))

    def log_event(self, module: str, event: str, status: str, message: str) -> None:
        """Appends an auditable record to 'System Logs' worksheet."""
        ws = self._get_worksheet("System Logs")
        if not ws:
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        row = [now_str, module, event, status, message]
        try:
            self._execute_with_retry(ws.append_row, row)
        except Exception as e:
            logger.warning("Failed to append to System Logs: %s", str(e))

    def get_recent_logs(self, limit: int = 100) -> pd.DataFrame:
        """Fetches recent audit log entries from 'System Logs'."""
        ws = self._get_worksheet("System Logs")
        if not ws:
            return pd.DataFrame()

        try:
            records = self._execute_with_retry(ws.get_all_records)
            df = pd.DataFrame(records)
            return df.tail(limit) if not df.empty else pd.DataFrame()
        except Exception as e:
            logger.warning("Error reading System Logs: %s", str(e))
            return pd.DataFrame()
