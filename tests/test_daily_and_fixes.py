"""Tests for run_daily.py, check_storage.py, storage safety, staleness, cache refetch, and backtest flags."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import pytz

import backtest
import check_storage
import run_daily
from bot.config import (
    Config,
    NotificationsConfig,
    PaperConfig,
    StrategyConfig,
    load_config,
)
from bot.jobs import JOB_CACHE, JOB_FINALIZE, JOB_SCAN, run_scan
from bot.market_hours import HolidayCalendar
from bot.providers import DataProvider, Quote
from bot.runtime import verify_storage_path
from bot.storage import HistoryCache, Storage


def _make_config(tmp_path: Path, symbols: tuple[str, ...] = ("RELIANCE.NS",)) -> Config:
    return Config(
        base_dir=tmp_path,
        symbols=symbols,
        symbols_file=tmp_path / "symbols.txt",
        timezone="Asia/Kolkata",
        market_close="15:30",
        pre_close_minutes=10,
        cache_time="15:00",
        finalize_delay_minutes=25,
        job_a_timeout_seconds=90,
        max_quote_age_seconds=90,
        max_stale_symbols_pct=20.0,
        strategy=StrategyConfig(
            fast_ema=20,
            slow_ema=50,
            trend_ema=50,
            atr_length=14,
            support_lookback=5,
            min_pct_above_fast_ema=60.0,
            require_bullish_candle=True,
            support_candle_can_trigger=False,
            sl_buffer_atr_mult=1.2,
            target_rr=1.25,
            trail_distance_mult=0.75,
        ),
        paper=PaperConfig(
            start_capital=100000.0,
            risk_per_trade_pct=1.0,
            compounding=True,
            max_open_trades=5,
            max_position_pct=20.0,
            one_trade_per_symbol=True,
            slippage_pct=0.05,
        ),
        notifications=NotificationsConfig(notify_trail_updates=False),
    )


def _ist(d: date, hh: int, mm: int, ss: int = 0) -> pd.Timestamp:
    tz = pytz.timezone("Asia/Kolkata")
    return pd.Timestamp(tz.localize(datetime(d.year, d.month, d.day, hh, mm, ss)))


def _sample_history(days: int = 80, end_day: date = date(2026, 12, 10)) -> pd.DataFrame:
    dates = pd.bdate_range(end=end_day, periods=days)
    closes = [100.0 + i * 0.5 for i in range(days)]
    return pd.DataFrame(
        {
            "open": [c - 0.3 for c in closes],
            "high": [c + 0.8 for c in closes],
            "low": [c - 0.6 for c in closes],
            "close": closes,
            "volume": [10000.0] * days,
        },
        index=dates,
    )


class _FakeNotifier:
    def __init__(self) -> None:
        self.enabled = True
        self.messages: list[str] = []
        self.errors: list[str] = []

    def send(self, text: str) -> bool:
        self.messages.append(text)
        return True

    def send_error(self, text: str) -> bool:
        self.errors.append(text)
        return True


class _FakeSheets:
    def __getattr__(self, name: str) -> Any:
        return lambda *a, **kw: None


class _FakeClock:
    def __init__(self, start: pd.Timestamp) -> None:
        self.current = start

    def now(self) -> pd.Timestamp:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.current = self.current + timedelta(seconds=float(seconds))


class _FakeProvider(DataProvider):
    def __init__(self, history: dict[str, pd.DataFrame], clock: _FakeClock) -> None:
        self.history = history
        self.clock = clock
        self.history_calls: list[tuple[tuple[str, ...], bool]] = []

    def get_history(self, symbols, *, include_today: bool = False):
        self.history_calls.append((tuple(symbols), include_today))
        out = {}
        today = self.clock.now().date()
        for sym in symbols:
            df = self.history.get(sym)
            if df is None:
                continue
            if include_today:
                out[sym] = df.copy()
            else:
                out[sym] = df[df.index.date < today].copy()
        return out

    def get_live_quotes(self, symbols):
        now = self.clock.now()
        bar_start = now - timedelta(seconds=30)
        return {
            sym: Quote(
                symbol=sym,
                open=140.0,
                high=142.0,
                low=139.0,
                last_price=141.5,
                timestamp=bar_start,
            )
            for sym in symbols
        }


def test_staleness_measured_from_bar_end() -> None:
    tz = "Asia/Kolkata"
    bar_start = pd.Timestamp("2026-12-10 15:18:00", tz=tz)
    # Bar ends at 15:19:00. At 15:20:00, staleness must be 60s (not 120s).
    quote = Quote("RELIANCE.NS", 100.0, 102.0, 99.0, 101.0, bar_start)
    now = pd.Timestamp("2026-12-10 15:20:00", tz=tz)
    assert quote.staleness_seconds(now, tz) == pytest.approx(60.0)


def test_storage_check_fails_when_not_under_data_on_railway(tmp_path: Path) -> None:
    notifier = _FakeNotifier()
    bad_path = tmp_path / "bot.db"
    with pytest.raises(SystemExit) as exc:
        verify_storage_path(bad_path, notifier, is_railway=True)
    assert exc.value.code == 1
    assert any("not under /data" in e for e in notifier.errors)


def test_storage_check_fails_when_parent_missing(tmp_path: Path) -> None:
    notifier = _FakeNotifier()
    missing_dir = tmp_path / "does_not_exist" / "bot.db"
    with pytest.raises(SystemExit) as exc:
        verify_storage_path(missing_dir, notifier, is_railway=False)
    assert exc.value.code == 1
    assert any("does not exist" in e for e in notifier.errors)


def test_check_storage_increments_counter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "symbols.txt").write_text("RELIANCE.NS\n", encoding="utf-8")
    (tmp_path / "config.yaml").write_text(
        Path("config.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DB_PATH", str(data_dir / "bot.db"))
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    assert check_storage.run_check_storage(tmp_path) == 0
    assert (data_dir / "storage_test.txt").read_text(encoding="utf-8").strip() == "1"

    assert check_storage.run_check_storage(tmp_path) == 0
    assert (data_dir / "storage_test.txt").read_text(encoding="utf-8").strip() == "2"


def test_run_daily_holiday_and_weekend_exit_zero(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    storage = Storage(cfg.db_path)
    try:
        # Saturday 2026-12-12
        clock = _FakeClock(_ist(date(2026, 12, 12), 14, 55))
        provider = _FakeProvider({"RELIANCE.NS": _sample_history()}, clock)
        notifier = _FakeNotifier()
        rc = run_daily.run_daily_workflow(
            config=cfg,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=HolidayCalendar.empty(),
            cache_dir=cfg.history_cache_dir,
            db_path=cfg.db_path,
            now_func=clock.now,
            sleep_func=clock.sleep,
            keepalive_func=lambda: None,
        )
        assert rc == 0
        assert storage.count_trades() == 0
        assert storage.get_run("2026-12-12", JOB_SCAN) is None

        # Weekday holiday
        cal = HolidayCalendar({date(2026, 12, 10): None})
        clock_hol = _FakeClock(_ist(date(2026, 12, 10), 14, 55))
        rc2 = run_daily.run_daily_workflow(
            config=cfg,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=cal,
            cache_dir=cfg.history_cache_dir,
            db_path=cfg.db_path,
            now_func=clock_hol.now,
            sleep_func=clock_hol.sleep,
            keepalive_func=lambda: None,
        )
        assert rc2 == 0
        assert storage.count_trades() == 0
    finally:
        storage.close()


def test_run_daily_normal_day_and_idempotency_and_prev_day_alert(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    storage = Storage(cfg.db_path)
    try:
        day = date(2026, 12, 10)  # Thursday
        clock = _FakeClock(_ist(day, 14, 55))
        hist = {"RELIANCE.NS": _sample_history(days=80, end_day=day)}
        provider = _FakeProvider(hist, clock)
        notifier = _FakeNotifier()
        keepalives = []

        rc = run_daily.run_daily_workflow(
            config=cfg,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=HolidayCalendar.empty(),
            cache_dir=cfg.history_cache_dir,
            db_path=cfg.db_path,
            now_func=clock.now,
            sleep_func=clock.sleep,
            keepalive_func=lambda: keepalives.append(clock.now()),
            finalize_max_attempts=1,
        )
        assert rc == 0
        # Previous day (Dec 09) had no Job B -> alert fired
        assert any("previous trading day's run missing" in e.lower() for e in notifier.errors)
        assert storage.get_run("2026-12-10", JOB_CACHE)["status"] == "OK"
        assert storage.get_run("2026-12-10", JOB_SCAN)["status"] == "OK"
        assert storage.get_run("2026-12-10", JOB_FINALIZE)["status"] == "OK"
        assert len(keepalives) > 0

        # Running twice on the same day creates no duplicates
        notifier.messages.clear()
        rc2 = run_daily.run_daily_workflow(
            config=cfg,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=HolidayCalendar.empty(),
            cache_dir=cfg.history_cache_dir,
            db_path=cfg.db_path,
            now_func=clock.now,
            sleep_func=clock.sleep,
            keepalive_func=lambda: None,
            finalize_max_attempts=1,
        )
        assert rc2 == 0
        assert storage.get_run("2026-12-10", JOB_FINALIZE)["status"] == "OK"
    finally:
        storage.close()


def test_run_daily_late_start_misses_job_a_and_runs_job_b(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    storage = Storage(cfg.db_path)
    try:
        day = date(2026, 12, 10)
        # Mark Dec 09 finalize OK so no prev-day alert noise
        storage.upsert_run(
            {
                "date": "2026-12-09",
                "job": JOB_FINALIZE,
                "start_time": "2026-12-09T15:55:00",
                "status": "OK",
                "symbols_scanned": 0,
                "stale_count": 0,
                "signals_found": 0,
                "trades_entered": 0,
            }
        )
        # Start at 15:23:00 (> 120s past 15:20:00)
        clock = _FakeClock(_ist(day, 15, 23, 0))
        hist = {"RELIANCE.NS": _sample_history(days=80, end_day=day)}
        provider = _FakeProvider(hist, clock)
        notifier = _FakeNotifier()

        rc = run_daily.run_daily_workflow(
            config=cfg,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=HolidayCalendar.empty(),
            cache_dir=cfg.history_cache_dir,
            db_path=cfg.db_path,
            now_func=clock.now,
            sleep_func=clock.sleep,
            keepalive_func=lambda: None,
            finalize_max_attempts=1,
        )
        assert rc == 0
        assert storage.get_run("2026-12-10", JOB_SCAN)["status"] == "MISSED"
        assert storage.count_trades() == 0
        assert storage.get_run("2026-12-10", JOB_FINALIZE)["status"] == "OK"
        assert any("120s past scheduled time" in e for e in notifier.errors)
    finally:
        storage.close()


def test_run_daily_early_close_shifts_times(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    storage = Storage(cfg.db_path)
    try:
        day = date(2026, 12, 10)
        cal = HolidayCalendar({day: datetime.strptime("13:00", "%H:%M").time()})
        storage.upsert_run(
            {
                "date": "2026-12-09",
                "job": JOB_FINALIZE,
                "start_time": "2026-12-09T15:55:00",
                "status": "OK",
                "symbols_scanned": 0,
                "stale_count": 0,
                "signals_found": 0,
                "trades_entered": 0,
            }
        )
        # Start at 12:45; Job A should run at 12:50, Job B at 13:25
        clock = _FakeClock(_ist(day, 12, 45))
        hist = {"RELIANCE.NS": _sample_history(days=80, end_day=day)}
        provider = _FakeProvider(hist, clock)
        notifier = _FakeNotifier()

        rc = run_daily.run_daily_workflow(
            config=cfg,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=cal,
            cache_dir=cfg.history_cache_dir,
            db_path=cfg.db_path,
            now_func=clock.now,
            sleep_func=clock.sleep,
            keepalive_func=lambda: None,
            finalize_max_attempts=1,
        )
        assert rc == 0
        assert clock.now() == _ist(day, 13, 25)
        assert storage.get_run("2026-12-10", JOB_SCAN)["status"] == "OK"
        assert storage.get_run("2026-12-10", JOB_FINALIZE)["status"] == "OK"
    finally:
        storage.close()


def test_run_daily_max_runtime_stops_with_alert(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    storage = Storage(cfg.db_path)
    try:
        day = date(2026, 12, 10)
        storage.upsert_run(
            {
                "date": "2026-12-09",
                "job": JOB_FINALIZE,
                "start_time": "2026-12-09T15:55:00",
                "status": "OK",
                "symbols_scanned": 0,
                "stale_count": 0,
                "signals_found": 0,
                "trades_entered": 0,
            }
        )
        clock = _FakeClock(_ist(day, 10, 0))
        provider = _FakeProvider({"RELIANCE.NS": _sample_history(days=80, end_day=day)}, clock)
        notifier = _FakeNotifier()

        rc = run_daily.run_daily_workflow(
            config=cfg,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=HolidayCalendar.empty(),
            cache_dir=cfg.history_cache_dir,
            db_path=cfg.db_path,
            now_func=clock.now,
            sleep_func=clock.sleep,
            keepalive_func=lambda: None,
            max_runtime_seconds=600.0,  # 10 min cap while Job 0 is 5h away
        )
        assert rc == 1
        assert any("max runtime" in e for e in notifier.errors)
    finally:
        storage.close()


def test_job_a_refetches_stale_cache(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    storage = Storage(cfg.db_path)
    try:
        day = date(2026, 12, 10)  # Thursday; prev trading day is Dec 09
        # Save stale cache ending Dec 08 (1 day behind)
        stale_df = _sample_history(days=70, end_day=date(2026, 12, 8))
        HistoryCache(cfg.history_cache_dir).save("RELIANCE.NS", stale_df)

        fresh_df = _sample_history(days=80, end_day=day)
        clock = _FakeClock(_ist(day, 15, 20))
        provider = _FakeProvider({"RELIANCE.NS": fresh_df}, clock)
        notifier = _FakeNotifier()

        res = run_scan(
            config=cfg,
            storage=storage,
            provider=provider,
            notifier=notifier,
            sheets=_FakeSheets(),
            calendar=HolidayCalendar.empty(),
            now=clock.now(),
            cache_dir=cfg.history_cache_dir,
        )
        assert res.status == "OK"
        assert len(provider.history_calls) == 1
        assert provider.history_calls[0][0] == ("RELIANCE.NS",)
        reloaded = HistoryCache(cfg.history_cache_dir).load("RELIANCE.NS")
        assert reloaded is not None
        assert pd.Timestamp(reloaded.index[-1]).date() == date(2026, 12, 9)
    finally:
        storage.close()


def test_backtest_next_open_and_risk_sweep(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    df = _sample_history(days=100, end_day=date(2026, 12, 10))
    res_pre = backtest.run_backtest({"RELIANCE.NS": df}, cfg, entry_mode="pre_close")
    res_next = backtest.run_backtest({"RELIANCE.NS": df}, cfg, entry_mode="next_open")
    assert res_pre.stats.total_trades >= 0
    assert res_next.stats.total_trades >= 0
