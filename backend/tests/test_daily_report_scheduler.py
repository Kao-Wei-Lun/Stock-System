import asyncio
from datetime import datetime, time, timedelta, timezone
import json
import os
from unittest.mock import AsyncMock

import pytest

import scheduler as scheduling
from operational_incidents import OperationalIncidentService, read_incidents
from scheduler import BackgroundScheduler, SchedulerDependencies, SchedulerSettings


JOB = "daily-stock-report"
BASE = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
DAY = "2026-12-24"


def make_scheduler(check=None):
    noop = AsyncMock()
    return BackgroundScheduler(
        settings=SchedulerSettings(
            startup_download_enabled=False, institutional_auto_sync_enabled=False,
            taiwan_chip_auto_sync_enabled=False, latest_data_sync_on_startup=False,
            alert_evaluator_enabled=False, market_intelligence_sync_enabled=False,
            market_intelligence_startup_sync=False, alert_poll_interval_seconds=3600,
            app_tz=timezone.utc, daily_latest_sync_time=time(23, 59),
        ),
        dependencies=SchedulerDependencies(
            startup_download_tickers=[], fetch_history_for_ticker=noop,
            sync_institutional_snapshot=noop, sync_taiwan_chip_snapshot=noop,
            sync_tracked_market_data=noop, fetch_and_store_quote_snapshot=noop,
            evaluate_active_alerts=noop, sync_market_intelligence_snapshot=noop,
            get_subscribed_tickers=lambda: [], broadcast_to_ticker=noop,
            daily_report_maintenance=check,
        ),
    )


@pytest.mark.anyio
async def test_daily_maintenance_starts_once_and_redacts_health(monkeypatch):
    reached = asyncio.Event()
    calls = []

    async def poll(callback, *, poll_interval_seconds, startup_delay_seconds, logger):
        calls.append((poll_interval_seconds, startup_delay_seconds))
        await callback()
        reached.set()
        await asyncio.Event().wait()

    class Worker:
        _health = {"recipients": ["private@example.invalid"]}

        async def check(self):
            return dict(status="retrying", date=DAY, attempts=2, source="backend",
                        reason="data_not_ready", next_attempt_at=BASE.isoformat(),
                        last_success_at=(BASE - timedelta(days=1)).isoformat(), alert=True,
                        stdout="private@example.invalid")

    monkeypatch.setattr(scheduling, "alert_evaluator_loop", poll)
    service = make_scheduler(Worker().check)
    try:
        service.start()
        service.start()
        await asyncio.wait_for(reached.wait(), timeout=2)
        assert calls == [(60, 45)]
        summary = service.health_summary()
        assert sum(task["name"] == JOB and task["state"] == "running" for task in summary["tasks"]) == 1
        assert summary["business_failed_count"] == 1
        job = summary["jobs"][JOB]
        assert job["consecutive_failures"] == 1 and job["last_error"] == "retrying"
        assert job["details"] == {"output": dict(
            status="retrying", date=DAY, attempts=2, source="backend", reason="data_not_ready",
            next_attempt_at=BASE.isoformat(), last_success_at=(BASE - timedelta(days=1)).isoformat(),
            alert=True,
        )}
        assert "private" not in json.dumps(summary)
    finally:
        await service.shutdown()
    assert service.task_count == 0


def summary(minute, status, alert=False, day=DAY):
    stamp = (BASE + timedelta(minutes=minute)).isoformat()
    job = dict(consecutive_failures=int(alert), last_failure_at=stamp if alert else None,
               last_success_at=None if alert else stamp,
               details={"output": dict(date=day, status=status, alert=alert)})
    return {"jobs": {JOB: job}}


@pytest.mark.anyio
async def test_report_incident_needs_same_date_delivery_and_escalates_once(tmp_path):
    path = tmp_path / "incidents.json"
    notify = AsyncMock()
    service = OperationalIncidentService(path, notify)
    now = BASE + timedelta(days=5)
    for status in ("idle", "disabled", "skipped_market_closed", "busy", "waiting_primary", "waiting_data"):
        await service.observe(summary(0, status), None, now=now)
    assert not notify.await_count
    for minute in (1, 1, 2):
        await service.observe(summary(minute, "retrying", True), None, now=now)
    assert notify.await_count == 1
    assert read_incidents(path, now=now)["active"][0]["action"] == "automatic"
    restarted = OperationalIncidentService(path, notify)
    await restarted.observe(summary(3, "missed", True), None, now=now)
    await restarted.observe(summary(4, "idle"), None, now=now)
    await restarted.observe(summary(5, "skipped_market_closed", day="2026-12-25"), None, now=now)
    await restarted.observe(summary(6, "sent", day="2026-12-28"), None, now=now)
    active, = read_incidents(path, now=now)["active"]
    assert active["action"] == "manual" and DAY in active["title"]
    await restarted.observe(summary(7, "sent"), None, now=now)
    assert not read_incidents(path, now=now)["active"]
    assert [call.args[0]["payload"]["phase"] for call in notify.await_args_list] == [
        "opened", "needs_attention", "recovered",
    ]


@pytest.mark.anyio
async def test_callback_failure_alerts_on_first_exception_without_echoing_secrets(tmp_path):
    scheduler = make_scheduler()
    worker = AsyncMock(side_effect=RuntimeError("private@example.invalid"))
    callback = scheduler._job_callback(JOB, worker)
    with pytest.raises(RuntimeError, match="^daily_report_callback_failed$"):
        await callback()
    summary = scheduler.health_summary()
    assert "private" not in json.dumps(summary)
    monitor = OperationalIncidentService(tmp_path / "state.json", AsyncMock())
    await monitor.observe(summary, None, now=datetime.now(timezone.utc))
    assert monitor.notify.await_count == 1
    assert "private" not in (tmp_path / "state.json").read_text(encoding="utf-8")
    worker.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await callback()
    assert scheduler.health_summary()["jobs"][JOB]["consecutive_failures"] == 1


@pytest.mark.anyio
@pytest.mark.parametrize("with_claim", [True, False])
async def test_unconfirmed_delivery_preserves_claim_grace_without_duplicate_alerts(tmp_path, with_claim):
    path = tmp_path / "incidents.json"
    directory = tmp_path / "deliveries"
    directory.mkdir()
    claim = directory / ("a" * 64 + ".json")
    notify = AsyncMock()
    monitor = OperationalIncidentService(path, notify, delivery_path=directory)

    def record(status, minute):
        if with_claim:
            claim.write_text(json.dumps({"key": claim.stem, "report_date": DAY, "status": status}))
            stamp = (BASE + timedelta(minutes=minute)).timestamp()
            os.utime(claim, (stamp, stamp))

    record("pending_or_unknown", 0)
    await monitor.observe(summary(1, "unknown_delivery", True), None, now=BASE + timedelta(minutes=1))
    assert notify.await_count == int(not with_claim)
    for minute in (10, 11):
        await monitor.observe(summary(minute, "unknown_delivery", True), None, now=BASE + timedelta(minutes=minute))
    assert notify.await_count == 1
    assert "SMTP" in notify.await_args.args[0]["message"]
    record("sent", 12)
    await monitor.observe(summary(12, "sent"), None, now=BASE + timedelta(minutes=12))
    assert not read_incidents(path, now=BASE + timedelta(minutes=12))["active"]
    assert notify.await_count == 2
