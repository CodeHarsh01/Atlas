#!/usr/bin/env python3
"""Railway single-worker scheduler for the Reversal Swing paper bot.

Runs Job 0 (cache), Job A (pre-close scan), Job B (finalize) and a daily
heartbeat in Asia/Kolkata. This process only simulates trades; there is no
broker/order code anywhere in this project.

Environment variables (Railway):
  DB_PATH                         default /data/bot.db
  TELEGRAM_BOT_TOKEN
  TELEGRAM_CHAT_ID
  GOOGLE_SHEET_NAME
  GOOGLE_SERVICE_ACCOUNT_JSON     service-account JSON string, or a local path
  GOOGLE_SERVICE_ACCOUNT_FILE     local file alternative
  CACHE_DIR                       default <DB_PATH parent>/history
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from datetime import date, datetime, time as dt_time, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import pytz
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR.parent) not in sys.path:
    sys.path.insert(0, str(BASE_DIR.parent))

from reversal_swing_bot.bot.config import Config, load_config  # noqa: E402
from reversal_swing_bot.bot.jobs import (  # noqa: E402
    JOB_CACHE,
    JOB_FINALIZE,
    JOB_SCAN,
    _scan_row,
    _write_run,
    _write_standard_outputs,
    _event,
    run_cache,
    run_finalize,
    run_repair,
    run_scan,
)
from reversal_swing_bot.bot.market_hours import (  # noqa: E402
    HolidayCalendar,
    close_datetime,
    is_trading_weekday,
    job_a_datetime,
    job_b_datetime,
)
from reversal_swing_bot.bot.providers import YFinanceProvider  # noqa: E402
from reversal_swing_bot.bot.runtime import load_environment  # noqa: E402
from reversal_swing_bot.bot.sheets import SheetsClient  # noqa: E402
from reversal_swing_bot.bot.storage import Storage  # noqa: E402
from reversal_swing_bot.bot.telegram_notifier import TelegramNotifier  # noqa: E402


LOGGER = logging.getLogger("reversal_swing_bot.main")

JOB_GRACE_SECONDS = {
    JOB_CACHE: 1800,
    JOB_SCAN: 120,
    JOB_FINALIZE: 1800,
}


def _configure_logging(log_path: Path, level_name: str = "INFO") -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        root.addHandler(console)
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            file_handler = logging.FileHandler(log_path, encoding="utf-8")
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
        except OSError:
            root.warning("Could not open log file %s; console logging only", log_path)


def _resolve_db_path(base_dir: Path) -> Path:
    raw = os.environ.get("DB_PATH", "/data/bot.db").strip() or "/data/bot.db"
    path = Path(raw)
    if not path.is_absolute():
        path = base_dir / path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        fallback = base_dir / "data" / "bot.db"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback
    return path


class BotService:
    """Owns dependencies, schedules date-triggered jobs, handles shutdown."""

    def __init__(self, config: Config, db_path: Path, cache_dir: Path) -> None:
        self.config = config
        self.db_path = db_path
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timezone = pytz.timezone(config.timezone)
        self.provider = YFinanceProvider(timezone=config.timezone)
        self.storage = Storage(db_path)
        self.notifier = TelegramNotifier.from_env()
        self.sheets = SheetsClient.from_env(config.base_dir)
        self.calendar = HolidayCalendar.load(config.base_dir / "holidays.yaml")
        self.scheduler = BlockingScheduler(timezone=self.timezone)
        self.shutdown_event = threading.Event()
        self._started = False
        self._job_lock = threading.Lock()
        self.scheduler.add_listener(
            self._on_scheduler_event, EVENT_JOB_MISSED | EVENT_JOB_ERROR
        )

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._install_signal_handlers()
        LOGGER.info("Starting paper bot; DB=%s cache=%s", self.db_path, self.cache_dir)

        # Replay completed days before scheduling anything new.
        if not self.shutdown_event.is_set():
            try:
                run_repair(
                    config=self.config,
                    storage=self.storage,
                    provider=self.provider,
                    notifier=self.notifier,
                    sheets=self.sheets,
                    calendar=self.calendar,
                )
            except Exception:  # noqa: BLE001 - startup must still schedule jobs
                LOGGER.exception("Startup repair pass failed")

        if not self.shutdown_event.is_set():
            self.plan_days(horizon_days=8)
            self._send_startup_message()
            self.scheduler.add_job(
                self.plan_days,
                CronTrigger(
                    hour=0,
                    minute=5,
                    day_of_week="mon-sun",
                    timezone=self.timezone,
                ),
                id="planner",
                name="planner",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=1800,
            )
            self._started = True
            try:
                self.scheduler.start()
            except (KeyboardInterrupt, SystemExit):
                LOGGER.info("Scheduler interrupted")
            finally:
                self._started = False
                self.storage.close()
                LOGGER.info("Storage closed; shutdown complete")

    def _install_signal_handlers(self) -> None:
        def handler(signum: int, _frame: Any) -> None:
            if self.shutdown_event.is_set():
                return
            LOGGER.info("Received signal %s; finishing current job safely", signum)
            self.shutdown_event.set()
            if self._started:
                try:
                    self.scheduler.shutdown(wait=True)
                except Exception:  # noqa: BLE001
                    LOGGER.exception("Scheduler shutdown failed")

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):  # pragma: no cover - non-main thread
                LOGGER.warning("Could not install handler for %s", sig)

    def _interruptible_sleep(self, seconds: float) -> None:
        """Sleep in an event-aware way so SIGTERM never hangs for long."""
        self.shutdown_event.wait(max(0.0, float(seconds)))

    # ------------------------------------------------------------------ planning
    def plan_days(
        self,
        horizon_days: int = 8,
        now: Optional[pd.Timestamp | datetime] = None,
    ) -> None:
        """(Re)schedule today's and future date-triggered jobs.

        ``now`` is injectable so the misfire-window behaviour can be tested
        without waiting for a clock. In production it defaults to the current
        Asia/Kolkata time.
        """
        if self.shutdown_event.is_set():
            return
        if now is None:
            now = pd.Timestamp.now(tz=self.timezone)
        else:
            stamp = pd.Timestamp(now)
            now = stamp.tz_localize(self.timezone) if stamp.tzinfo is None else stamp.tz_convert(self.timezone)
        today = now.date()
        for offset in range(max(1, horizon_days)):
            day = today + timedelta(days=offset)
            if not is_trading_weekday(day, self.calendar):
                continue
            self._plan_one_day(day, now)

    def _plan_one_day(self, day: date, now: pd.Timestamp) -> None:
        close_dt = close_datetime(day, self.config, self.calendar)
        cache_dt = self._local_dt(day, self.config.cache_time_value)
        jobs = [
            (JOB_CACHE, cache_dt, partial(self._run_cache)),
            (JOB_SCAN, pd.Timestamp(job_a_datetime(day, self.config, self.calendar)), partial(self._run_scan)),
            (JOB_FINALIZE, pd.Timestamp(job_b_datetime(day, self.config, self.calendar)), partial(self._run_finalize)),
        ]
        for job_name, run_dt, func in jobs:
            job_id = f"{job_name}:{day.isoformat()}"
            if self.storage.get_run(day.isoformat(), job_name) is not None:
                continue
            grace = JOB_GRACE_SECONDS[job_name]
            if run_dt < now - timedelta(seconds=grace):
                self._mark_missed(
                    day,
                    job_name,
                    f"scheduled {run_dt.strftime('%H:%M')} IST exceeded "
                    f"misfire grace ({grace}s); no entry taken",
                )
                continue
            self.scheduler.add_job(
                func,
                DateTrigger(run_date=run_dt, timezone=self.timezone),
                id=job_id,
                name=job_id,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=grace,
            )

        heartbeat_dt = pd.Timestamp(close_dt) + timedelta(minutes=60)
        if heartbeat_dt >= now - timedelta(seconds=1800):
            self.scheduler.add_job(
                partial(self._heartbeat, day),
                DateTrigger(run_date=heartbeat_dt, timezone=self.timezone),
                id=f"HEARTBEAT:{day.isoformat()}",
                name=f"HEARTBEAT:{day.isoformat()}",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=1800,
            )

    def _local_dt(self, day: date, value: dt_time) -> pd.Timestamp:
        return pd.Timestamp(datetime.combine(day, value)).tz_localize(self.timezone)

    def _mark_missed(self, day: date, job: str, reason: str, duration: float = 0.0) -> None:
        day_s = day.isoformat()
        existing = self.storage.get_run(day_s, job)
        if existing is not None and existing.get("status") == "OK":
            return
        start_time = datetime.now().isoformat(timespec="seconds")
        errors = [reason]
        _write_run(
            self.storage,
            day=day_s,
            job=job,
            start_time=start_time,
            duration_seconds=duration,
            status="MISSED",
            errors=errors,
        )
        scan = _scan_row(
            day=day_s,
            job=job,
            start_time=start_time,
            duration_seconds=duration,
            status="MISSED",
            symbols_scanned=0,
            stale_count=0,
            signals_found=0,
            trades_entered=0,
            skipped=0,
            avg_staleness=None,
            max_staleness=None,
        )
        try:
            self.sheets.append_logs(
                [_event("ERROR", job, f"MISSED {day_s}: {reason}")]
            )
            self.sheets.upsert_scan(scan)
        except Exception:  # noqa: BLE001
            LOGGER.exception("Could not write missed-run diagnostics to Sheets")
        try:
            self.notifier.send_error(f"{job} MISSED {day_s}: {reason}")
        except Exception:  # noqa: BLE001
            LOGGER.exception("Could not send missed-run alert")
        LOGGER.error("%s MISSED %s: %s", job, day_s, reason)

    # ------------------------------------------------------------------- running
    def _run_cache(self) -> None:
        self._execute(JOB_CACHE, run_cache)

    def _run_scan(self) -> None:
        self._execute(JOB_SCAN, run_scan)

    def _run_finalize(self) -> None:
        self._execute(JOB_FINALIZE, run_finalize)

    def _execute(self, job_name: str, func: Any) -> None:
        if self.shutdown_event.is_set():
            LOGGER.info("%s skipped: shutdown in progress", job_name)
            return
        with self._job_lock:
            if self.shutdown_event.is_set():
                return
            LOGGER.info("%s starting", job_name)
            try:
                result = func(
                    config=self.config,
                    storage=self.storage,
                    provider=self.provider,
                    notifier=self.notifier,
                    sheets=self.sheets,
                    calendar=self.calendar,
                    cache_dir=self.cache_dir,
                    sleep=self._interruptible_sleep,
                )
                LOGGER.info(
                    "%s finished: status=%s signals=%s entered=%s",
                    job_name,
                    result.status,
                    result.signals_found,
                    result.trades_entered,
                )
            except Exception as exc:  # noqa: BLE001 - scheduler must keep running
                LOGGER.exception("%s crashed", job_name)
                try:
                    self.notifier.send_error(f"{job_name} crashed: {type(exc).__name__}")
                except Exception:  # noqa: BLE001
                    LOGGER.exception("Could not alert crash")

    def _heartbeat(self, day: date) -> None:
        if self.shutdown_event.is_set():
            return
        with self._job_lock:
            if not is_trading_weekday(day, self.calendar):
                return
            day_s = day.isoformat()
            scheduled = {JOB_CACHE, JOB_SCAN, JOB_FINALIZE}
            runs = [
                run
                for run in self.storage.get_runs()
                if run.get("date") == day_s
                and str(run.get("job")) in scheduled
                and run.get("status") != "MISSED"
            ]
            if not runs:
                self.notifier.send_error(
                    f"Heartbeat: no scheduled job has run today ({day_s}) by close+60m"
                )
                LOGGER.error("Heartbeat: no scheduled job ran on %s", day_s)

    def _on_scheduler_event(self, event: Any) -> None:
        job_id = str(getattr(event, "job_id", ""))
        if getattr(event, "code", None) == EVENT_JOB_MISSED:
            parts = job_id.split(":", 1)
            if len(parts) == 2 and parts[0] in JOB_GRACE_SECONDS:
                try:
                    day = date.fromisoformat(parts[1])
                except ValueError:
                    return
                self._mark_missed(
                    day,
                    parts[0],
                    "APScheduler reported a misfire beyond grace; no entry taken",
                )
        elif getattr(event, "code", None) == EVENT_JOB_ERROR:
            LOGGER.error("Scheduler job error: %s", getattr(event, "exception", None))

    def _send_startup_message(self) -> None:
        now = pd.Timestamp.now(tz=self.timezone)
        upcoming: list[tuple[pd.Timestamp, str]] = []
        for job in self.scheduler.get_jobs():
            next_run = getattr(job, "next_run_time", None)
            if next_run is not None and job.id != "planner":
                upcoming.append((pd.Timestamp(next_run), job.name))
        upcoming.sort(key=lambda item: item[0])
        lines = [
            "BOT STARTED (PAPER ONLY)",
            f"Time: {now.strftime('%Y-%m-%d %H:%M:%S %Z')}",
            f"DB: {self.db_path}",
            "Next scheduled runs:",
        ]
        if upcoming:
            for run_at, name in upcoming[:10]:
                lines.append(f"  {run_at.tz_convert(self.timezone).strftime('%Y-%m-%d %H:%M %Z')}  {name}")
        else:
            lines.append("  none in the next 8 days (weekend/holiday)")
        try:
            self.notifier.send("\n".join(lines))
        except Exception:  # noqa: BLE001 - startup must never be blocked by Telegram
            LOGGER.exception("Could not send startup message")


def main() -> int:
    load_environment(BASE_DIR)
    config = load_config(BASE_DIR / "config.yaml")
    db_path = _resolve_db_path(BASE_DIR)
    cache_dir = Path(
        os.environ.get("CACHE_DIR", str(db_path.parent / "history"))
    ).expanduser()
    if not cache_dir.is_absolute():
        cache_dir = BASE_DIR / cache_dir
    _configure_logging(
        db_path.parent / "bot.log", os.environ.get("LOG_LEVEL", "INFO")
    )
    service = BotService(config, db_path, cache_dir)
    try:
        service.start()
    except Exception:  # noqa: BLE001
        LOGGER.exception("Fatal scheduler error")
        try:
            service.storage.close()
        except Exception:  # noqa: BLE001
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
