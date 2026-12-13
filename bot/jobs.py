"""Scheduled job implementations: cache, pre-close scan, post-close finalize.

Each function is a short, bounded unit of work. SQLite is written first;
Telegram and Google Sheets are best-effort and can never roll back a trade.
"""

from __future__ import annotations

import logging
import statistics
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

import pandas as pd

from .config import Config
from .market_hours import (
    HolidayCalendar,
    close_time_for,
    has_today_bars,
    is_trading_weekday,
    local_now,
    previous_trading_weekday,
)
from .paper_engine import (
    PaperTrade,
    apply_candle,
    compute_stats,
    create_paper_trade,
    mark_signal_status,
    set_equity_after,
    sizing_equity,
)
from .providers import DataProvider, Quote
from .storage import HistoryCache, Storage
from .strategy import (
    append_provisional_candle,
    has_candle_on,
    latest_signal,
)
from .telegram_notifier import (
    format_bot_started,
    format_cache_report,
    format_close_report,
    format_new_trade,
    format_scan_report,
    format_target_hit,
    format_trade_closed,
    format_trail_update,
)


LOGGER = logging.getLogger(__name__)

JOB_CACHE = "CACHE"
JOB_SCAN = "SCAN"
JOB_FINALIZE = "FINALIZE"
JOB_REPAIR = "REPAIR"


@dataclass(frozen=True)
class JobResult:
    """Outcome returned to the thin run scripts."""

    job: str
    date: str
    status: str
    duration_seconds: float
    message: str = ""
    signals_found: int = 0
    trades_entered: int = 0
    stale_count: int = 0
    errors: tuple[str, ...] = ()
    skipped: bool = False

    @property
    def ok(self) -> bool:
        return self.status in {"OK", "MISSED"} and not self.skipped


class _Deadline:
    """Bounded deadline based on an injectable monotonic clock."""

    def __init__(self, seconds: float, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.started = clock()
        self.deadline = self.started + max(0.0, float(seconds))

    def expired(self) -> bool:
        return self.clock() >= self.deadline


def _duration(start: float, clock: Callable[[], float]) -> float:
    return max(0.0, float(clock() - start))


def _existing_ok(storage: Storage, day: str, job: str) -> bool:
    run = storage.get_run(day, job)
    return bool(run and run.get("status") == "OK")


def _write_run(
    storage: Storage,
    *,
    day: str,
    job: str,
    start_time: str,
    duration_seconds: float,
    status: str,
    symbols_scanned: int = 0,
    stale_count: int = 0,
    signals_found: int = 0,
    trades_entered: int = 0,
    errors: Sequence[str] = (),
) -> dict[str, Any]:
    run = {
        "date": day,
        "job": job,
        "start_time": start_time,
        "duration_seconds": round(duration_seconds, 3),
        "status": status,
        "symbols_scanned": int(symbols_scanned),
        "stale_count": int(stale_count),
        "signals_found": int(signals_found),
        "trades_entered": int(trades_entered),
        "errors": "; ".join(str(e) for e in errors)[:4000],
    }
    storage.upsert_run(run)
    return run


def _scan_row(
    *,
    day: str,
    job: str,
    start_time: str,
    duration_seconds: float,
    status: str,
    symbols_scanned: int,
    stale_count: int,
    signals_found: int,
    trades_entered: int,
    skipped: int,
    avg_staleness: Optional[float],
    max_staleness: Optional[float],
) -> dict[str, Any]:
    return {
        "date": day,
        "job": job,
        "start": start_time,
        "duration_seconds": duration_seconds,
        "status": status,
        "symbols_scanned": symbols_scanned,
        "stale_count": stale_count,
        "signals_found": signals_found,
        "trades_entered": trades_entered,
        "skipped": skipped,
        "avg_staleness": avg_staleness,
        "max_staleness": max_staleness,
    }


def _event(level: str, job: str, message: str) -> dict[str, str]:
    return {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "level": level,
        "job": job,
        "message": message,
    }


def _notify(notifier: Any, text: str) -> bool:
    try:
        return bool(notifier.send(text))
    except Exception as exc:  # noqa: BLE001 - notification failures never block
        LOGGER.error("Notifier failure: %s", type(exc).__name__)
        return False


def _alert(notifier: Any, text: str) -> bool:
    try:
        if hasattr(notifier, "send_error"):
            return bool(notifier.send_error(text))
        return bool(notifier.send("ERROR ALERT\n" + text))
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("Error alert failure: %s", type(exc).__name__)
        return False


def _sheets_call(sheets: Any, method: str, *args: Any) -> Any:
    try:
        func = getattr(sheets, method, None)
        if func is None:
            return None
        return func(*args)
    except Exception as exc:  # noqa: BLE001 - Sheets must never block trading
        LOGGER.error("Sheets %s failure: %s", method, type(exc).__name__)
        return None


def _summary_metrics(storage: Storage, config: Config) -> dict[str, Any]:
    trades = storage.get_trades()
    stats = compute_stats(trades, config.paper.start_capital)
    signals = storage.get_signals()
    confirmed = sum(1 for s in signals if s.get("final_status") == "CONFIRMED")
    flipped = sum(1 for s in signals if s.get("final_status") == "FLIPPED")
    evaluated = confirmed + flipped
    return {
        "total_trades": stats.total_trades,
        "wins": stats.wins,
        "losses": stats.losses,
        "win_rate_pct": stats.win_rate,
        "total_points": stats.total_points,
        "avg_points": stats.avg_points,
        "avg_r": stats.avg_r,
        "target_hits": stats.target_hits,
        "signals_confirmed": confirmed,
        "signals_flipped": flipped,
        "flip_rate_pct": (flipped / evaluated * 100.0) if evaluated else 0.0,
        "skipped_count": storage.count_skipped(),
        "best_trade": stats.best_trade,
        "worst_trade": stats.worst_trade,
        "current_equity": stats.final_equity,
        "peak_equity": stats.peak_equity,
        "max_drawdown_pct": stats.max_drawdown_pct,
        "return_pct": stats.return_pct,
    }


def _write_standard_outputs(
    *,
    storage: Storage,
    config: Config,
    sheets: Any,
    day: str,
    job: str,
    scan: dict[str, Any],
    events: Sequence[dict[str, Any]],
) -> None:
    """Sheets calls used by every job, in a fixed order, all failure-safe."""
    _sheets_call(sheets, "upsert_scan", scan)
    _sheets_call(sheets, "write_summary", _summary_metrics(storage, config))
    _sheets_call(sheets, "append_logs", list(events))


# =============================================================================
# Job 0 - cache history
# =============================================================================
def run_cache(
    *,
    config: Config,
    storage: Storage,
    provider: DataProvider,
    notifier: Any,
    sheets: Any,
    calendar: Optional[HolidayCalendar] = None,
    now: Optional[pd.Timestamp | datetime] = None,
    cache_dir: Optional[Path] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    logger: logging.Logger = LOGGER,
) -> JobResult:
    """Download and cache daily history (excluding today's partial candle)."""
    started = clock()
    start_time = datetime.now().isoformat(timespec="seconds")
    now_local = local_now(now, config.timezone)
    day = now_local.date()
    day_s = day.isoformat()
    calendar = calendar or HolidayCalendar.empty()

    if _existing_ok(storage, day_s, JOB_CACHE):
        logger.info("CACHE already completed for %s; skipping", day_s)
        return JobResult(JOB_CACHE, day_s, "OK", 0.0, "already completed", skipped=True)

    events = [_event("INFO", JOB_CACHE, "Job started")]
    _notify(notifier, format_bot_started(JOB_CACHE, day_s))

    errors: list[str] = []
    failures: list[str] = []
    saved = 0
    total = len(config.symbols)
    status = "OK"
    note = ""

    try:
        if not is_trading_weekday(day, calendar):
            note = "Non-trading day; cache skipped."
            logger.info(note)
            events.append(_event("INFO", JOB_CACHE, note))
        else:
            quotes = provider.get_live_quotes(config.symbols)
            if not has_today_bars(list(quotes.values()), day, config.timezone):
                note = "No live bars dated today; treated as non-trading."
                logger.info(note)
                events.append(_event("INFO", JOB_CACHE, note))
            else:
                frames = provider.get_history(config.symbols, include_today=False)
                cache = HistoryCache(cache_dir or config.history_cache_dir)
                for symbol in config.symbols:
                    frame = frames.get(symbol)
                    if frame is None or len(frame) == 0:
                        failures.append(symbol)
                        continue
                    try:
                        cache.save(symbol, frame)
                        saved += 1
                    except Exception as exc:  # noqa: BLE001
                        failures.append(symbol)
                        errors.append(f"{symbol}: cache save failed ({type(exc).__name__})")
                if failures:
                    errors.append(f"history failures: {', '.join(failures[:20])}")
                if saved == 0:
                    status = "FAILED"
                    errors.append("no history could be cached")
                events.append(
                    _event(
                        "INFO" if not failures else "WARNING",
                        JOB_CACHE,
                        f"Cached {saved}/{total} symbols; {len(failures)} failures",
                    )
                )
    except Exception as exc:  # noqa: BLE001 - always persist a run row
        status = "FAILED"
        errors.append(f"unexpected: {type(exc).__name__}: {exc}")
        logger.exception("CACHE job failed")
        _alert(notifier, "CACHE job failed: " + errors[-1])

    duration = _duration(started, clock)
    run = _write_run(
        storage,
        day=day_s,
        job=JOB_CACHE,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=saved,
        stale_count=0,
        signals_found=0,
        trades_entered=0,
        errors=errors,
    )
    scan = _scan_row(
        day=day_s,
        job=JOB_CACHE,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=saved,
        stale_count=0,
        signals_found=0,
        trades_entered=0,
        skipped=len(failures),
        avg_staleness=None,
        max_staleness=None,
    )
    _notify(
        notifier,
        format_cache_report(
            day=day_s,
            status=status,
            total=total,
            saved=saved,
            failures=failures,
            duration_seconds=duration,
        )
        + (f"\n{note}" if note else ""),
    )
    if status == "FAILED":
        _alert(notifier, "Cache failed: " + "; ".join(errors[:5]))
    events.append(_event("INFO" if status == "OK" else "ERROR", JOB_CACHE, f"Job finished: {status}"))
    _sheets_call(sheets, "append_logs", events)
    _sheets_call(sheets, "upsert_scan", scan)
    return JobResult(
        JOB_CACHE,
        day_s,
        status,
        duration,
        run["errors"],
        errors=tuple(errors),
    )


# =============================================================================
# Job A - pre-close scan and paper entries
# =============================================================================
def run_scan(
    *,
    config: Config,
    storage: Storage,
    provider: DataProvider,
    notifier: Any,
    sheets: Any,
    calendar: Optional[HolidayCalendar] = None,
    now: Optional[pd.Timestamp | datetime] = None,
    cache_dir: Optional[Path] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    logger: logging.Logger = LOGGER,
) -> JobResult:
    """Scan provisional candles and open paper trades before the close."""
    started = clock()
    start_time = datetime.now().isoformat(timespec="seconds")
    now_local = local_now(now, config.timezone)
    day = now_local.date()
    day_s = day.isoformat()
    calendar = calendar or HolidayCalendar.empty()
    deadline = _Deadline(config.job_a_timeout_seconds, clock)

    if _existing_ok(storage, day_s, JOB_SCAN):
        logger.info("SCAN already completed for %s; skipping", day_s)
        return JobResult(JOB_SCAN, day_s, "OK", 0.0, "already completed", skipped=True)

    events = [_event("INFO", JOB_SCAN, "Job started")]
    _notify(notifier, format_bot_started(JOB_SCAN, day_s))

    errors: list[str] = []
    signal_rows: list[dict[str, Any]] = []
    new_trades: list[PaperTrade] = []
    skipped: list[tuple[str, str]] = []
    quotes: dict[str, Quote] = {}
    staleness_values: list[float] = []
    stale_count = 0
    symbols_scanned = 0
    signals_found = 0
    status = "OK"
    note = ""
    avg_staleness: Optional[float] = None
    max_staleness: Optional[float] = None
    close_time = close_time_for(day, config, calendar)
    close_dt = pd.Timestamp(datetime.combine(day, close_time)).tz_localize(config.timezone)

    try:
        # Trading-day check needs live data; weekend/holiday is a cheap first test.
        if not is_trading_weekday(day, calendar):
            note = "Non-trading day (weekend/holiday)."
            logger.info(note)
            events.append(_event("INFO", JOB_SCAN, note))
        else:
            quotes = provider.get_live_quotes(config.symbols)
            if not has_today_bars(list(quotes.values()), day, config.timezone):
                note = "No fresh live data for today; treated as non-trading."
                logger.info(note)
                events.append(_event("INFO", JOB_SCAN, note))
            elif now_local >= close_dt:
                status = "MISSED"
                errors.append("Job A started at/after market close; no entries taken")
                events.append(_event("ERROR", JOB_SCAN, errors[-1]))
            else:
                # Freshness / stale-abort gate.
                stale_symbols: list[str] = []
                for symbol in config.symbols:
                    quote = quotes.get(symbol)
                    if quote is None or not quote.has_data or quote.date(config.timezone) != day:
                        stale_symbols.append(symbol)
                        continue
                    age = quote.staleness_seconds(now_local, config.timezone)
                    if age is not None:
                        staleness_values.append(age)
                    if age is None or age > config.max_quote_age_seconds:
                        stale_symbols.append(symbol)
                stale_count = len(stale_symbols)
                stale_pct = (stale_count / len(config.symbols) * 100.0) if config.symbols else 0.0
                if staleness_values:
                    avg_staleness = float(statistics.mean(staleness_values))
                    max_staleness = float(max(staleness_values))

                if stale_pct > config.max_stale_symbols_pct:
                    status = "MISSED"
                    errors.append(
                        f"Stale symbols {stale_count}/{len(config.symbols)} "
                        f"({stale_pct:.1f}%) exceed {config.max_stale_symbols_pct:.1f}%; "
                        "scan aborted"
                    )
                    events.append(_event("ERROR", JOB_SCAN, errors[-1]))
                    _alert(notifier, errors[-1])
                elif deadline.expired():
                    status = "MISSED"
                    errors.append("Job A timeout before scan; no entries taken")
                    events.append(_event("ERROR", JOB_SCAN, errors[-1]))
                else:
                    fresh_symbols = [
                        symbol
                        for symbol in config.symbols
                        if symbol not in set(stale_symbols)
                    ]
                    cache = HistoryCache(cache_dir or config.history_cache_dir)
                    history = cache.load_many(config.symbols)
                    prev_trading_day = previous_trading_weekday(day, calendar)
                    needs_refresh: list[str] = []
                    for symbol in config.symbols:
                        cached_frame = history.get(symbol)
                        if cached_frame is None or len(cached_frame) == 0:
                            needs_refresh.append(symbol)
                            continue
                        last_cached = pd.Timestamp(cached_frame.index[-1]).date()
                        if last_cached < prev_trading_day:
                            needs_refresh.append(symbol)
                    if needs_refresh and not deadline.expired():
                        LOGGER.info(
                            "Refetching history for %d symbol(s) missing cache through %s",
                            len(needs_refresh),
                            prev_trading_day,
                        )
                        fetched = provider.get_history(needs_refresh, include_today=False)
                        for symbol, frame in fetched.items():
                            try:
                                cache.save(symbol, frame)
                                history[symbol] = frame
                            except Exception as exc:  # noqa: BLE001
                                errors.append(f"{symbol}: cache save failed ({type(exc).__name__})")

                    if deadline.expired():
                        status = "MISSED"
                        errors.append("Job A timeout while loading history; no entries taken")
                        events.append(_event("ERROR", JOB_SCAN, errors[-1]))
                    else:
                        # Build provisional candles and evaluate every fresh symbol.
                        candidates: list[tuple[str, pd.Series]] = []
                        for symbol in sorted(fresh_symbols):
                            frame = history.get(symbol)
                            quote = quotes.get(symbol)
                            if frame is None or len(frame) == 0 or quote is None or not quote.has_data:
                                continue
                            try:
                                provisional = append_provisional_candle(
                                    frame,
                                    day=day,
                                    open_price=float(quote.open),
                                    high=float(quote.high),
                                    low=float(quote.low),
                                    close=float(quote.last_price),
                                )
                                is_signal, row = latest_signal(provisional, config.strategy)
                            except Exception as exc:  # noqa: BLE001
                                errors.append(f"{symbol}: signal evaluation failed ({type(exc).__name__})")
                                continue
                            symbols_scanned += 1
                            if not is_signal:
                                continue
                            signals_found += 1
                            candidates.append((symbol, row))

                        open_trades = storage.get_open_trades()
                        all_trades = storage.get_trades()
                        equity = sizing_equity(
                            config.paper.start_capital,
                            all_trades,
                            config.paper.compounding,
                        )

                        for symbol, row in candidates:
                            quote = quotes[symbol]
                            age = quote.staleness_seconds(now_local, config.timezone)
                            signal_row = {
                                "date": day_s,
                                "symbol": symbol,
                                "decision": "SKIPPED",
                                "reason": "",
                                "scan_price": float(quote.last_price or 0.0),
                                "ema20": _row_float(row, "ema_fast"),
                                "ema50": _row_float(row, "ema_slow"),
                                "ema100": _row_float(row, "ema_trend"),
                                "atr": _row_float(row, "atr"),
                                "quote_staleness_seconds": age,
                                "final_status": "",
                            }

                            if deadline.expired():
                                status = "MISSED"
                                signal_row["reason"] = "run timeout"
                            elif now_local >= close_dt:
                                status = "MISSED"
                                signal_row["reason"] = "past market close"
                            elif storage.has_entry_on(symbol, day_s):
                                signal_row["reason"] = "already entered today"
                            elif config.paper.one_trade_per_symbol and storage.has_open_symbol(symbol):
                                signal_row["reason"] = "already open"
                            elif len(open_trades) >= config.paper.max_open_trades:
                                signal_row["reason"] = "max trades reached"
                            else:
                                ema50 = _row_float(row, "ema_slow")
                                atr_value = _row_float(row, "atr")
                                if not _finite(ema50) or not _finite(atr_value):
                                    signal_row["reason"] = "missing indicators"
                                else:
                                    slip = config.paper.slippage_pct / 100.0
                                    entry_price = float(quote.last_price or 0.0) * (1.0 + slip)
                                    stop_loss = ema50 - config.strategy.sl_buffer_atr_mult * atr_value
                                    trade, reason = create_paper_trade(
                                        symbol=symbol,
                                        signal_date=day_s,
                                        entry_time=now_local.isoformat(),
                                        entry_price=entry_price,
                                        stop_loss=stop_loss,
                                        equity=equity,
                                        open_trades=open_trades,
                                        cfg=config.paper,
                                        target_rr=config.strategy.target_rr,
                                        trail_distance_mult=config.strategy.trail_distance_mult,
                                        signal_status="PROVISIONAL",
                                        ema20=_row_float(row, "ema_fast"),
                                        ema50=ema50,
                                        ema100=_row_float(row, "ema_trend"),
                                        atr=atr_value,
                                        signal_close=float(quote.last_price or 0.0),
                                        quote_time=quote.timestamp.isoformat()
                                        if quote.timestamp is not None
                                        else None,
                                        quote_staleness_seconds=age,
                                    )
                                    if reason is not None or trade is None:
                                        signal_row["reason"] = reason or "entry rejected"
                                    else:
                                        inserted = storage.insert_trade(trade)
                                        if not inserted:
                                            signal_row["reason"] = "already exists"
                                        else:
                                            signal_row["decision"] = "ENTERED"
                                            signal_row["reason"] = "entered"
                                            signal_row["final_status"] = "PROVISIONAL"
                                            new_trades.append(trade)
                                            open_trades.append(trade)

                            storage.upsert_signal(signal_row)
                            signal_rows.append(signal_row)
                            if signal_row["decision"] == "SKIPPED":
                                skipped.append((symbol, signal_row["reason"]))

                        if status == "MISSED" and not errors:
                            errors.append("Job A stopped before all entries (timeout/close)")
                            events.append(_event("ERROR", JOB_SCAN, errors[-1]))
                            _alert(notifier, errors[-1])
    except Exception as exc:  # noqa: BLE001 - persist what happened
        status = "FAILED"
        errors.append(f"unexpected: {type(exc).__name__}: {exc}")
        logger.exception("SCAN job failed")
        _alert(notifier, "SCAN job failed: " + errors[-1])

    duration = _duration(started, clock)
    run = _write_run(
        storage,
        day=day_s,
        job=JOB_SCAN,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=symbols_scanned,
        stale_count=stale_count,
        signals_found=signals_found,
        trades_entered=len(new_trades),
        errors=errors,
    )
    stale_pct = (stale_count / len(config.symbols) * 100.0) if config.symbols else 0.0
    scan = _scan_row(
        day=day_s,
        job=JOB_SCAN,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=symbols_scanned,
        stale_count=stale_count,
        signals_found=signals_found,
        trades_entered=len(new_trades),
        skipped=len(skipped),
        avg_staleness=avg_staleness,
        max_staleness=max_staleness,
    )

    # Output order: SQLite (already), Telegram, then Sheets.
    _notify(
        notifier,
        format_scan_report(
            day=day_s,
            status=status,
            symbols_scanned=symbols_scanned,
            stale_count=stale_count,
            signals_found=signals_found,
            entered=len(new_trades),
            skipped=skipped,
            duration_seconds=duration,
            stale_pct=stale_pct,
            avg_staleness=avg_staleness,
            max_staleness=max_staleness,
            note=note or None,
        ),
    )
    for trade in new_trades:
        _notify(notifier, format_new_trade(trade, trade.quote_staleness_seconds))
    if status in {"MISSED", "FAILED"}:
        _alert(notifier, f"SCAN {status}: " + "; ".join(errors[:5]))

    events.append(_event("INFO" if status == "OK" else "ERROR", JOB_SCAN, f"Job finished: {status}"))
    _sheets_call(sheets, "sync_trades", new_trades)
    _sheets_call(sheets, "sync_signals", signal_rows)
    _write_standard_outputs(
        storage=storage,
        config=config,
        sheets=sheets,
        day=day_s,
        job=JOB_SCAN,
        scan=scan,
        events=events,
    )
    return JobResult(
        JOB_SCAN,
        day_s,
        status,
        duration,
        run["errors"],
        signals_found=signals_found,
        trades_entered=len(new_trades),
        stale_count=stale_count,
        errors=tuple(errors),
    )


# =============================================================================
# Job B - finalize
# =============================================================================
def run_finalize(
    *,
    config: Config,
    storage: Storage,
    provider: DataProvider,
    notifier: Any,
    sheets: Any,
    calendar: Optional[HolidayCalendar] = None,
    now: Optional[pd.Timestamp | datetime] = None,
    cache_dir: Optional[Path] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    finalize_max_attempts: int = 12,
    retry_interval_seconds: float = 300.0,
    export_db: bool = False,
    dry_run: bool = False,
    logger: logging.Logger = LOGGER,
) -> JobResult:
    """Manage open trades with final candles, replay missed days, recheck flips."""
    started = clock()
    start_time = datetime.now().isoformat(timespec="seconds")
    now_local = local_now(now, config.timezone)
    day = now_local.date()
    day_s = day.isoformat()
    calendar = calendar or HolidayCalendar.empty()

    if _existing_ok(storage, day_s, JOB_FINALIZE):
        logger.info("FINALIZE already completed for %s; skipping", day_s)
        return JobResult(JOB_FINALIZE, day_s, "OK", 0.0, "already completed", skipped=True)

    events = [_event("INFO", JOB_FINALIZE, "Job started")]
    _notify(notifier, format_bot_started(JOB_FINALIZE, day_s))

    errors: list[str] = []
    changed: dict[str, PaperTrade] = {}
    closed_for_report: list[PaperTrade] = []
    target_events: list[PaperTrade] = []
    trail_events: list[tuple[PaperTrade, float, float]] = []
    flips: list[PaperTrade] = []
    confirmed = 0
    status = "OK"
    symbols_scanned = 0
    signals_found = 0

    open_before = [
        trade
        for trade in storage.get_open_trades()
        if trade.signal_date < day_s
    ]
    today_trades = storage.get_trades_on(day_s)
    required = sorted(
        {trade.symbol for trade in open_before}
        | {trade.symbol for trade in today_trades}
    )

    try:
        if not is_trading_weekday(day, calendar):
            logger.info("Non-trading day; finalize skipped.")
            events.append(_event("INFO", JOB_FINALIZE, "Non-trading day; finalize skipped."))
        elif required:
            histories: dict[str, pd.DataFrame] = {}
            missing: list[str] = list(required)
            attempts = max(1, int(finalize_max_attempts))
            for attempt in range(1, attempts + 1):
                fetched = provider.get_history(required, include_today=True)
                for symbol in required:
                    frame = fetched.get(symbol)
                    if frame is not None and has_candle_on(frame, day):
                        histories[symbol] = frame
                missing = [symbol for symbol in required if symbol not in histories]
                if not missing:
                    break
                if attempt < attempts:
                    events.append(
                        _event(
                            "WARNING",
                            JOB_FINALIZE,
                            f"Final candle missing for {len(missing)} symbol(s); "
                            f"retry {attempt}/{attempts - 1}",
                        )
                    )
                    sleep(retry_interval_seconds)
            if missing:
                status = "MISSED"
                errors.append(
                    "Final candle unavailable after retries for: " + ", ".join(missing[:20])
                )
                events.append(_event("ERROR", JOB_FINALIZE, errors[-1]))
                _alert(notifier, errors[-1])
            else:
                symbols_scanned = len(required)
                # ---- manage trades entered before today, replaying missed days
                for trade in open_before:
                    frame = histories.get(trade.symbol)
                    if frame is None:
                        errors.append(f"{trade.symbol}: no final history")
                        continue
                    last = trade.last_managed_date or trade.signal_date
                    try:
                        last_day = date.fromisoformat(last)
                    except ValueError:
                        last_day = date.fromisoformat(trade.signal_date)
                    candles = frame[frame.index.date > last_day]
                    candles = candles[candles.index.date <= day]
                    for position in range(len(candles)):
                        candle = candles.iloc[position]
                        candle_day = pd.Timestamp(candles.index[position]).date().isoformat()
                        old_sl = trade.current_sl
                        trade, event = apply_candle(
                            trade,
                            candle_date=candle_day,
                            candle_open=float(candle["open"]),
                            candle_high=float(candle["high"]),
                            candle_low=float(candle["low"]),
                            slippage_pct=config.paper.slippage_pct,
                        )
                        if event.target_hit_now:
                            target_events.append(trade)
                        if event.sl_trailed and not event.target_hit_now:
                            trail_events.append((trade, old_sl, trade.current_sl))
                        if event.closed:
                            equity_before_close = storage.realized_equity(
                                config.paper.start_capital
                            )
                            trade = set_equity_after(trade, equity_before_close)
                            storage.update_trade(trade)
                            changed[trade.id] = trade
                            if candle_day == day_s:
                                closed_for_report.append(trade)
                            break
                        storage.update_trade(trade)
                        changed[trade.id] = trade

                # ---- recheck today's entries on the final candle
                for trade in today_trades:
                    frame = histories.get(trade.symbol)
                    if frame is None:
                        errors.append(f"{trade.symbol}: no final history for recheck")
                        continue
                    final_frame = frame[frame.index.date <= day]
                    is_signal, row = latest_signal(final_frame, config.strategy)
                    updated = mark_signal_status(trade, is_signal)
                    storage.update_trade(updated)
                    changed[updated.id] = updated
                    final_status = "CONFIRMED" if is_signal else "FLIPPED"
                    storage.update_signal_final(day_s, trade.symbol, final_status)
                    existing_signal = storage.get_signal(day_s, trade.symbol) or {
                        "date": day_s,
                        "symbol": trade.symbol,
                        "decision": "ENTERED",
                        "reason": "entered",
                        "scan_price": trade.signal_close,
                        "ema20": trade.ema20,
                        "ema50": trade.ema50,
                        "ema100": trade.ema100,
                        "atr": trade.atr,
                        "quote_staleness_seconds": trade.quote_staleness_seconds,
                        "final_status": final_status,
                    }
                    existing_signal["final_status"] = final_status
                    storage.upsert_signal(existing_signal)
                    changed[updated.id] = updated
                    signals_found += 1
                    if is_signal:
                        confirmed += 1
                    else:
                        flips.append(updated)
    except Exception as exc:  # noqa: BLE001 - persist what happened
        status = "FAILED"
        errors.append(f"unexpected: {type(exc).__name__}: {exc}")
        logger.exception("FINALIZE job failed")
        _alert(notifier, "FINALIZE job failed: " + errors[-1])

    duration = _duration(started, clock)
    all_closed = storage.get_closed_trades()
    stats = compute_stats(storage.get_trades(), config.paper.start_capital)
    today_points = sum(float(t.pnl_points or 0.0) for t in closed_for_report)
    equity = storage.realized_equity(config.paper.start_capital)
    open_after = storage.get_open_trades()

    run = _write_run(
        storage,
        day=day_s,
        job=JOB_FINALIZE,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=symbols_scanned,
        stale_count=0,
        signals_found=signals_found,
        trades_entered=0,
        errors=errors,
    )
    scan = _scan_row(
        day=day_s,
        job=JOB_FINALIZE,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=symbols_scanned,
        stale_count=0,
        signals_found=signals_found,
        trades_entered=0,
        skipped=len(flips),
        avg_staleness=None,
        max_staleness=None,
    )

    # Telegram events (after SQLite).
    for trade in target_events:
        _notify(notifier, format_target_hit(trade, trade.current_sl))
    if config.notifications.notify_trail_updates:
        for trade, old_sl, new_sl in trail_events:
            _notify(notifier, format_trail_update(trade, old_sl, new_sl))
    for trade, win_rate, total_points, running_equity in _running_close_messages(
        closed_for_report, all_closed, config.paper.start_capital
    ):
        _notify(
            notifier,
            format_trade_closed(
                trade,
                win_rate=win_rate,
                total_points=total_points,
                equity=running_equity,
            ),
        )
    _notify(
        notifier,
        format_close_report(
            day=day_s,
            status=status,
            closed=closed_for_report,
            targets_hit=target_events,
            open_trades=open_after,
            flips=flips,
            confirmed=confirmed,
            today_points=today_points,
            equity=equity,
            errors=errors,
        ),
    )
    if status in {"MISSED", "FAILED"}:
        _alert(notifier, f"FINALIZE {status}: " + "; ".join(errors[:5]))

    events.append(
        _event(
            "INFO" if status == "OK" else "ERROR",
            JOB_FINALIZE,
            f"Job finished: {status}; closed={len(closed_for_report)}, "
            f"target_hits={len(target_events)}, flips={len(flips)}",
        )
    )
    _sheets_call(sheets, "sync_trades", list(changed.values()))
    today_signal_rows = [storage.get_signal(day_s, t.symbol) for t in today_trades]
    _sheets_call(sheets, "sync_signals", [row for row in today_signal_rows if row])
    _write_standard_outputs(
        storage=storage,
        config=config,
        sheets=sheets,
        day=day_s,
        job=JOB_FINALIZE,
        scan=scan,
        events=events,
    )
    if not dry_run and (day.weekday() == 4 or export_db):
        db_file = getattr(storage, "db_path", None)
        if db_file and str(db_file) != ":memory:":
            from .runtime import send_telegram_document

            send_telegram_document(
                notifier,
                Path(db_file),
                caption=f"Reversal Swing DB backup ({day_s})",
            )
    return JobResult(
        JOB_FINALIZE,
        day_s,
        status,
        duration,
        run["errors"],
        signals_found=signals_found,
        trades_entered=0,
        errors=tuple(errors),
    )


# =============================================================================
# Startup repair pass - replay completed days for open trades
# =============================================================================
def run_repair(
    *,
    config: Config,
    storage: Storage,
    provider: DataProvider,
    notifier: Any,
    sheets: Any,
    calendar: Optional[HolidayCalendar] = None,
    now: Optional[pd.Timestamp | datetime] = None,
    clock: Callable[[], float] = time.monotonic,
    logger: logging.Logger = LOGGER,
) -> JobResult:
    """Replay missed completed daily candles for every open trade.

    This is safe to run on every startup. It advances ``last_managed_date`` and
    therefore never processes the same candle twice. Today's candle is included
    only after the normal finalize window, otherwise it is left to Job B.
    """
    started = clock()
    start_time = datetime.now().isoformat(timespec="seconds")
    now_local = local_now(now, config.timezone)
    day = now_local.date()
    day_s = day.isoformat()
    calendar = calendar or HolidayCalendar.empty()
    errors: list[str] = []
    events = [_event("INFO", JOB_REPAIR, "Startup repair started")]

    close_dt = pd.Timestamp(
        datetime.combine(day, close_time_for(day, config, calendar))
    ).tz_localize(config.timezone)
    include_today = now_local >= close_dt + timedelta(
        minutes=config.finalize_delay_minutes
    )
    cutoff = day if include_today else day
    open_trades = [
        trade for trade in storage.get_open_trades() if trade.signal_date < day_s
    ]
    replayed = 0
    closed: list[PaperTrade] = []
    changed: dict[str, PaperTrade] = {}

    if not open_trades:
        events.append(_event("INFO", JOB_REPAIR, "No open trades to repair"))
    else:
        symbols = sorted({trade.symbol for trade in open_trades})
        try:
            histories = provider.get_history(symbols, include_today=include_today)
            for trade in open_trades:
                frame = histories.get(trade.symbol)
                if frame is None or len(frame) == 0:
                    errors.append(f"{trade.symbol}: no history for repair")
                    continue
                last = trade.last_managed_date or trade.signal_date
                try:
                    last_day = date.fromisoformat(last)
                except ValueError:
                    last_day = date.fromisoformat(trade.signal_date)
                candles = frame[frame.index.date > last_day]
                if include_today:
                    candles = candles[candles.index.date <= cutoff]
                else:
                    candles = candles[candles.index.date < cutoff]
                for position in range(len(candles)):
                    candle = candles.iloc[position]
                    candle_day = pd.Timestamp(candles.index[position]).date().isoformat()
                    trade, event = apply_candle(
                        trade,
                        candle_date=candle_day,
                        candle_open=float(candle["open"]),
                        candle_high=float(candle["high"]),
                        candle_low=float(candle["low"]),
                        slippage_pct=config.paper.slippage_pct,
                    )
                    replayed += 1
                    if event.closed:
                        equity_before_close = storage.realized_equity(
                            config.paper.start_capital
                        )
                        trade = set_equity_after(trade, equity_before_close)
                        storage.update_trade(trade)
                        changed[trade.id] = trade
                        closed.append(trade)
                        break
                    storage.update_trade(trade)
                    changed[trade.id] = trade
        except Exception as exc:  # noqa: BLE001 - startup must continue
            errors.append(f"repair failed: {type(exc).__name__}: {exc}")
            logger.exception("Repair pass failed")

    duration = _duration(started, clock)
    status = "OK" if not errors else "FAILED"
    run = _write_run(
        storage,
        day=day_s,
        job=JOB_REPAIR,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=len(open_trades),
        stale_count=0,
        signals_found=0,
        trades_entered=0,
        errors=errors,
    )
    scan = _scan_row(
        day=day_s,
        job=JOB_REPAIR,
        start_time=start_time,
        duration_seconds=duration,
        status=status,
        symbols_scanned=len(open_trades),
        stale_count=0,
        signals_found=0,
        trades_entered=0,
        skipped=0,
        avg_staleness=None,
        max_staleness=None,
    )
    # Keep startup quiet when there is nothing to replay.
    if replayed or closed or errors:
        lines = [
            "REPAIR PASS",
            f"Date: {day_s}",
            f"Status: {status}",
            f"Open trades checked: {len(open_trades)}",
            f"Candles replayed: {replayed}",
            f"Trades closed: {len(closed)}",
        ]
        for trade in closed:
            lines.append(
                f"  CLOSED {trade.symbol}: {trade.exit_reason} @ "
                f"{float(trade.exit_price or 0):.2f}, "
                f"{float(trade.pnl_points or 0):.2f} pts"
            )
        if errors:
            lines.append("Errors: " + "; ".join(errors[:10]))
        _notify(notifier, "\n".join(lines))
    if errors:
        _alert(notifier, "REPAIR errors: " + "; ".join(errors[:5]))

    events.append(
        _event(
            "INFO" if status == "OK" else "ERROR",
            JOB_REPAIR,
            f"Repair finished: replayed={replayed}, closed={len(closed)}",
        )
    )
    _sheets_call(sheets, "sync_trades", list(changed.values()))
    _write_standard_outputs(
        storage=storage,
        config=config,
        sheets=sheets,
        day=day_s,
        job=JOB_REPAIR,
        scan=scan,
        events=events,
    )
    return JobResult(
        JOB_REPAIR,
        day_s,
        status,
        duration,
        run["errors"],
        errors=tuple(errors),
    )


def _running_close_messages(
    closed_for_report: Sequence[PaperTrade],
    all_closed: Sequence[PaperTrade],
    start_capital: float,
) -> list[tuple[PaperTrade, float, float, float]]:
    """Compute running win rate / total points / equity at each close message."""
    if not closed_for_report:
        return []
    ordered = sorted(all_closed, key=lambda t: (t.exit_time or "", t.id))
    wanted = {t.id for t in closed_for_report}
    wins = 0
    total_points = 0.0
    equity = float(start_capital)
    result: list[tuple[PaperTrade, float, float, float]] = []
    for trade in ordered:
        points = float(trade.pnl_points or 0.0)
        wins += 1 if points > 0 else 0
        total_points += points
        equity += float(trade.pnl_amount or 0.0)
        if trade.id in wanted:
            count = ordered.index(trade) + 1
            result.append((trade, wins / count * 100.0, total_points, equity))
    return result


def _row_float(row: pd.Series, name: str) -> Optional[float]:
    try:
        value = float(row.get(name))
    except (TypeError, ValueError):
        return None
    return value if _finite(value) else None


def _finite(value: Optional[float]) -> bool:
    return value is not None and pd.notna(value) and abs(float(value)) != float("inf")
