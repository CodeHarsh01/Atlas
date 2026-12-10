"""Google Sheets and Telegram tests (no network access)."""

from __future__ import annotations

import json
from pathlib import Path

from reversal_swing_bot.bot.paper_engine import create_paper_trade
from reversal_swing_bot.bot.sheets import (
    SIGNAL_HEADERS,
    TRADE_HEADERS,
    SheetsClient,
    _column_letter,
    _signal_row,
    _trade_row,
)
from reversal_swing_bot.bot.telegram_notifier import TelegramNotifier


# -------------------------------------------------------------------- Sheets
def test_disabled_sheets_is_a_silent_noop():
    client = SheetsClient(None, None)
    assert client.enabled is False
    assert client.sync_trades([]) is False
    assert client.sync_signals([]) is False
    assert client.upsert_scan({}) is False
    assert client.write_summary({}) is False
    assert client.append_logs([]) is False


def test_sheets_from_env_accepts_json(monkeypatch, tmp_path):
    payload = {"type": "service_account", "client_email": "bot@example.com"}
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", json.dumps(payload))
    monkeypatch.setenv("GOOGLE_SHEET_NAME", "Reversal Swing Paper")
    client = SheetsClient.from_env(tmp_path)
    assert client.enabled is True
    assert client.sheet_name == "Reversal Swing Paper"
    assert client._service_account_info == payload


def test_sheets_from_env_accepts_a_path(monkeypatch, tmp_path):
    key_file = tmp_path / "key.json"
    key_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", str(key_file))
    monkeypatch.setenv("GOOGLE_SHEET_NAME", "Sheet")
    client = SheetsClient.from_env(tmp_path)
    assert client.enabled is True
    assert client.service_account_file == key_file


def test_sheets_row_widths_match_headers(real_config):
    trade, reason = create_paper_trade(
        symbol="AAA.NS",
        signal_date="2026-12-09",
        entry_time="2026-12-09T15:20:00+05:30",
        entry_price=100.0,
        stop_loss=95.0,
        equity=100_000.0,
        open_trades=[],
        cfg=real_config.paper,
    )
    assert reason is None and trade is not None
    assert len(_trade_row(trade)) == len(TRADE_HEADERS)
    signal = {
        "date": "2026-12-09",
        "symbol": "AAA.NS",
        "scan_price": 100.0,
        "ema20": 99.0,
        "ema50": 95.0,
        "ema100": 90.0,
        "atr": 2.0,
        "decision": "ENTERED",
        "reason": "entered",
        "quote_staleness_seconds": 5.0,
        "final_status": "PROVISIONAL",
    }
    assert len(_signal_row(signal)) == len(SIGNAL_HEADERS)


def test_column_letter():
    assert _column_letter(1) == "A"
    assert _column_letter(26) == "Z"
    assert _column_letter(27) == "AA"
    assert _column_letter(52) == "AZ"
    assert _column_letter(53) == "BA"


class _FakeWorksheet:
    def __init__(self, rows):
        self.title = "Trades"
        self._rows = rows
        self.added = 0

    def get_all_values(self):
        return [list(row) for row in self._rows]

    def add_rows(self, count):
        self.added += count


class _FakeSpreadsheet:
    def __init__(self):
        self.updates = []

    def batch_update(self, updates, value_input_option=None):
        self.updates.extend(updates)


def test_sheets_batch_upsert_updates_and_appends_rows(tmp_path):
    client = SheetsClient(None, "Sheet", enabled=True, sleep_func=lambda _: None)
    spreadsheet = _FakeSpreadsheet()
    client._spreadsheet = spreadsheet
    worksheet = _FakeWorksheet([["id", "value"], ["1", "old"]])

    ok = client._batch_write(
        worksheet,
        headers=["id", "value"],
        key_columns=[0],
        rows=[["1", "new"], ["2", "second"]],
    )
    assert ok is True
    assert worksheet.added == 1
    assert [update["range"] for update in spreadsheet.updates] == [
        "'Trades'!A2:B2",
        "'Trades'!A3:B3",
    ]
    assert spreadsheet.updates[0]["values"] == [["1", "new"]]
    assert spreadsheet.updates[1]["values"] == [["2", "second"]]


# ------------------------------------------------------------------ Telegram
class _FakeResponse:
    def raise_for_status(self):
        return None


class _FakeSession:
    def __init__(self, failures_before_success=0):
        self.failures = failures_before_success
        self.posts = 0

    def post(self, url, json=None, timeout=None):
        self.posts += 1
        if self.posts <= self.failures:
            raise RuntimeError("network down")
        return _FakeResponse()


def test_telegram_disabled_returns_false():
    notifier = TelegramNotifier(None, None)
    assert notifier.enabled is False
    assert notifier.send("hello") is False


def test_telegram_retries_and_succeeds():
    session = _FakeSession(failures_before_success=2)
    sleeps: list[float] = []
    notifier = TelegramNotifier(
        "token",
        "chat",
        session=session,
        max_retries=3,
        sleep_func=sleeps.append,
    )
    assert notifier.send("hello") is True
    assert session.posts == 3
    assert sleeps == [1.0, 2.0]


def test_telegram_gives_up_after_retries():
    session = _FakeSession(failures_before_success=10)
    notifier = TelegramNotifier(
        "token",
        "chat",
        session=session,
        max_retries=3,
        sleep_func=lambda _: None,
    )
    assert notifier.send("hello") is False
    assert session.posts == 3


def test_telegram_suppresses_duplicate_error_alerts():
    session = _FakeSession()
    clock = [100.0]
    notifier = TelegramNotifier(
        "token", "chat", session=session, sleep_func=lambda _: None
    )
    notifier._clock = lambda: clock[0]
    assert notifier.send_error("boom") is True
    assert notifier.send_error("boom") is False
    clock[0] += notifier.error_rate_limit_seconds + 1
    assert notifier.send_error("boom") is True
    assert session.posts == 2
