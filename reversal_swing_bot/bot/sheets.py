"""Google Sheets output (batched writes, retries, never blocks trading).

Service-account credentials come from ``GOOGLE_SERVICE_ACCOUNT_FILE`` and the
spreadsheet name from ``GOOGLE_SHEET_NAME``. If either is absent the client is a
silent no-op, which keeps the bot usable with SQLite + Telegram only.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from .paper_engine import PaperTrade


LOGGER = logging.getLogger(__name__)

TRADE_HEADERS = [
    "Trade ID",
    "Symbol",
    "Signal Date",
    "Entry Time",
    "Entry Price",
    "Initial SL",
    "Target",
    "Risk Points",
    "Trail Distance",
    "Qty",
    "Equity Before",
    "Risk Amount",
    "Status",
    "Target Hit",
    "Target Hit Time",
    "Current/Final SL",
    "Signal Status",
    "Exit Time",
    "Exit Price",
    "Exit Reason",
    "PnL Points",
    "PnL (R)",
    "PnL Amount",
    "Equity After",
]

SIGNAL_HEADERS = [
    "Date",
    "Symbol",
    "Scan Price",
    "EMA20",
    "EMA50",
    "EMA100",
    "ATR",
    "Decision",
    "Reason",
    "Quote Staleness (s)",
    "Final Status",
]

SCAN_HEADERS = [
    "Date",
    "Job",
    "Start",
    "Duration",
    "Status",
    "Symbols Scanned",
    "Stale Symbols",
    "Avg Quote Staleness",
    "Max Quote Staleness",
    "Signals",
    "Entered",
    "Skipped",
]

LOG_HEADERS = ["Timestamp", "Level", "Job", "Message"]
SUMMARY_HEADERS = ["Metric", "Value"]

SUMMARY_ORDER = [
    ("total_trades", "Total Trades"),
    ("wins", "Wins"),
    ("losses", "Losses"),
    ("win_rate_pct", "Win Rate %"),
    ("total_points", "Total Points"),
    ("avg_points", "Average Points / Trade"),
    ("avg_r", "Average R / Trade"),
    ("target_hits", "Target Hits"),
    ("signals_confirmed", "Signals Confirmed"),
    ("signals_flipped", "Signals Flipped"),
    ("flip_rate_pct", "Flip Rate %"),
    ("skipped_count", "Skipped Count"),
    ("best_trade", "Best Trade"),
    ("worst_trade", "Worst Trade"),
    ("current_equity", "Current Equity"),
    ("peak_equity", "Peak Equity"),
    ("max_drawdown_pct", "Max Drawdown %"),
    ("return_pct", "Return % Since Start"),
]


class SheetsClient:
    """Best-effort Google Sheets writer. Every public method is failure-safe."""

    def __init__(
        self,
        service_account_file: str | Path | None,
        sheet_name: str | None,
        *,
        base_dir: str | Path | None = None,
        service_account_info: Optional[dict[str, Any]] = None,
        enabled: Optional[bool] = None,
        max_retries: int = 3,
        retry_backoff_seconds: float = 1.0,
        sleep_func: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_dir = Path(base_dir) if base_dir else Path.cwd()
        self.sheet_name = (sheet_name or "").strip()
        raw_file = str(service_account_file or "").strip()
        self.service_account_file: Optional[Path] = None
        if raw_file:
            path = Path(raw_file)
            self.service_account_file = path if path.is_absolute() else self.base_dir / path
        self._service_account_info = service_account_info
        self.max_retries = max(1, int(max_retries))
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._sleep = sleep_func
        if enabled is False:
            self._enabled = False
        elif enabled is True:
            self._enabled = True
        else:
            self._enabled = bool(
                self.sheet_name
                and (
                    self._service_account_info is not None
                    or (
                        self.service_account_file is not None
                        and self.service_account_file.exists()
                    )
                )
            )
        self._client: Any = None
        self._spreadsheet: Any = None
        self._worksheets: dict[str, Any] = {}

    @classmethod
    def from_env(cls, base_dir: str | Path) -> "SheetsClient":
        """Build from env; accepts raw JSON or a file path for credentials."""
        raw_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
        raw_file = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
        info: Optional[dict[str, Any]] = None
        if raw_json:
            if raw_json.lstrip().startswith("{"):
                try:
                    parsed = json.loads(raw_json)
                    info = parsed if isinstance(parsed, dict) else None
                except json.JSONDecodeError:
                    LOGGER.error(
                        "GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON; Sheets disabled"
                    )
                    info = None
                    raw_file = ""
            else:
                # Accept a path in the JSON variable for local convenience.
                raw_file = raw_json
        return cls(
            raw_file or os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", ""),
            os.environ.get("GOOGLE_SHEET_NAME", ""),
            base_dir=base_dir,
            service_account_info=info,
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ----------------------------------------------------------------- plumbing
    def _ensure(self) -> bool:
        if not self._enabled:
            return False
        if self._spreadsheet is not None:
            return True
        if self._service_account_info is None and (
            not self.service_account_file or not self.service_account_file.exists()
        ):
            LOGGER.warning("Google Sheets disabled: service account credentials not found")
            self._enabled = False
            return False
        try:
            import gspread
            from google.oauth2.service_account import Credentials

            scopes = [
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive",
            ]
            if self._service_account_info is not None:
                credentials = Credentials.from_service_account_info(
                    self._service_account_info, scopes=scopes
                )
            else:
                credentials = Credentials.from_service_account_file(
                    str(self.service_account_file), scopes=scopes
                )
            self._client = gspread.authorize(credentials)
            try:
                self._spreadsheet = self._client.open(self.sheet_name)
            except Exception:
                self._spreadsheet = self._client.open_by_key(self.sheet_name)
            return True
        except Exception as exc:  # noqa: BLE001
            LOGGER.error("Google Sheets disabled: %s", type(exc).__name__)
            self._enabled = False
            return False

    def _retry(self, operation: Callable[[], Any], label: str) -> Any:
        for attempt in range(1, self.max_retries + 1):
            try:
                return operation()
            except Exception as exc:  # noqa: BLE001
                if attempt < self.max_retries:
                    LOGGER.warning(
                        "Sheets %s failed (attempt %s/%s): %s",
                        label,
                        attempt,
                        self.max_retries,
                        type(exc).__name__,
                    )
                    self._sleep(self.retry_backoff_seconds * attempt)
                else:
                    LOGGER.error(
                        "Sheets %s failed permanently: %s", label, type(exc).__name__
                    )
        return None

    def _worksheet(self, title: str, headers: Sequence[str]) -> Any:
        if not self._ensure():
            return None
        if title in self._worksheets:
            return self._worksheets[title]
        try:
            import gspread

            try:
                worksheet = self._spreadsheet.worksheet(title)
            except gspread.WorksheetNotFound:
                worksheet = self._spreadsheet.add_worksheet(
                    title=title, rows=1000, cols=max(len(headers), 10)
                )
            values = worksheet.get_all_values()
            if not values:
                worksheet.update(values=[list(headers)], range_name="A1")
            self._worksheets[title] = worksheet
            return worksheet
        except Exception as exc:  # noqa: BLE001
            LOGGER.error("Could not open/create sheet %s: %s", title, type(exc).__name__)
            return None

    def _batch_write(
        self,
        worksheet: Any,
        headers: Sequence[str],
        key_columns: Sequence[int],
        rows: Sequence[Sequence[Any]],
    ) -> bool:
        """Upsert rows by key in a single Spreadsheet.batch_update call."""
        if worksheet is None or not rows:
            return False

        def operation() -> bool:
            existing_values = worksheet.get_all_values()
            if not existing_values:
                existing_values = [list(headers)]
            key_to_row: dict[tuple[Any, ...], int] = {}
            for row_number, row in enumerate(existing_values[1:], start=2):
                key = tuple(row[col] if col < len(row) else "" for col in key_columns)
                if any(str(part).strip() for part in key):
                    key_to_row[key] = row_number

            next_row = max(len(existing_values) + 1, 2)
            updates: list[dict[str, Any]] = []
            new_rows = 0
            for row in rows:
                values = list(row)
                key = tuple(str(values[col]) if col < len(values) else "" for col in key_columns)
                row_number = key_to_row.get(key)
                if row_number is None:
                    row_number = next_row
                    next_row += 1
                    new_rows += 1
                    key_to_row[key] = row_number
                last_col = _column_letter(len(headers))
                updates.append(
                    {
                        "range": f"'{worksheet.title}'!A{row_number}:{last_col}{row_number}",
                        "values": [values],
                    }
                )
            if new_rows:
                worksheet.add_rows(new_rows)
            self._spreadsheet.batch_update(updates, value_input_option="USER_ENTERED")
            return True

        return bool(self._retry(operation, f"write {worksheet.title}"))

    # ------------------------------------------------------------------- public
    def sync_trades(self, trades: Sequence[PaperTrade]) -> bool:
        """Append new trades and update existing rows by Trade ID."""
        if not self._enabled or not trades:
            return False
        worksheet = self._worksheet("Trades", TRADE_HEADERS)
        if worksheet is None:
            return False
        rows = [_trade_row(trade) for trade in trades]
        return self._batch_write(worksheet, TRADE_HEADERS, [0], rows)

    def sync_signals(self, signals: Sequence[dict[str, Any]]) -> bool:
        """Upsert signal rows by (Date, Symbol)."""
        if not self._enabled or not signals:
            return False
        worksheet = self._worksheet("Signals", SIGNAL_HEADERS)
        if worksheet is None:
            return False
        rows = [_signal_row(signal) for signal in signals]
        return self._batch_write(worksheet, SIGNAL_HEADERS, [0, 1], rows)

    def upsert_scan(self, scan: dict[str, Any]) -> bool:
        """Upsert the one Scans row for this (Date, Job)."""
        if not self._enabled or not scan:
            return False
        worksheet = self._worksheet("Scans", SCAN_HEADERS)
        if worksheet is None:
            return False
        row = [
            scan.get("date", ""),
            scan.get("job", ""),
            scan.get("start", ""),
            _number(scan.get("duration_seconds")),
            scan.get("status", ""),
            scan.get("symbols_scanned", 0),
            scan.get("stale_count", 0),
            _number(scan.get("avg_staleness")),
            _number(scan.get("max_staleness")),
            scan.get("signals_found", 0),
            scan.get("trades_entered", 0),
            scan.get("skipped", 0),
        ]
        return self._batch_write(worksheet, SCAN_HEADERS, [0, 1], [row])

    def write_summary(self, metrics: dict[str, Any]) -> bool:
        """Rewrite the Summary metric/value table."""
        if not self._enabled or not metrics:
            return False
        worksheet = self._worksheet("Summary", SUMMARY_HEADERS)
        if worksheet is None:
            return False
        rows = [list(SUMMARY_HEADERS)]
        for key, label in SUMMARY_ORDER:
            rows.append([label, _summary_value(metrics.get(key))])

        def operation() -> bool:
            worksheet.update(values=rows, range_name="A1:B" + str(len(rows)))
            return True

        return bool(self._retry(operation, "write Summary"))

    def append_logs(self, events: Sequence[dict[str, Any]]) -> bool:
        """Append timestamped log rows in one batched call."""
        if not self._enabled or not events:
            return False
        worksheet = self._worksheet("Log", LOG_HEADERS)
        if worksheet is None:
            return False
        rows = [
            [
                event.get("timestamp", datetime.now().isoformat(timespec="seconds")),
                event.get("level", "INFO"),
                event.get("job", ""),
                str(event.get("message", ""))[:2000],
            ]
            for event in events
        ]

        def operation() -> bool:
            worksheet.append_rows(rows, value_input_option="USER_ENTERED")
            return True

        return bool(self._retry(operation, "append Log"))


def _column_letter(number: int) -> str:
    """1 -> A, 26 -> Z, 27 -> AA."""
    if number < 1:
        return "A"
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _number(value: Any, digits: int = 4) -> Any:
    if value is None or value == "":
        return ""
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return value


def _summary_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "YES" if value else "NO"
    return _number(value, 4) if isinstance(value, (int, float)) else ("" if value is None else value)


def _trade_row(trade: PaperTrade) -> list[Any]:
    return [
        trade.id,
        trade.symbol,
        trade.signal_date,
        trade.entry_time,
        _number(trade.entry_price, 2),
        _number(trade.initial_sl, 2),
        _number(trade.target, 2),
        _number(trade.risk_points, 2),
        _number(trade.trail_distance, 2),
        int(trade.qty),
        _number(trade.equity_before, 2),
        _number(trade.risk_amount, 2),
        trade.status,
        "YES" if trade.target_hit else "NO",
        trade.target_hit_time or "",
        _number(trade.current_sl, 2),
        trade.signal_status,
        trade.exit_time or "",
        _number(trade.exit_price, 2),
        trade.exit_reason or "",
        _number(trade.pnl_points, 2),
        _number(trade.pnl_r, 2),
        _number(trade.pnl_amount, 2),
        _number(trade.equity_after, 2),
    ]


def _signal_row(signal: dict[str, Any]) -> list[Any]:
    return [
        signal.get("date", ""),
        signal.get("symbol", ""),
        _number(signal.get("scan_price"), 2),
        _number(signal.get("ema20"), 2),
        _number(signal.get("ema50"), 2),
        _number(signal.get("ema100"), 2),
        _number(signal.get("atr"), 2),
        signal.get("decision", ""),
        signal.get("reason", "") or "",
        _number(signal.get("quote_staleness_seconds"), 1),
        signal.get("final_status", "") or "",
    ]
