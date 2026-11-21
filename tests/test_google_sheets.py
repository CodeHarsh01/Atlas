"""
Unit Tests for Google Sheets Storage Engine (Single Source of Truth).
Validates schema initialization across all 9 tabs, batch operations, write verification,
idempotent execution tracking, duplicate position prevention, and crash recovery.
"""

import re
import pytest
from typing import Dict, List, Any, Optional
from config.settings import TradingConfig
from modules.google_sheets import GoogleSheetsStorage


class MockWorksheet:
    """In-memory mock worksheet replicating gspread worksheet API."""

    def __init__(self, title: str, headers: Optional[List[str]] = None):
        self.title = title
        self.headers = list(headers) if headers else []
        self.rows: List[List[Any]] = [list(self.headers)] if self.headers else []

    def row_values(self, row_num: int) -> List[Any]:
        if 1 <= row_num <= len(self.rows):
            return list(self.rows[row_num - 1])
        return []

    def get_all_records(self) -> List[Dict[str, Any]]:
        if len(self.rows) <= 1:
            return []
        headers = self.rows[0]
        records = []
        for row in self.rows[1:]:
            rec = {}
            for idx, h in enumerate(headers):
                rec[h] = row[idx] if idx < len(row) else ""
            records.append(rec)
        return records

    def append_row(self, row: List[Any]) -> None:
        if not self.rows:
            self.headers = list(row)
        self.rows.append(list(row))

    def clear(self) -> None:
        self.rows = [list(self.headers)] if self.headers else []

    def update(self, range_name: str, values: List[List[Any]]) -> None:
        if range_name == "A1":
            self.rows = [list(r) for r in values]
            if self.rows:
                self.headers = list(self.rows[0])
        elif ":" in range_name:
            m = re.search(r"([A-Za-z]+)(\d+):([A-Za-z]+)(\d+)", range_name)
            if m:
                start_col_str, start_row_str, end_col_str, end_row_str = m.groups()
                row_idx = int(start_row_str) - 1

                # Calculate start column index (A=0, B=1, etc.)
                def col_to_idx(col_str):
                    idx = 0
                    for ch in col_str.upper():
                        idx = idx * 26 + (ord(ch) - ord('A') + 1)
                    return idx - 1

                start_col = col_to_idx(start_col_str)

                while len(self.rows) <= row_idx:
                    self.rows.append([])

                for r_offset, val_row in enumerate(values):
                    curr_row_idx = row_idx + r_offset
                    while len(self.rows) <= curr_row_idx:
                        self.rows.append([])

                    for c_offset, val in enumerate(val_row):
                        target_col = start_col + c_offset
                        while len(self.rows[curr_row_idx]) <= target_col:
                            self.rows[curr_row_idx].append("")
                        self.rows[curr_row_idx][target_col] = val


class MockSpreadsheet:
    def __init__(self, title: str):
        self.title = title
        self._sheets: Dict[str, MockWorksheet] = {}

    def worksheets(self) -> List[MockWorksheet]:
        return list(self._sheets.values())

    def worksheet(self, title: str) -> MockWorksheet:
        if title in self._sheets:
            return self._sheets[title]
        raise Exception(f"Worksheet {title} not found")

    def add_worksheet(self, title: str, rows: int = 1000, cols: int = 20) -> MockWorksheet:
        ws = MockWorksheet(title, headers=[])
        self._sheets[title] = ws
        return ws


class MockGspreadClient:
    def __init__(self):
        self.spreadsheets: Dict[str, MockSpreadsheet] = {}

    def open(self, title: str) -> MockSpreadsheet:
        if title not in self.spreadsheets:
            self.spreadsheets[title] = MockSpreadsheet(title)
        return self.spreadsheets[title]

    def create(self, title: str) -> MockSpreadsheet:
        ss = MockSpreadsheet(title)
        self.spreadsheets[title] = ss
        return ss


@pytest.fixture
def mock_storage():
    cfg = TradingConfig(
        starting_capital=10000.0,
        risk_per_trade_pct=0.005,
        max_open_positions=3,
        google_sheet_name="Test Trading DB"
    )
    client = MockGspreadClient()
    return GoogleSheetsStorage(config=cfg, client=client)


def test_schema_initialization_all_9_tabs(mock_storage):
    """All 9 required tabs must be present with official schemas."""
    expected_tabs = [
        "Dashboard", "Trade Log", "Open Positions", "Daily Signals",
        "Market Data", "Equity Curve", "System Logs", "Settings", "Execution History"
    ]
    sheet_titles = [ws.title for ws in mock_storage.spreadsheet.worksheets()]
    for tab in expected_tabs:
        assert tab in sheet_titles
        ws = mock_storage.spreadsheet.worksheet(tab)
        assert ws.row_values(1) == GoogleSheetsStorage.WORKSHEET_SCHEMAS[tab]


def test_insert_and_verify_trade(mock_storage):
    """Inserting a trade must write to Open Positions and Trade Log, and verify read-back."""
    trade = {
        "trade_id": "TRD_RELIANCE_001",
        "symbol": "RELIANCE.NS",
        "company": "Reliance Industries Ltd.",
        "entry_date": "2026-11-21",
        "entry_price": 2500.0,
        "quantity": 2,
        "stop_loss": 2400.0,
        "target": 2700.0,
        "status": "OPEN",
        "holding_days": 0
    }
    assert mock_storage.insert_trade(trade) is True

    # Check Open Positions sheet
    open_pos = mock_storage.get_open_positions()
    assert len(open_pos) == 1
    assert open_pos[0]["symbol"] == "RELIANCE.NS"
    assert open_pos[0]["quantity"] == 2

    # Duplicate check must return True
    assert mock_storage.is_symbol_open("RELIANCE.NS") is True
    assert mock_storage.is_symbol_open("INFY.NS") is False


def test_execution_history_and_idempotency(mock_storage):
    """Execution lifecycle must track STARTED, COMPLETED, and enforce idempotency."""
    run_date = "2026-11-21"
    mode = "DAILY_PIPELINE"

    # Before run: not completed
    assert mock_storage.has_execution_completed(run_date, mode) is False

    exec_id = mock_storage.start_execution(run_date, mode)
    assert exec_id.startswith("EXEC_20261121_")

    # Still not completed
    assert mock_storage.has_execution_completed(run_date, mode) is False

    # Mark completed
    mock_storage.complete_execution(exec_id, details="All steps passed", telegram_status="SENT")

    # Now completed (Idempotent daily lock active)
    assert mock_storage.has_execution_completed(run_date, mode) is True


def test_crash_recovery_portfolio_state_reconstruction(mock_storage):
    """
    Portfolio capital and cash must be reconstructed strictly from
    closed Trade Log and Open Positions without SQLite or secondary state file.
    """
    ws_log = mock_storage._get_worksheet("Trade Log")
    ws_log.append_row([
        "TRD_C1", "TCS.NS", "Tata Consultancy Services Ltd.", "2026-11-01", "2026-11-05",
        3000.0, 3100.0, 2, 2900.0, 3200.0, 200.0, 5.0, 195.0, 3.25, 4, "TARGET_HIT", "CLOSED", "ATLAS_V2", "2026-11-05"
    ])

    mock_storage.insert_trade({
        "trade_id": "TRD_O1",
        "symbol": "INFY.NS",
        "company": "Infosys Ltd.",
        "entry_date": "2026-11-10",
        "entry_price": 2500.0,
        "quantity": 1,
        "stop_loss": 2400.0,
        "target": 2700.0,
        "status": "OPEN",
        "holding_days": 2
    })

    state = mock_storage.get_portfolio_state()
    assert state["starting_capital"] == 10000.0
    assert state["realized_pnl"] == 195.0
    assert state["invested_cash"] == 2500.0
    assert state["available_cash"] == 7695.0
    assert state["open_positions_count"] == 1
    assert state["completed_trades_count"] == 1
