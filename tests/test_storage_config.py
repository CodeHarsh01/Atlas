"""Configuration validation and SQLite/cache persistence tests."""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pandas as pd
import pytest

from bot.config import (
    ConfigError,
    load_config,
)
from bot.paper_engine import create_paper_trade
from bot.storage import HistoryCache, Storage


def _write_minimal_config(tmp_path, strategy: str = "") -> None:
    (tmp_path / "symbols.txt").write_text("AAA.NS\n", encoding="utf-8")
    text = "symbols_file: symbols.txt\n"
    if strategy:
        text += "strategy:\n" + strategy
    (tmp_path / "config.yaml").write_text(text, encoding="utf-8")


def test_config_defaults_match_specification(real_config):
    assert real_config.timezone == "Asia/Kolkata"
    assert real_config.market_close == "15:30"
    assert real_config.pre_close_minutes == 10
    assert real_config.cache_time == "15:00"
    assert real_config.finalize_delay_minutes == 25
    assert real_config.job_a_timeout_seconds == 90
    assert real_config.strategy.fast_ema == 20
    assert real_config.strategy.slow_ema == 50
    assert real_config.strategy.trend_ema == 50
    assert real_config.strategy.support_lookback == 5
    assert real_config.strategy.min_pct_above_fast_ema == 60
    assert real_config.strategy.sl_buffer_atr_mult == 1.2
    assert real_config.strategy.target_rr == 1.25
    assert real_config.strategy.trail_distance_mult == 0.75
    assert real_config.strategy.require_50_above_100 is False
    assert real_config.strategy.require_100_rising is False
    assert real_config.strategy.use_adx is False
    assert real_config.paper.slippage_pct == 0.05


@pytest.mark.parametrize(
    "flag",
    [
        "require_50_above_100: true",
        "require_100_rising: true",
        "use_adx: true",
        "support_candle_can_trigger: true",
    ],
)
def test_unsupported_filters_raise(tmp_path, flag):
    _write_minimal_config(tmp_path, f"  {flag}\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path / "config.yaml")


def test_missing_symbols_file_raises(tmp_path):
    (tmp_path / "config.yaml").write_text(
        "symbols_file: nope.txt\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_config(tmp_path / "config.yaml")


def test_invalid_time_raises(tmp_path):
    _write_minimal_config(tmp_path)
    (tmp_path / "config.yaml").write_text(
        "symbols_file: symbols.txt\nmarket_close: not-a-time\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_config(tmp_path / "config.yaml")


def test_invalid_stale_percentage_raises(tmp_path):
    _write_minimal_config(tmp_path)
    (tmp_path / "config.yaml").write_text(
        "symbols_file: symbols.txt\nmax_stale_symbols_pct: 150\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_config(tmp_path / "config.yaml")


def test_trend_ema_is_read_from_config(tmp_path):
    _write_minimal_config(tmp_path, "  trend_ema: 50\n")
    cfg = load_config(tmp_path / "config.yaml")
    assert cfg.strategy.trend_ema == 50


def _new_trade(real_config, symbol: str = "AAA.NS"):
    trade, reason = create_paper_trade(
        symbol=symbol,
        signal_date="2026-12-09",
        entry_time="2026-12-09T15:20:00+05:30",
        entry_price=100.0,
        stop_loss=95.0,
        equity=100_000.0,
        open_trades=[],
        cfg=real_config.paper,
    )
    assert reason is None and trade is not None
    return trade


def test_storage_insert_is_idempotent(storage, real_config):
    trade = _new_trade(real_config)
    assert storage.insert_trade(trade) is True
    assert storage.insert_trade(trade) is False
    assert len(storage.get_trades()) == 1
    assert storage.has_entry_on("AAA.NS", "2026-12-09")
    assert storage.has_open_symbol("AAA.NS")
    assert storage.get_trade_for("AAA.NS", "2026-12-09").id == trade.id


def test_legacy_database_is_backed_up_and_recreated(tmp_path, real_config):
    db_path = tmp_path / "bot.db"
    legacy = sqlite3.connect(db_path)
    try:
        legacy.execute(
            "CREATE TABLE trades ("
            "id TEXT PRIMARY KEY, symbol TEXT, timeframe TEXT, status TEXT, "
            "entry_time TEXT)"
        )
        legacy.execute(
            "INSERT INTO trades (id, symbol, timeframe, status, entry_time) "
            "VALUES ('old-1', 'AAA.NS', '1d', 'OPEN', '2026-01-01')"
        )
        legacy.commit()
    finally:
        legacy.close()

    store = Storage(db_path)
    try:
        assert store.legacy_backup_path is not None
        assert store.legacy_backup_path.exists()
        backup = sqlite3.connect(store.legacy_backup_path)
        try:
            assert backup.execute("SELECT id FROM trades").fetchone()[0] == "old-1"
        finally:
            backup.close()

        trade = _new_trade(real_config)
        assert store.insert_trade(trade) is True
        assert len(store.get_trades()) == 1
    finally:
        store.close()

    # Reopening the new database must not create another backup.
    reopened = Storage(db_path)
    try:
        assert reopened.legacy_backup_path is None
        assert len(reopened.get_trades()) == 1
    finally:
        reopened.close()


def test_storage_signal_upsert_and_final_status(storage):
    storage.upsert_signal(
        {
            "date": "2026-12-09",
            "symbol": "AAA.NS",
            "decision": "SKIPPED",
            "reason": "first",
            "final_status": None,
        }
    )
    storage.upsert_signal(
        {
            "date": "2026-12-09",
            "symbol": "AAA.NS",
            "decision": "ENTERED",
            "reason": "second",
            "final_status": None,
        }
    )
    row = storage.get_signal("2026-12-09", "AAA.NS")
    assert row["decision"] == "ENTERED"
    assert row["final_status"] is None
    assert storage.count_skipped() == 0

    storage.update_signal_final("2026-12-09", "AAA.NS", "CONFIRMED")
    row = storage.get_signal("2026-12-09", "AAA.NS")
    assert row["final_status"] == "CONFIRMED"
    assert len(storage.get_signals("2026-12-09")) == 1


def test_storage_runs_and_realized_equity(storage, real_config):
    storage.upsert_run(
        {
            "date": "2026-12-09",
            "job": "SCAN",
            "start_time": "2026-12-09T15:20:00",
            "duration_seconds": 1.5,
            "status": "OK",
            "symbols_scanned": 10,
            "stale_count": 0,
            "signals_found": 2,
            "trades_entered": 1,
            "errors": "",
        }
    )
    run = storage.get_run("2026-12-09", "SCAN")
    assert run["status"] == "OK"
    assert run["trades_entered"] == 1

    trade = replace(
        _new_trade(real_config),
        status="CLOSED",
        exit_time="2026-12-10",
        exit_price=106.0,
        exit_reason="TARGET",
        pnl_points=6.0,
        pnl_r=1.2,
        pnl_amount=60.0,
        equity_after=100_060.0,
    )
    storage.insert_trade(trade)
    assert storage.realized_equity(100_000.0) == pytest.approx(100_060.0)


def test_history_cache_roundtrip(tmp_path, signal_frame):
    cache = HistoryCache(tmp_path / "history")
    frame = signal_frame.iloc[:-1]
    cache.save("AAA.NS", frame)
    loaded = cache.load("AAA.NS")
    assert loaded is not None
    assert list(loaded.columns) == ["open", "high", "low", "close", "volume"]
    assert len(loaded) == len(frame)
    assert loaded["close"].iloc[-1] == pytest.approx(frame["close"].iloc[-1])
    assert cache.missing(["AAA.NS", "BBB.NS"]) == ["BBB.NS"]


def test_history_cache_corrupt_file_returns_none(tmp_path):
    cache = HistoryCache(tmp_path / "history")
    path = cache.path("AAA.NS")
    path.write_text("not,a,valid\ncsv\n", encoding="utf-8")
    assert cache.load("AAA.NS") is None
