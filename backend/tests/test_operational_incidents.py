import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from operational_incidents import OperationalIncidentService, read_incidents
from operational_metrics import OperationalMetricsService
from repositories.notification import NotificationMixin
from scheduler import supervised_realtime_polling_loop


BASE = datetime(2026, 11, 30, 8, tzinfo=timezone.utc)


@pytest.mark.anyio
async def test_late_futures_writes_bot_and_backup_issues_need_distinct_quality_reads(tmp_path):
    path = tmp_path / 'status.json'
    monitor = OperationalIncidentService(path, AsyncMock())
    at = datetime(2026, 12, 21, 18, 50, tzinfo=timezone.utc)  # 02:50 Taipei

    async def observe(minute, status, trading=True):
        stamp = at + timedelta(minutes=minute)
        quality = {"generated_at": stamp.isoformat(), "components": {
            "futures_recorder": {"persisted_records": [
                {"is_stale": status == "warning", "market_is_open": trading}]},
            "backups": {"status": status}, "paper_bots": {"status": status}}}
        await monitor.observe({}, quality, now=stamp)
        return read_incidents(path, now=stamp)["active"]

    assert not await observe(0, "warning")
    assert not await observe(0, "warning")
    assert len(await observe(5, "warning")) == 3
    assert len(await observe(10, "healthy", trading=False)) == 3
    assert len(await observe(15, "healthy", trading=False)) == 1
    assert len(await observe(20, "healthy")) == 1
    assert not await observe(25, "healthy")


def now(minute):
    return BASE + timedelta(minutes=minute)


def scheduler(state="running", *, fresh_at=None, failure=False, empty=False):
    tasks = [
        dict(name="opportunity-market", persistent=True, state=state),
        dict(name="startup-download", persistent=False, state="completed"),
    ]
    jobs = {}
    if fresh_at is not None:
        jobs["opportunity-market"] = {"details": {"market": {
            "as_of": now(fresh_at).isoformat(),
            "status": "partial",
            "source_errors": [{"error_type": "do-not-copy-private-error"}] if failure else [],
        }}}
    return {"tasks": [] if empty else tasks, "jobs": jobs}


@pytest.mark.anyio
async def test_distinct_market_failures_and_recoveries_survive_restart(tmp_path):
    path = tmp_path / "incidents.json"
    notify = AsyncMock()
    monitor = OperationalIncidentService(path, notify)

    await monitor.observe(scheduler(fresh_at=1, failure=True), None, now=now(1))
    await monitor.observe(scheduler(fresh_at=1, failure=True), None, now=now(2))
    assert read_incidents(path, now=now(2))["active"] == []

    restarted = OperationalIncidentService(path, notify)
    await restarted.observe(scheduler(fresh_at=3, failure=True), None, now=now(3))
    episode = read_incidents(path, now=now(3))["active"][0]
    assert episode["first_seen_at"] == now(1).isoformat()
    assert episode["action"] == "automatic"
    assert notify.await_count == 1
    assert notify.await_args.args[0]["link_url"] == "/app/settings?tab=system"
    assert "do-not-copy-private-error" not in path.read_text(encoding="utf-8")

    await restarted.observe(scheduler(empty=True), None, now=now(4))
    await restarted.observe(scheduler(fresh_at=5), None, now=now(5))
    await restarted.observe(scheduler(fresh_at=4), None, now=now(6))  # Replayed cache.
    assert read_incidents(path, now=now(6))["active"][0]["id"] == episode["id"]
    await restarted.observe(scheduler(fresh_at=7), None, now=now(7))
    state = read_incidents(path, now=now(7))
    assert not state["active"] and state["recent"][0]["recovered_at"] == now(7).isoformat()
    assert len({call.args[0]["related_entity_id"] for call in notify.await_args_list}) == 2


@pytest.mark.anyio
async def test_dead_persistent_task_needs_attention_and_pending_notice_is_durable(tmp_path):
    path = tmp_path / "incidents.json"
    notify = AsyncMock(side_effect=[ConnectionError("secret-host"), None, None])
    monitor = OperationalIncidentService(path, notify)
    await monitor.observe(scheduler("failed"), None, now=now(1))
    state = read_incidents(path, now=now(1))
    assert len(state["active"]) == 1
    assert state["active"][0]["action"] == "manual"
    assert state["pending_notifications"] == 1
    assert "secret-host" not in path.read_text(encoding="utf-8")
    assert read_incidents(path, now=now(6))["status"] == "unavailable"

    restarted = OperationalIncidentService(path, notify)
    await restarted.observe(scheduler("failed"), None, now=now(7))
    assert notify.await_args_list[0].args[0] == notify.await_args_list[1].args[0]
    assert read_incidents(path, now=now(7))["pending_notifications"] == 0
    await restarted.observe(scheduler("running"), None, now=now(8))
    await restarted.observe(scheduler("running"), None, now=now(9))
    await restarted.observe(scheduler("running"), None, now=now(10))
    assert notify.await_count == 3
    assert len(read_incidents(path, now=now(10))["recent"]) == 1


@pytest.mark.anyio
async def test_real_jobs_wait_for_distinct_results_and_skip_no_work(tmp_path):
    path = tmp_path / "incidents.json"
    notify = AsyncMock()
    monitor = OperationalIncidentService(path, notify)
    summary = {"tasks": [{"name": "afterhours-report-preparation", "state": "running", "persistent": True}],
               "jobs": {"afterhours-report-preparation": {"consecutive_failures": 1,
                        "last_failure_at": now(1).isoformat()}}}
    await monitor.observe(summary, None, now=now(1))
    await monitor.observe(summary, None, now=now(2))
    assert not read_incidents(path, now=now(2))["active"]
    job = summary["jobs"]["afterhours-report-preparation"]
    job.update(consecutive_failures=2, last_failure_at=now(3).isoformat())
    await monitor.observe(summary, None, now=now(3))
    assert read_incidents(path, now=now(3))["active"][0]["action"] == "automatic"
    job.update(consecutive_failures=0, last_success_at=now(4).isoformat(), details={"output": {"status": "waiting"}})
    await monitor.observe(summary, None, now=now(4))
    assert read_incidents(path, now=now(4))["active"]
    job.update(last_success_at=now(5).isoformat(), details={"output": {"status": "ready"}})
    await monitor.observe(summary, None, now=now(5))
    assert not read_incidents(path, now=now(5))["active"]
    assert [call.args[0]["payload"]["phase"] for call in notify.await_args_list] == ["opened", "recovered"]


@pytest.mark.anyio
async def test_quote_persistence_needs_sustained_failures_and_new_completed_write_to_recover(tmp_path):
    path = tmp_path / "incidents.json"
    notify = AsyncMock()
    status = {"consecutive_failures": 2, "pending_retries": 1, "last_failure_at": now(1).isoformat()}
    monitor = OperationalIncidentService(path, notify, quote_persistence_status=lambda: status)
    await monitor.observe(scheduler(), None, now=now(1))
    assert not read_incidents(path, now=now(1))["active"]

    status.update(consecutive_failures=3, last_failure_at=now(2).isoformat(), last_error="private-host")
    await monitor.observe(scheduler(), None, now=now(2))
    episode = read_incidents(path, now=now(2))["active"][0]
    assert episode["title"] == "即時報價存檔失敗"
    assert episode["first_seen_at"] == now(2).isoformat()
    assert episode["action"] == "automatic"
    await monitor.observe(scheduler(), None, now=now(3))
    assert read_incidents(path, now=now(3))["active"] == [episode]

    status = {"consecutive_failures": 0, "pending_retries": 0}
    monitor = OperationalIncidentService(path, notify, quote_persistence_status=lambda: status)
    await monitor.observe(scheduler(), None, now=now(4))  # Reset counters without a write.
    status.update(last_success_at=now(1).isoformat())
    await monitor.observe(scheduler(), None, now=now(5))  # Older write result.
    status.update(last_success_at=now(6).isoformat(), pending_retries=1)
    await monitor.observe(scheduler(), None, now=now(6))  # A write while another retry is unresolved.
    assert read_incidents(path, now=now(6))["active"] == [episode]
    assert notify.await_count == 1

    status.update(last_success_at=now(7).isoformat(), pending_retries=0)
    await monitor.observe(scheduler(), None, now=now(7))
    state = read_incidents(path, now=now(7))
    assert not state["active"] and state["recent"][0]["recovered_at"] == now(7).isoformat()
    assert [call.args[0]["payload"]["phase"] for call in notify.await_args_list] == ["opened", "recovered"]

    monitor = OperationalIncidentService(path, notify, quote_persistence_status=lambda: status)
    status.update(consecutive_failures=7, pending_retries=1, last_failure_at=now(2).isoformat())
    await monitor.observe(scheduler(), None, now=now(8))  # Restored old error cache.
    assert not read_incidents(path, now=now(8))["active"]
    assert notify.await_count == 2
    assert "private-host" not in path.read_text(encoding="utf-8")

    status.update(last_failure_at=now(9).isoformat())
    await monitor.observe(scheduler(), None, now=now(9))
    assert read_incidents(path, now=now(9))["active"][0]["id"] != episode["id"]
    assert notify.await_count == 3


@pytest.mark.anyio
async def test_unavailable_quote_persistence_status_does_not_mask_other_incidents(tmp_path, caplog):
    path = tmp_path / "incidents.json"
    notify = AsyncMock()

    def unavailable_status():
        raise RuntimeError("private-host")

    monitor = OperationalIncidentService(path, notify, quote_persistence_status=unavailable_status)
    await monitor.observe(scheduler("failed"), None, now=now(1))
    assert len(read_incidents(path, now=now(1))["active"]) == 1
    assert notify.await_count == 1
    assert "Quote persistence status unavailable: RuntimeError" in caplog.text
    assert "private-host" not in caplog.text


@pytest.mark.anyio
async def test_metrics_feed_only_fresh_quality_checks_to_incidents():
    sample = {"components": {"database": {"status": "error"}}}
    quality_service = SimpleNamespace(build_snapshot=AsyncMock(return_value=sample))
    monitor = SimpleNamespace(observe=AsyncMock())
    overview = scheduler()
    metrics = OperationalMetricsService(SimpleNamespace(record=lambda _: None),
                                        scheduler=SimpleNamespace(health_summary=lambda: overview),
                                        data_quality_service=quality_service, incident_service=monitor)
    await metrics.collect_once(now=now(0))
    await metrics.collect_once(now=now(1))
    await metrics.collect_once(now=now(5))
    assert [call.args for call in monitor.observe.await_args_list] == [(overview, sample), (overview, None), (overview, sample)]


@pytest.mark.anyio
async def test_notification_retry_uses_one_idempotent_insert():
    repo = NotificationMixin()
    repo._execute = AsyncMock()
    event = {"category": "system", "title": "健康異常", "message": "資料源未就緒",
             "related_entity_type": "operational_incident", "related_entity_id": 12345}
    await repo.create_operational_notification(event)
    sql, params = repo._execute.await_args.args
    assert "WHERE NOT EXISTS" in sql
    assert params[5:7] == params[-2:] == ("operational_incident", 12345)


@pytest.mark.anyio
async def test_realtime_read_poller_retries_twice_then_fails_and_stops(tmp_path):
    failures = AsyncMock(side_effect=ConnectionError("unavailable"))
    sleep = AsyncMock()
    changes = []
    with pytest.raises(ConnectionError):
        await supervised_realtime_polling_loop(
            failures, lambda **values: changes.append(values), logger=logging.getLogger(__name__),
            sleep=sleep, clock=lambda: 0,
        )
    assert failures.await_count == 3
    assert [call.args for call in sleep.await_args_list] == [(60,), (60,)]
    assert [state["auto_restart_count"] for state in changes] == [1, 2]

    notify = AsyncMock()
    path = tmp_path / "incidents.json"
    monitor = OperationalIncidentService(path, notify)
    def quote(state):
        return {"tasks": [{"name": "realtime-polling", "state": state, "persistent": True}]}
    await monitor.observe(quote("retrying"), None, now=now(1))
    assert read_incidents(path, now=now(1))["active"][0]["action"] == "automatic"
    await monitor.observe(quote("failed"), None, now=now(2))
    await monitor.observe(quote("failed"), None, now=now(3))
    assert read_incidents(path, now=now(3))["active"][0]["action"] == "manual"
    assert [call.args[0]["payload"]["phase"] for call in notify.await_args_list] == ["opened", "needs_attention"]


@pytest.mark.anyio
async def test_shutting_down_the_quote_poller_cancels_pending_restart():
    entered = asyncio.Event()
    failures = AsyncMock(side_effect=ConnectionError("unavailable"))
    states = []

    async def pending(seconds):
        assert seconds == 60
        entered.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(supervised_realtime_polling_loop(
        failures, lambda **values: states.append(values), logger=logging.getLogger(__name__),
        sleep=pending,
    ))
    await asyncio.wait_for(entered.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert failures.await_count == 1
    assert [state["state"] for state in states] == ["retrying"]


@pytest.mark.anyio
async def test_only_durable_same_day_delivery_uncertainty_opens_incident(tmp_path):
    record_path = tmp_path / "deliveries"
    record_path.mkdir()
    incident_path = tmp_path / "incidents.json"
    notify = AsyncMock()
    monitor = OperationalIncidentService(incident_path, notify, delivery_path=record_path)
    await monitor.observe(scheduler(), None, now=now(0))
    assert not read_incidents(incident_path, now=now(0))["active"]

    def save(key, stamp, day, status):
        path = record_path / f"{key}.json"
        path.write_text(json.dumps({"key": key, "status": status, "report_date": day}), encoding="utf-8")
        os.utime(path, (stamp.timestamp(), stamp.timestamp()))

    save("a" * 64, now(-1440), "2026-11-29", "pending_or_unknown")
    save("b" * 64, now(1), "2026-11-30", "pending_or_unknown")
    await monitor.observe(scheduler(), None, now=now(10))
    assert not read_incidents(incident_path, now=now(10))["active"]
    await monitor.observe(scheduler(), None, now=now(11))
    active = read_incidents(incident_path, now=now(11))["active"]
    assert len(active) == 1 and active[0]["action"] == "manual"
    assert "SMTP" in active[0]["action_detail"]

    save("c" * 64, now(12), "2026-11-30", "sent")
    await monitor.observe(scheduler(), None, now=now(12))
    assert read_incidents(incident_path, now=now(12))["active"]
    save("b" * 64, now(13), "2026-11-30", "sent")
    await monitor.observe(scheduler(), None, now=now(13))
    assert not read_incidents(incident_path, now=now(13))["active"]
    assert [call.args[0]["payload"]["phase"] for call in notify.await_args_list] == ["opened", "recovered"]
