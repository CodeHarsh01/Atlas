"""Google Sheets writer with automatic worksheet creation, queuing, and batching."""

from __future__ import annotations

import base64
import json
import logging
from collections import deque
from datetime import datetime
from typing import Any, Optional

import gspread
import pytz
from google.oauth2.service_account import Credentials

from bot.config import SecretsConfig
from bot.paper_engine import PaperTrade, TradeStats

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

TRADES_HEADERS = [
    "Trade ID",
    "Symbol",
    "Timeframe",
    "Entry Time",
    "Entry Price",
    "Initial SL",
    "Target",
    "Risk Points",
    "Qty",
    "Equity Before Trade",
    "Risk Amount",
    "Status",
    "Target Hit",
    "Target Hit Time",
    "Current/Final SL",
    "Exit Time",
    "Exit Price",
    "Exit Reason",
    "PnL Points",
    "PnL (R)",
    "PnL Amount",
    "Equity After Trade",
]

SUMMARY_HEADERS = ["Metric", "Value"]
LOG_HEADERS = ["Timestamp", "Level", "Event", "Details"]


def _trade_to_row(trade: PaperTrade) -> list[Any]:
    return [
        trade.id,
        trade.symbol,
        trade.timeframe,
        trade.entry_time,
        round(trade.entry_price, 4),
        round(trade.initial_sl, 4),
        round(trade.target, 4),
        round(trade.risk_points, 4),
        trade.qty,
        round(trade.equity_before, 2),
        round(trade.risk_amount, 2),
        trade.status,
        "YES" if trade.target_hit else "NO",
        trade.target_hit_time or "",
        round(trade.current_sl, 4),
        trade.exit_time or "",
        round(trade.exit_price, 4) if trade.exit_price is not None else "",
        trade.exit_reason or "",
        round(trade.pnl_points, 4) if trade.pnl_points is not None else "",
        round(trade.pnl_r, 4) if trade.pnl_r is not None else "",
        round(trade.pnl_amount, 2) if trade.pnl_amount is not None else "",
        round(trade.equity_after, 2) if trade.equity_after is not None else "",
    ]


class SheetsWriter:
    """Non-blocking Google Sheets writer with queued retries and batched updates."""

    def __init__(self, secrets: SecretsConfig, timezone: str = "Asia/Kolkata") -> None:
        self.enabled = secrets.sheets_enabled
        self._service_account_file = secrets.google_service_account_file
        self._service_account_json = secrets.google_service_account_json
        self._sheet_name = secrets.google_sheet_name
        self._tz = pytz.timezone(timezone)

        self._spreadsheet: Optional[gspread.Spreadsheet] = None
        self._ws_trades: Optional[gspread.Worksheet] = None
        self._ws_summary: Optional[gspread.Worksheet] = None
        self._ws_log: Optional[gspread.Worksheet] = None
        self._trade_row_cache: dict[str, int] = {}

        self._pending_trade_appends: deque[PaperTrade] = deque()
        self._pending_trade_updates: dict[str, PaperTrade] = {}
        self._pending_summary: Optional[TradeStats] = None
        self._pending_logs: deque[list[str]] = deque()

        if not self.enabled:
            logger.info("Google Sheets integration disabled (credentials not configured).")

    def _load_credentials(self) -> Credentials:
        """Load Google service account credentials from inline JSON/base64 env var or file."""
        if self._service_account_json:
            raw = self._service_account_json.strip()
            if not raw.startswith("{"):
                raw = base64.b64decode(raw).decode("utf-8")
            info = json.loads(raw)
            return Credentials.from_service_account_info(info, scopes=SCOPES)
        return Credentials.from_service_account_file(self._service_account_file, scopes=SCOPES)

    def _connect(self) -> None:
        if not self.enabled:
            return
        if self._spreadsheet is not None:
            return
        creds = self._load_credentials()
        client = gspread.authorize(creds)
        self._spreadsheet = client.open(self._sheet_name)
        self._ws_trades = self._ensure_worksheet("Trades", TRADES_HEADERS)
        self._ws_summary = self._ensure_worksheet("Summary", SUMMARY_HEADERS)
        self._ws_log = self._ensure_worksheet("Log", LOG_HEADERS)
        self._refresh_trade_row_cache()

    def _ensure_worksheet(self, title: str, headers: list[str]) -> gspread.Worksheet:
        assert self._spreadsheet is not None
        try:
            ws = self._spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self._spreadsheet.add_worksheet(title=title, rows=1000, cols=max(20, len(headers)))
            ws.append_row(headers, value_input_option="USER_ENTERED")
            return ws

        first_row = ws.row_values(1)
        if not first_row:
            ws.append_row(headers, value_input_option="USER_ENTERED")
        return ws

    def _refresh_trade_row_cache(self) -> None:
        if self._ws_trades is None:
            return
        col_values = self._ws_trades.col_values(1)
        self._trade_row_cache = {
            tid: idx for idx, tid in enumerate(col_values, start=1) if idx > 1 and tid
        }

    def queue_trade_entry(self, trade: PaperTrade) -> None:
        """Queue a newly opened trade to be appended to the Trades sheet."""
        if not self.enabled:
            return
        self._pending_trade_appends.append(trade)
        self.flush()

    def queue_trade_update(self, trade: PaperTrade) -> None:
        """Queue an update to an existing trade row (target hit, trail, or exit)."""
        if not self.enabled:
            return
        self._pending_trade_updates[trade.id] = trade
        self.flush()

    def queue_summary(self, stats: TradeStats) -> None:
        """Queue a Summary worksheet update."""
        if not self.enabled:
            return
        self._pending_summary = stats
        self.flush()

    def queue_log(self, level: str, event: str, details: str = "") -> None:
        """Queue a timestamped event row for the Log worksheet."""
        if not self.enabled:
            return
        ts = datetime.now(self._tz).strftime("%Y-%m-%d %H:%M:%S")
        self._pending_logs.append([ts, level, event, details])

    def flush(self) -> bool:
        """Flush all queued operations to Google Sheets. Returns True if all succeeded."""
        if not self.enabled:
            return True

        try:
            self._connect()

            # 1. Append new trades in one batch
            if self._pending_trade_appends and self._ws_trades is not None:
                trades_to_append = list(self._pending_trade_appends)
                rows = [_trade_to_row(t) for t in trades_to_append]
                self._ws_trades.append_rows(rows, value_input_option="USER_ENTERED")
                self._pending_trade_appends.clear()
                self._refresh_trade_row_cache()

            # 2. Batch-update existing trade rows
            if self._pending_trade_updates and self._ws_trades is not None:
                batch_data: list[dict[str, Any]] = []
                still_missing: dict[str, PaperTrade] = {}
                for tid, trade in self._pending_trade_updates.items():
                    row_idx = self._trade_row_cache.get(tid)
                    if row_idx is None:
                        self._refresh_trade_row_cache()
                        row_idx = self._trade_row_cache.get(tid)
                    if row_idx is None:
                        still_missing[tid] = trade
                        continue
                    batch_data.append(
                        {
                            "range": f"A{row_idx}:V{row_idx}",
                            "values": [_trade_to_row(trade)],
                        }
                    )
                if batch_data:
                    self._ws_trades.batch_update(batch_data, value_input_option="USER_ENTERED")
                if still_missing:
                    # Append any trade that wasn't yet on the sheet
                    rows = [_trade_to_row(t) for t in still_missing.values()]
                    self._ws_trades.append_rows(rows, value_input_option="USER_ENTERED")
                    self._refresh_trade_row_cache()
                self._pending_trade_updates.clear()

            # 3. Update Summary worksheet
            if self._pending_summary is not None and self._ws_summary is not None:
                s = self._pending_summary
                summary_rows = [
                    SUMMARY_HEADERS,
                    ["Total Trades", s.total_trades],
                    ["Wins", s.wins],
                    ["Losses", s.losses],
                    ["Win Rate (%)", round(s.win_rate, 2)],
                    ["Total PnL Points", round(s.total_pnl_points, 2)],
                    ["Avg Points / Trade", round(s.avg_points_per_trade, 2)],
                    ["Target Hits", s.target_hits],
                    ["Best Trade (pts)", round(s.best_trade, 2)],
                    ["Worst Trade (pts)", round(s.worst_trade, 2)],
                    ["Total PnL Amount", round(s.total_pnl_amount, 2)],
                    ["Current Paper Equity", round(s.current_equity, 2)],
                    ["Peak Equity", round(s.peak_equity, 2)],
                    ["Max Drawdown (%)", round(s.max_drawdown_pct, 2)],
                    ["Total Return (%)", round(s.total_return_pct, 2)],
                    ["Last Updated", datetime.now(self._tz).strftime("%Y-%m-%d %H:%M:%S")],
                ]
                self._ws_summary.update(
                    range_name=f"A1:B{len(summary_rows)}",
                    values=summary_rows,
                    value_input_option="USER_ENTERED",
                )
                self._pending_summary = None

            # 4. Append Log rows in one batch
            if self._pending_logs and self._ws_log is not None:
                log_rows = list(self._pending_logs)
                self._ws_log.append_rows(log_rows, value_input_option="USER_ENTERED")
                self._pending_logs.clear()

            return True
        except Exception as exc:
            logger.error("Google Sheets flush failed (queued for retry): %s", exc)
            # Reset connection on error so next attempt reconnects cleanly
            self._spreadsheet = None
            return False
