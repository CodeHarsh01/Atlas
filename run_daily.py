#!/usr/bin/env python3
"""Single daily Railway cron entry point (runs Job 0 -> Job A -> Job B and exits)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd
import pytz
import requests

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from bot.config import Config  # noqa: E402
from bot.jobs import (  # noqa: E402
    JOB_FINALIZE,
    JOB_SCAN,
    JobResult,
    run_cache,
    run_finalize,
    run_repair,
    run_scan,
)
from bot.market_hours import (  # noqa: E402
    HolidayCalendar,
    is_trading_weekday,
    job_a_datetime,
    job_b_datetime,
    local_now,
    previous_trading_weekday,
)
from bot.providers import DataProvider  # noqa: E402
from bot.runtime import (  # noqa: E402
    bootstrap,
    resolve_cache_dir,
    resolve_db_path,
)
from bot.storage import Storage  # noqa: E402


LOGGER = logging.getLogger("reversal_swing_bot.daily")
MAX_RUNTIME_SECONDS = 3 * 60 * 60  # 3 hours hard cap
KEEP_AWAKE_INTERVAL_SECONDS = 120.0
JOB_A_LATE_GRACE_SECONDS = 120.0


def _parse_hhmm(raw: str, env_name: str) -> dt_time:
    try:
        hour_s, min_s = raw.strip().split(":", 1)
        return dt_time(int(hour_s), int(min_s))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Invalid {env_name}={raw!r}; expected HH:MM") from exc


def _combine_ist(day: date, value: dt_time, timezone: str) -> pd.Timestamp:
    tz = pytz.timezone(timezone)
    return pd.Timestamp(tz.localize(datetime.combine(day, value)))


def _default_keepalive(notifier: Any) -> None:
    """Make one tiny outbound request so Railway/network stays awake."""
    token = getattr(notifier, "_token", "")
    if token:
        try:
            requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=5)
            return
        except Exception as exc:  # noqa: BLE001
            LOGGER.debug("Keep-awake Telegram getMe failed: %s", type(exc).__name__)
    try:
        requests.head("https://www.google.com", timeout=5)
    except Exception as exc:  # noqa: BLE001
        LOGGER.debug("Keep-awake HEAD failed: %s", type(exc).__name__)


def _wait_until(
    target: pd.Timestamp,
    *,
    now_func: Callable[[], pd.Timestamp],
    sleep_func: Callable[[float], None],
    deadline: pd.Timestamp,
    keepalive_func: Callable[[], None],
    keepalive_interval: float = KEEP_AWAKE_INTERVAL_SECONDS,
) -> bool:
    """Sleep in bounded chunks until ``target`` (or ``deadline``).

    Returns True if ``target`` was reached before ``deadline``, False if timed out.
    """
    last_keepalive = now_func()
    while True:
        current = now_func()
        if current >= deadline and current < target:
            return False
        if current >= target:
            return True

        remaining = (target - current).total_seconds()
        until_deadline = (deadline - current).total_seconds()
        step = min(remaining, until_deadline, keepalive_interval)
        if step > 0:
            sleep_func(step)

        after_sleep = now_func()
        if (after_sleep - last_keepalive).total_seconds() >= keepalive_interval:
            try:
                keepalive_func()
            except Exception as exc:  # noqa: BLE001
                LOGGER.debug("Keep-awake error ignored: %s", type(exc).__name__)
            last_keepalive = after_sleep


def _mark_job_a_missed(storage: Storage, day_s: str, now_iso: str, reason: str) -> None:
    existing = storage.get_run(day_s, JOB_SCAN)
    if existing and existing.get("status") == "OK":
        return
    storage.upsert_run(
        {
            "date": day_s,
            "job": JOB_SCAN,
            "start_time": now_iso,
            "duration_seconds": 0.0,
            "status": "MISSED",
            "symbols_scanned": 0,
            "stale_count": 0,
            "signals_found": 0,
            "trades_entered": 0,
            "errors": reason,
        }
    )


def run_daily_workflow(
    *,
    config: Config,
    provider: DataProvider,
    storage: Storage,
    notifier: Any,
    sheets: Any,
    calendar: HolidayCalendar,
    cache_dir: Path,
    db_path: Path,
    dry_run: bool = False,
    export_db: bool = False,
    now_func: Optional[Callable[[], pd.Timestamp]] = None,
    sleep_func: Callable[[float], None] = time.sleep,
    keepalive_func: Optional[Callable[[], None]] = None,
    max_runtime_seconds: float = MAX_RUNTIME_SECONDS,
    finalize_max_attempts: int = 12,
    finalize_retry_interval: float = 300.0,
) -> int:
    """Execute the full single-day Railway cron workflow and return exit code."""
    clock_now = now_func or (lambda: local_now(None, config.timezone))
    keepalive = keepalive_func or (lambda: _default_keepalive(notifier))

    start_ts = clock_now()
    deadline = start_ts + timedelta(seconds=max_runtime_seconds)
    day = start_ts.date()
    day_s = day.isoformat()

    # Read optional staging overrides
    job0_override = os.environ.get("JOB0_TIME", "").strip()
    joba_override = os.environ.get("JOBA_TIME", "").strip()
    jobb_override = os.environ.get("JOBB_TIME", "").strip()
    force_trading_day = os.environ.get("FORCE_TRADING_DAY", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    if any([job0_override, joba_override, jobb_override, force_trading_day]):
        LOGGER.warning(
            "STAGING OVERRIDES ACTIVE: JOB0_TIME=%r JOBA_TIME=%r JOBB_TIME=%r FORCE_TRADING_DAY=%s",
            job0_override,
            joba_override,
            jobb_override,
            force_trading_day,
        )

    db_size = db_path.stat().st_size if db_path.exists() else 0
    trade_count = storage.count_trades()
    LOGGER.info(
        "Daily run started | date=%s | db=%s | size=%d bytes | trades=%d | dry_run=%s",
        day_s,
        db_path,
        db_size,
        trade_count,
        dry_run,
    )
    notifier.send(f"Daily run started ({day_s})\nDB trades: {trade_count}")

    # b) Missed-run check for previous trading day
    prev_day = previous_trading_weekday(day, calendar)
    prev_run = storage.get_run(prev_day.isoformat(), JOB_FINALIZE)
    if not (prev_run and prev_run.get("status") == "OK"):
        alert_msg = (
            f"Previous trading day's run missing ({prev_day.isoformat()} Job B not OK). "
            "Running missed-day replay for open trades."
        )
        LOGGER.warning(alert_msg)
        notifier.send_error(alert_msg)
        run_repair(
            config=config,
            storage=storage,
            provider=provider,
            notifier=notifier,
            sheets=sheets,
            calendar=calendar,
            now=start_ts,
        )

    # c) Non-trading day check (weekend / holiday)
    if not force_trading_day and not is_trading_weekday(day, calendar):
        msg = f"Non-trading day ({day_s}); exiting cleanly."
        LOGGER.info(msg)
        notifier.send(msg)
        return 0

    # Compute target job times from clock (or overrides)
    joba_dt = (
        _combine_ist(day, _parse_hhmm(joba_override, "JOBA_TIME"), config.timezone)
        if joba_override
        else pd.Timestamp(job_a_datetime(day, config, calendar))
    )
    jobb_dt = (
        _combine_ist(day, _parse_hhmm(jobb_override, "JOBB_TIME"), config.timezone)
        if jobb_override
        else pd.Timestamp(job_b_datetime(day, config, calendar))
    )
    if job0_override:
        job0_dt = _combine_ist(day, _parse_hhmm(job0_override, "JOB0_TIME"), config.timezone)
    else:
        default_job0_dt = _combine_ist(day, config.cache_time_value, config.timezone)
        job0_dt = min(default_job0_dt, joba_dt - timedelta(minutes=20))

    effective_calendar = HolidayCalendar.empty() if force_trading_day else calendar

    # d) Job 0 (cache)
    if clock_now() < job0_dt:
        LOGGER.info("Waiting until Job 0 (%s)...", job0_dt.strftime("%H:%M:%S"))
        if not _wait_until(
            job0_dt,
            now_func=clock_now,
            sleep_func=sleep_func,
            deadline=deadline,
            keepalive_func=keepalive,
        ):
            notifier.send_error(f"Daily run exceeded {max_runtime_seconds / 3600:.1f}h max runtime before Job 0")
            return 1

    cache_res: JobResult = run_cache(
        config=config,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        calendar=effective_calendar,
        now=clock_now(),
        cache_dir=cache_dir,
        sleep=sleep_func,
    )
    if cache_res.status == "FAILED":
        notifier.send_error(f"Daily run failed in Job 0 (CACHE): {cache_res.message}")
        return 1

    # e) Job A (pre-close scan)
    if clock_now() < joba_dt:
        LOGGER.info("Waiting until Job A (%s)...", joba_dt.strftime("%H:%M:%S"))
        if not _wait_until(
            joba_dt,
            now_func=clock_now,
            sleep_func=sleep_func,
            deadline=deadline,
            keepalive_func=keepalive,
        ):
            notifier.send_error(f"Daily run exceeded {max_runtime_seconds / 3600:.1f}h max runtime before Job A")
            return 1

    now_a = clock_now()
    if now_a > joba_dt + timedelta(seconds=JOB_A_LATE_GRACE_SECONDS):
        late_msg = (
            f"Job A started >{int(JOB_A_LATE_GRACE_SECONDS)}s past scheduled time "
            f"({joba_dt.strftime('%H:%M:%S')}); marking MISSED, entering nothing."
        )
        LOGGER.error(late_msg)
        _mark_job_a_missed(storage, day_s, now_a.isoformat(timespec="seconds"), late_msg)
        notifier.send_error(late_msg)
    else:
        scan_res: JobResult = run_scan(
            config=config,
            storage=storage,
            provider=provider,
            notifier=notifier,
            sheets=sheets,
            calendar=effective_calendar,
            now=now_a,
            cache_dir=cache_dir,
            sleep=sleep_func,
        )
        if scan_res.status == "FAILED":
            notifier.send_error(f"Daily run failed in Job A (SCAN): {scan_res.message}")
            return 1
        # If live quotes showed no bars for today, treat as non-trading day and exit 0
        if not force_trading_day and scan_res.signals_found == 0 and scan_res.trades_entered == 0:
            run_row = storage.get_run(day_s, JOB_SCAN)
            if run_row and run_row.get("symbols_scanned", 0) == 0 and run_row.get("status") == "OK":
                msg = f"No fresh live quotes for {day_s}; treated as non-trading day."
                LOGGER.info(msg)
                notifier.send(msg)
                return 0

    # f) Job B (finalize)
    if clock_now() < jobb_dt:
        LOGGER.info("Waiting until Job B (%s)...", jobb_dt.strftime("%H:%M:%S"))
        if not _wait_until(
            jobb_dt,
            now_func=clock_now,
            sleep_func=sleep_func,
            deadline=deadline,
            keepalive_func=keepalive,
        ):
            notifier.send_error(f"Daily run exceeded {max_runtime_seconds / 3600:.1f}h max runtime before Job B")
            return 1

    fin_res: JobResult = run_finalize(
        config=config,
        storage=storage,
        provider=provider,
        notifier=notifier,
        sheets=sheets,
        calendar=effective_calendar,
        now=clock_now(),
        cache_dir=cache_dir,
        sleep=sleep_func,
        finalize_max_attempts=finalize_max_attempts,
        retry_interval_seconds=finalize_retry_interval,
        export_db=export_db,
        dry_run=dry_run,
    )
    if fin_res.status == "FAILED":
        notifier.send_error(f"Daily run failed in Job B (FINALIZE): {fin_res.message}")
        return 1

    LOGGER.info("Daily run completed successfully for %s.", day_s)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Single daily Railway cron runner")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate without writing to SQLite, Sheets, or Telegram",
    )
    parser.add_argument(
        "--export-db",
        action="store_true",
        help="Send SQLite database backup to Telegram after Job B",
    )
    args = parser.parse_args(argv)

    config, provider, storage, notifier, sheets, calendar = bootstrap(
        BASE_DIR, verify_storage=True, dry_run=args.dry_run
    )
    try:
        return run_daily_workflow(
            config=config,
            provider=provider,
            storage=storage,
            notifier=notifier,
            sheets=sheets,
            calendar=calendar,
            cache_dir=resolve_cache_dir(config),
            db_path=resolve_db_path(config),
            dry_run=args.dry_run,
            export_db=args.export_db,
        )
    finally:
        storage.close()


if __name__ == "__main__":
    raise SystemExit(main())
