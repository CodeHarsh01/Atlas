"""Scheduled-job tests: cache, scan, finalize and startup repair."""

from __future__ import annotations

from datetime import date, time as dt_time
from pathlib import Path

import pandas as pd
import pytest

from reversal_swing_bot.bot.jobs import (
    JOB_FINALIZE,
    JOB_SCAN,
    run_cache,
    run_finalize,
    run_repair,
    run_scan,
)
from reversal_swing_bot.bot.market_hours import HolidayCalendar, job_a_datetime
from reversal_swing_bot.bot.paper_engine import create_paper_trade, generate_trade_id
from reversal_swing_bot.bot.storage import HistoryCache

from conftest import (
    FakeClock,
    FakeNotifier,
    FakeProvider,
    FakeSheets,
    build_signal_frame,
    india_time,
    make_signal_quote,
    quote_from_row,
    split_last_candle,
)


def _paper_trade(
    real_config,
    *,
    symbol: str = "AAA.NS",
    signal_date: str = "2026-12-07",
    last_managed_date: str | None = None,
    entry_price: float = 100.0,
    stop_loss: float = 95.0,
):
    trade, reason = create_paper_trade(
        symbol=symbol,
        signal_date=signal_date,
        entry_time=f"{signal_date}T15:20:00+05:30",
        entry_price=entry_price,
        stop_loss=stop_loss,
        equity=100_000.0,
        open_trades=[],
        cfg=real_config.paper,
        signal_status="PROVISIONAL",
    )
    assert reason is None and trade is not None
    if last_managed_date is not None:
        from dataclasses import replace

        trade = replace(trade, last_managed_date=last_managed_date)
    return trade


def _frames(
    days: list[str],
    values: list[tuple[float, float, float, float]],
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": [v[0] for v in values],
            "high": [v[1] for v in values],
            "low": [v[2] for v in values],
            "close": [v[3] for v in values],
            "volume": [1_000.0] * len(values),
        },
        index=pd.DatetimeIndex([pd.Timestamp(day) for day in days]),
    )


# --------------------------------------------------------------------- Job 0
def test_cache_job_saves_history_and_is_idempotent(
    tmp_path, make_config, storage, real_config
):
    cfg = make_config(("AAA.NS",))
    today = india_time("2026-12-10", "15:20")
    full = build_signal_frame(end_day="2026-12-10", config=cfg)
    history, today_row = split_last_candle(full)
    quote = quote_from_row(
        "AAA.NS", today_row, timestamp=today - pd.Timedelta(seconds=10)
    )
    provider = FakeProvider(quotes={"AAA.NS": quote}, history={"AAA.NS": history})
    notifier, sheets = FakeNotifier(), FakeSheets()
    cache_dir = tmp_path / "history"

    result = run_cache(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=today,
        cache_dir=cache_dir,
    )
    assert result.status == "OK"
    assert (cache_dir / "AAA.NS.csv").exists()
    assert provider.live_calls == 1

    second = run_cache(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=today,
        cache_dir=cache_dir,
    )
    assert second.skipped is True
    assert provider.live_calls == 1


def test_cache_job_skips_non_trading_day(tmp_path, make_config, storage):
    cfg = make_config(("AAA.NS",))
    day = date(2026, 12, 10)
    calendar = HolidayCalendar({day: None})
    provider = FakeProvider()
    cache_dir = tmp_path / "history"
    result = run_cache(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=FakeNotifier(),
        sheets=FakeSheets(),
        calendar=calendar,
        now=india_time("2026-12-10", "15:00"),
        cache_dir=cache_dir,
    )
    assert result.status == "OK"
    assert provider.live_calls == 0
    assert not (cache_dir / "AAA.NS.csv").exists()


# --------------------------------------------------------------------- Job A
def _scan_setup(tmp_path, cfg, *, age_seconds: float = 10.0, now=None):
    today = now or india_time("2026-12-10", "15:20")
    full = build_signal_frame(end_day="2026-12-10", config=cfg)
    history, today_row = split_last_candle(full)
    quote = quote_from_row(
        "AAA.NS",
        today_row,
        timestamp=today - pd.Timedelta(seconds=age_seconds),
    )
    provider = FakeProvider(quotes={"AAA.NS": quote}, history={"AAA.NS": history})
    cache_dir = tmp_path / "history"
    HistoryCache(cache_dir).save("AAA.NS", history)
    return full, today, provider, cache_dir


def test_scan_enters_trade_from_provisional_candle(
    tmp_path, make_config, storage, real_config
):
    cfg = make_config(("AAA.NS",))
    full, today, provider, cache_dir = _scan_setup(tmp_path, cfg)
    notifier, sheets = FakeNotifier(), FakeSheets()

    result = run_scan(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=today,
        cache_dir=cache_dir,
    )

    assert result.status == "OK"
    assert result.trades_entered == 1
    trades = storage.get_open_trades()
    assert len(trades) == 1
    trade = trades[0]
    today_row = full.iloc[-1]
    assert trade.symbol == "AAA.NS"
    assert trade.signal_status == "PROVISIONAL"
    assert trade.entry_price == pytest.approx(float(today_row["close"]) * 1.0005)
    assert trade.id == generate_trade_id("AAA.NS", "2026-12-10")
    signal = storage.get_signal("2026-12-10", "AAA.NS")
    assert signal["decision"] == "ENTERED"
    assert signal["final_status"] == "PROVISIONAL"
    assert any("NEW PAPER TRADE" in message for message in notifier.messages)
    assert "sync_trades" in sheets.names()
    assert "sync_signals" in sheets.names()


def test_scan_is_idempotent(tmp_path, make_config, storage):
    cfg = make_config(("AAA.NS",))
    _, today, provider, cache_dir = _scan_setup(tmp_path, cfg)
    provider.live_calls = 0
    notifier, sheets = FakeNotifier(), FakeSheets()

    first = run_scan(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=today,
        cache_dir=cache_dir,
    )
    assert first.trades_entered == 1
    assert provider.live_calls == 1

    second = run_scan(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=today,
        cache_dir=cache_dir,
    )
    assert second.skipped is True
    assert provider.live_calls == 1
    assert len(storage.get_open_trades()) == 1


def test_scan_aborts_when_too_many_quotes_are_stale(
    tmp_path, make_config, storage
):
    cfg = make_config(("AAA.NS",))
    _, today, provider, cache_dir = _scan_setup(tmp_path, cfg, age_seconds=300)
    notifier, sheets = FakeNotifier(), FakeSheets()

    result = run_scan(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=today,
        cache_dir=cache_dir,
    )

    assert result.status == "MISSED"
    assert result.stale_count == 1
    assert result.trades_entered == 0
    assert storage.get_open_trades() == []
    assert storage.get_signals() == []
    assert notifier.errors


def test_scan_after_early_close_takes_no_entry(tmp_path, make_config, storage):
    cfg = make_config(("AAA.NS",))
    day = date(2026, 12, 10)
    calendar = HolidayCalendar({day: dt_time(14, 30)})
    now = india_time("2026-12-10", "14:35")
    full = build_signal_frame(end_day="2026-12-10", config=cfg)
    history, today_row = split_last_candle(full)
    quote = quote_from_row(
        "AAA.NS", today_row, timestamp=now - pd.Timedelta(seconds=15)
    )
    provider = FakeProvider(quotes={"AAA.NS": quote}, history={"AAA.NS": history})
    cache_dir = tmp_path / "history"
    HistoryCache(cache_dir).save("AAA.NS", history)

    result = run_scan(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=FakeNotifier(),
        sheets=FakeSheets(),
        calendar=calendar,
        now=now,
        cache_dir=cache_dir,
    )

    assert result.status == "MISSED"
    assert storage.get_open_trades() == []
    assert job_a_datetime(day, cfg, calendar).time() == dt_time(14, 20)


def test_scan_on_holiday_takes_no_entry_and_skips_live_data(
    tmp_path, make_config, storage
):
    cfg = make_config(("AAA.NS",))
    day = date(2026, 12, 10)
    calendar = HolidayCalendar({day: None})
    provider = FakeProvider()
    cache_dir = tmp_path / "history"

    result = run_scan(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=FakeNotifier(),
        sheets=FakeSheets(),
        calendar=calendar,
        now=india_time("2026-12-10", "15:20"),
        cache_dir=cache_dir,
    )

    assert result.status == "OK"
    assert provider.live_calls == 0
    assert storage.get_open_trades() == []


class _StepClock:
    """Returns 0 for the first two calls, then jumps past the 90s timeout."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return 0.0 if self.calls < 3 else 100.0


def test_scan_timeout_before_entries_is_missed(tmp_path, make_config, storage):
    cfg = make_config(("AAA.NS",))
    _, today, provider, cache_dir = _scan_setup(tmp_path, cfg)
    notifier = FakeNotifier()
    result = run_scan(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=FakeSheets(),
        now=today,
        cache_dir=cache_dir,
        clock=_StepClock(),
    )
    assert result.status == "MISSED"
    assert storage.get_open_trades() == []
    assert notifier.errors


# --------------------------------------------------------------------- Job B
def test_finalize_replays_missed_days_and_is_idempotent(
    tmp_path, make_config, storage, real_config
):
    cfg = make_config(("AAA.NS",))
    trade = _paper_trade(
        real_config, signal_date="2026-12-07", last_managed_date="2026-12-07"
    )
    storage.insert_trade(trade)
    frame = _frames(
        ["2026-12-08", "2026-12-09", "2026-12-10"],
        [
            (98.0, 101.0, 96.0, 100.0),  # no hit
            (97.0, 99.0, 94.0, 96.0),    # stop hit
            (96.0, 99.0, 95.0, 98.0),    # not processed after the close
        ],
    )
    provider = FakeProvider(history={"AAA.NS": frame})
    notifier, sheets = FakeNotifier(), FakeSheets()
    now = india_time("2026-12-10", "15:56")

    result = run_finalize(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=now,
        finalize_max_attempts=1,
    )
    assert result.status == "OK"
    closed = storage.get_trade(trade.id)
    assert closed.status == "CLOSED"
    assert closed.exit_time == "2026-12-09"
    assert closed.last_managed_date == "2026-12-09"
    assert closed.exit_reason == "SL HIT"

    calls_after_first = len(provider.history_calls)
    second = run_finalize(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=now,
        finalize_max_attempts=1,
    )
    assert second.skipped is True
    assert len(provider.history_calls) == calls_after_first
    assert storage.get_trade(trade.id).status == "CLOSED"


def test_finalize_confirms_today_signal(tmp_path, make_config, storage, real_config):
    cfg = make_config(("AAA.NS",))
    full = build_signal_frame(end_day="2026-12-10", config=cfg)
    trade = _paper_trade(real_config, signal_date="2026-12-10")
    storage.insert_trade(trade)
    provider = FakeProvider(history={"AAA.NS": full})
    now = india_time("2026-12-10", "15:56")

    result = run_finalize(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=FakeNotifier(),
        sheets=FakeSheets(),
        now=now,
        finalize_max_attempts=1,
    )
    assert result.status == "OK"
    assert storage.get_trade(trade.id).signal_status == "CONFIRMED"
    assert storage.get_signal("2026-12-10", "AAA.NS")["final_status"] == "CONFIRMED"


def test_finalize_flips_today_signal(tmp_path, make_config, storage, real_config):
    cfg = make_config(("AAA.NS",))
    full = build_signal_frame(end_day="2026-12-10", config=cfg)
    last = len(full) - 1
    close = float(full.iloc[last]["close"])
    full.iloc[last, full.columns.get_loc("open")] = close + 0.5
    full.iloc[last, full.columns.get_loc("low")] = close - 0.9
    full.iloc[last, full.columns.get_loc("high")] = close + 1.0
    trade = _paper_trade(real_config, signal_date="2026-12-10")
    storage.insert_trade(trade)
    provider = FakeProvider(history={"AAA.NS": full})
    now = india_time("2026-12-10", "15:56")

    result = run_finalize(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=FakeNotifier(),
        sheets=FakeSheets(),
        now=now,
        finalize_max_attempts=1,
    )
    assert result.status == "OK"
    assert storage.get_trade(trade.id).signal_status == "FLIPPED"
    assert storage.get_signal("2026-12-10", "AAA.NS")["final_status"] == "FLIPPED"


class _LateProvider(FakeProvider):
    """Returns no today candle on the first call, then the full frame."""

    def __init__(self, history, late_frame):
        super().__init__(history=history)
        self.late_frame = late_frame

    def get_history(self, symbols, *, include_today=False):
        self.history_calls.append((tuple(symbols), include_today))
        if len(self.history_calls) == 1:
            return {
                symbol: self.history[symbol].iloc[:-1].copy()
                for symbol in symbols
                if symbol in self.history
            }
        return {
            symbol: self.late_frame[symbol].copy()
            for symbol in symbols
            if symbol in self.late_frame
        }


def test_finalize_waits_for_the_final_candle(tmp_path, make_config, storage, real_config):
    cfg = make_config(("AAA.NS",))
    full = build_signal_frame(end_day="2026-12-10", config=cfg)
    trade = _paper_trade(real_config, signal_date="2026-12-10")
    storage.insert_trade(trade)
    provider = _LateProvider({"AAA.NS": full}, {"AAA.NS": full})
    sleeps: list[float] = []

    result = run_finalize(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=FakeNotifier(),
        sheets=FakeSheets(),
        now=india_time("2026-12-10", "15:56"),
        sleep=lambda seconds: sleeps.append(seconds),
        finalize_max_attempts=2,
        retry_interval_seconds=0.0,
    )
    assert result.status == "OK"
    assert sleeps == [0.0]
    assert storage.get_trade(trade.id).signal_status == "CONFIRMED"


def test_finalize_does_not_run_on_holiday(tmp_path, make_config, storage, real_config):
    cfg = make_config(("AAA.NS",))
    day = date(2026, 12, 10)
    calendar = HolidayCalendar({day: None})
    trade = _paper_trade(real_config, signal_date="2026-12-07")
    storage.insert_trade(trade)
    provider = FakeProvider()
    result = run_finalize(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=FakeNotifier(),
        sheets=FakeSheets(),
        calendar=calendar,
        now=india_time("2026-12-10", "15:56"),
    )
    assert result.status == "OK"
    assert provider.history_calls == []
    assert storage.get_trade(trade.id).status == "OPEN"


# ------------------------------------------------------------------- repair
def test_repair_replays_completed_days_only(tmp_path, make_config, storage, real_config):
    cfg = make_config(("AAA.NS",))
    trade = _paper_trade(
        real_config, signal_date="2026-12-07", last_managed_date="2026-12-07"
    )
    storage.insert_trade(trade)
    frame = _frames(
        ["2026-12-08", "2026-12-09", "2026-12-10"],
        [
            (98.0, 101.0, 96.0, 100.0),  # no hit
            (98.0, 101.0, 96.0, 99.0),   # no hit
            (97.0, 99.0, 94.0, 96.0),    # stop hit after the close
        ],
    )
    provider = FakeProvider(history={"AAA.NS": frame})
    notifier, sheets = FakeNotifier(), FakeSheets()

    # Before the close, today's candle must not be replayed.
    midday = run_repair(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=india_time("2026-12-10", "12:00"),
    )
    assert midday.status == "OK"
    open_trade = storage.get_trade(trade.id)
    assert open_trade.status == "OPEN"
    assert open_trade.last_managed_date == "2026-12-09"

    # After the close, the replay includes today and closes the trade on 12-10.
    after_close = run_repair(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=india_time("2026-12-10", "15:56"),
    )
    assert after_close.status == "OK"
    closed = storage.get_trade(trade.id)
    assert closed.status == "CLOSED"
    assert closed.exit_time == "2026-12-10"

    calls = len(provider.history_calls)
    again = run_repair(
        config=cfg,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        now=india_time("2026-12-10", "16:05"),
    )
    assert again.status == "OK"
    assert len(provider.history_calls) == calls
