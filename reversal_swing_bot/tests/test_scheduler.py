"""Railway scheduler tests: misfire windows, heartbeat and DB path."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from reversal_swing_bot.main import (
    JOB_GRACE_SECONDS,
    BotService,
    _resolve_db_path,
)

from conftest import FakeNotifier, FakeSheets, india_time


@pytest.fixture
def service_factory(make_config, tmp_path):
    created: list[BotService] = []
    counter = {"n": 0}

    def factory(symbols=("AAA.NS",)) -> BotService:
        counter["n"] += 1
        cfg = make_config(symbols)
        service = BotService(
            cfg,
            tmp_path / f"bot{counter['n']}.db",
            tmp_path / f"hist{counter['n']}",
        )
        service.notifier = FakeNotifier()
        service.sheets = FakeSheets()
        created.append(service)
        return service

    yield factory
    for service in created:
        try:
            service.storage.close()
        except Exception:  # pragma: no cover - best-effort cleanup
            pass


def test_misfire_grace_values():
    assert JOB_GRACE_SECONDS == {"CACHE": 1800, "SCAN": 120, "FINALIZE": 1800}


def test_resolve_db_path_honours_environment(monkeypatch, tmp_path, make_config):
    target = tmp_path / "nested" / "custom.db"
    monkeypatch.setenv("DB_PATH", str(target))
    service = _resolve_db_path(make_config())
    assert service == target
    assert target.parent.exists()


def test_planner_schedules_job_a_inside_its_window(service_factory):
    service = service_factory()
    now = india_time("2026-12-10", "15:21")
    service.plan_days(now=now)
    assert service.scheduler.get_job("SCAN:2026-12-10") is not None
    assert service.storage.get_run("2026-12-10", "SCAN") is None
    assert service.storage.get_run("2026-12-10", "FINALIZE") is None


def test_planner_marks_job_a_missed_outside_its_window(service_factory):
    service = service_factory()
    now = india_time("2026-12-10", "15:23")
    service.plan_days(now=now)
    assert service.scheduler.get_job("SCAN:2026-12-10") is None
    run = service.storage.get_run("2026-12-10", "SCAN")
    assert run is not None
    assert run["status"] == "MISSED"
    assert service.notifier.errors


def test_mark_missed_never_overwrites_a_successful_run(service_factory):
    service = service_factory()
    day = date(2026, 12, 10)
    service.storage.upsert_run(
        {
            "date": day.isoformat(),
            "job": "SCAN",
            "start_time": "2026-12-10T15:20:00",
            "duration_seconds": 1.0,
            "status": "OK",
            "symbols_scanned": 99,
            "stale_count": 0,
            "signals_found": 1,
            "trades_entered": 1,
            "errors": "",
        }
    )
    service._mark_missed(day, "SCAN", "too late")
    assert service.storage.get_run(day.isoformat(), "SCAN")["status"] == "OK"


def test_heartbeat_alerts_when_no_scheduled_job_ran(service_factory):
    service = service_factory()
    day = date(2026, 12, 10)
    service._heartbeat(day)
    assert len(service.notifier.errors) == 1

    service.storage.upsert_run(
        {
            "date": day.isoformat(),
            "job": "CACHE",
            "start_time": "2026-12-10T15:00:00",
            "duration_seconds": 2.0,
            "status": "OK",
            "symbols_scanned": 99,
            "stale_count": 0,
            "signals_found": 0,
            "trades_entered": 0,
            "errors": "",
        }
    )
    service._heartbeat(day)
    assert len(service.notifier.errors) == 1


def test_heartbeat_alerts_when_every_job_was_marked_missed(service_factory):
    service = service_factory()
    day = date(2026, 12, 10)
    for job in ("CACHE", "SCAN", "FINALIZE"):
        service.storage.upsert_run(
            {
                "date": day.isoformat(),
                "job": job,
                "start_time": "2026-12-10T15:00:00",
                "duration_seconds": 0.0,
                "status": "MISSED",
                "symbols_scanned": 0,
                "stale_count": 0,
                "signals_found": 0,
                "trades_entered": 0,
                "errors": "late",
            }
        )
    service._heartbeat(day)
    assert len(service.notifier.errors) == 1


def test_planner_stops_when_shutdown_is_requested(service_factory):
    service = service_factory()
    service.shutdown_event.set()
    service.plan_days(now=india_time("2026-12-10", "15:00"))
    assert service.scheduler.get_jobs() == []


def test_startup_message_lists_next_runs(service_factory):
    service = service_factory()
    service.plan_days(now=india_time("2026-12-10", "15:00"))
    service._send_startup_message()
    assert service.notifier.messages
    message = service.notifier.messages[-1]
    assert "BOT STARTED" in message
    assert "Next scheduled runs" in message
