"""Schedule and delivery reconciliation tests, with no real API or SMTP connection."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import AsyncMock, Mock

import pytest

import daily_report_maintenance as jobs
from report_delivery_state import archive_before_handoff_failure, claim_delivery, mark_sent, report_run_guard

pytestmark = pytest.mark.anyio
DAY = "2026-12-24"
TO = "stock@example.invalid"


def at(clock, day=DAY):
    return datetime.fromisoformat(f"{day}T{clock}:00+08:00")


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setenv("DAILY_REPORT_EMAIL_TO", TO)
    worker = jobs.DailyReportMaintenance(tmp_path, clock=lambda: worker.now)
    worker.now = at("19:50")
    worker._ready = AsyncMock(return_value=True)
    worker._launch = AsyncMock(return_value=2)
    return worker


def send(job, *, complete=True, backup=False):
    md = "後端備援" if backup else "已核對日報"
    html = "<p>report</p>"
    claim = claim_delivery(job.claims, report_date=DAY, recipients=[TO], markdown=md, html=html)
    if complete:
        for ext, body in (("md", md), ("html", html), ("eml", "test email")):
            (job.log / f"ai_daily_tw_report_{DAY}.{ext}").write_text(body, encoding="utf8")
        mark_sent(claim)
    return claim


@pytest.mark.parametrize("day,clock,expected", [
    (DAY, "19:29", "idle"), (DAY, "19:30", "waiting_primary"),
    (DAY, "19:49", "waiting_primary"), (DAY, "22:45", "missed"),
    ("2026-12-25", "19:55", "skipped_market_closed"),
    ("2026-12-26", "19:55", "skipped_market_closed"),
    ("2098-12-22", "20:00", "configuration_error"),
    ("2026-12-25", "00:02", "idle"),
])
async def test_window_and_calendar(job, day, clock, expected):
    job.now = at(clock, day)
    status = await job.tick()
    assert status["status"] == expected
    assert status["alert"] == (expected in {"missed", "configuration_error"})
    job._launch.assert_not_awaited()


async def test_primary_does_not_compete_or_resend(job):
    job.now = at("19:30")
    await job.tick()
    job.now = at("20:00")
    with report_run_guard(job.claims, DAY):
        assert (await job.tick())["status"] == "busy"
    import os
    snapshot = job.log / f"report_snapshot_{DAY}.json"
    snapshot.write_text("{}", encoding="utf8")
    stamp = at("19:59").timestamp()
    os.utime(snapshot, (stamp, stamp))
    assert (await job.tick())["next_attempt_at"] == at("20:09").isoformat()
    claim = send(job)
    status = await job.tick()
    assert status["status"] == "sent" and status["source"] == "primary"
    job.now = at("22:40")
    with report_run_guard(job.claims, DAY):
        assert (await job.tick())["status"] == "busy"
    claim.unlink()
    assert (await job.tick())["status"] == "unknown_delivery"
    job._launch.assert_not_awaited()


@pytest.mark.parametrize("result", [0, 3, 1, TimeoutError()])
async def test_lost_response_or_interruption_reconciles_with_sent_claim(job, result):
    async def worker(day):
        assert day == DAY
        send(job, backup=True)
        if isinstance(result, Exception):
            raise result
        return result
    job._launch.side_effect = worker
    status = await job.tick()
    assert status["status"] == "sent" and status["source"] == "backend"
    assert status["attempts"] == 1 and not status["alert"]
    assert await job.tick() == status
    job._launch.assert_awaited_once_with(DAY)


async def test_receipt_requires_matching_archive_but_never_resends(job):
    send(job)
    (job.log / f"ai_daily_tw_report_{DAY}.html").write_text("tampered")
    status = await job.tick()
    assert status["alert"] and status["reason"] == "sent_archive_mismatch"
    job._launch.assert_not_awaited()


@pytest.mark.parametrize("result", [0, 3, "pending", "corrupt"])
async def test_unknown_outcomes_never_retried_even_on_restart(job, result):
    if result in ("pending", "corrupt"):
        claim = send(job, complete=False)
        if result == "corrupt":
            claim.write_text("{")
    else:
        job._launch.return_value = result
    status = await job.tick()
    assert status["status"] == "unknown_delivery" and status["alert"]
    restarted = jobs.DailyReportMaintenance(job.root, clock=lambda: at("22:00"))
    restarted._launch = AsyncMock()
    assert (await restarted.tick())["status"] == "unknown_delivery"
    restarted._launch.assert_not_awaited()


async def test_data_waits_then_recovers_with_no_threshold_relaxation(job):
    for i in range(4):
        status = await job.tick()
        assert status["status"] == "waiting_data" and status["attempts"] == i + 1
        assert status["alert"] == (i >= 2)
        job.now += timedelta(minutes=4)
        assert await job.tick() == status
        job.now += timedelta(minutes=1)
    job._launch.side_effect = lambda _: send(job, backup=True) and 0
    assert (await job.tick())["status"] == "sent"


@pytest.mark.parametrize("confirmed", [True, False])
async def test_only_a_matching_late_smtp_failure_permits_retry(job, confirmed):
    # An unrelated failed handoff must not excuse loss of the current ledger.
    archive_before_handoff_failure(send(job, complete=False))
    def timeout(day):
        job.pending = send(job, complete=False)
        raise TimeoutError()
    job._launch.side_effect = timeout
    assert (await job.tick())["status"] == "unknown_delivery"
    if confirmed:
        archive_before_handoff_failure(job.pending)
    else:
        job.pending.unlink()
    restarted = jobs.DailyReportMaintenance(job.root, clock=job.clock)
    restarted._ready = job._ready
    restarted._launch = AsyncMock(side_effect=lambda day: send(job, backup=True) and 0)
    status = await restarted.tick()
    assert status["reason"] == ("smtp_not_sent" if confirmed else "ledger_missing")
    restarted._launch.assert_not_awaited()
    job.now += timedelta(minutes=5)
    result = await restarted.tick()
    assert result["status"] == ("sent" if confirmed else "unknown_delivery")
    assert restarted._launch.await_count == int(confirmed)
    assert result["failures"] == 1


async def test_worker_failures_are_bounded_across_restarts(job):
    for i in range(4):
        runner = jobs.DailyReportMaintenance(job.root, clock=job.clock)
        runner._ready = job._ready
        runner._launch = job._launch
        job._launch.side_effect = [OSError("private material"), TimeoutError(), None, None][i]
        job._launch.return_value = 1
        result = await runner.tick()
        assert result["attempts"] == min(i + 1, 3)
        job.now += timedelta(minutes=6)
    assert result["status"] == "failed" and result["alert"]
    assert job._launch.await_count == 3
    record = (job.state_dir / f"{DAY}.json").read_text(encoding="utf8")
    assert TO not in record and "private material" not in record


async def test_busy_and_degraded_backend_are_not_failed_sends(job):
    job._ready.return_value = False
    assert (await job.tick())["reason"] == "backend_not_ready"
    job._launch.assert_not_awaited()
    job.now += timedelta(minutes=5)
    job._ready.return_value = True
    job._launch.return_value = 75
    assert (await job.tick())["status"] == "busy"
    assert json.loads((job.state_dir / f"{DAY}.json").read_bytes())["failures"] == 0


async def test_no_launch_after_rollover_while_checking_readiness(job):
    async def midnight():
        job.now = at("00:01", "2026-12-25")
        return True
    job._ready.side_effect = midnight
    assert (await job.tick())["status"] == "missed"
    job._launch.assert_not_awaited()


async def test_invalid_configuration_and_corrupt_state_do_not_send(job, monkeypatch):
    monkeypatch.delenv("DAILY_REPORT_EMAIL_TO")
    assert (await job.tick())["status"] == "configuration_error"
    monkeypatch.setenv("DAILY_REPORT_EMAIL_TO", TO)
    job.state_dir.mkdir(parents=True, exist_ok=True)
    (job.state_dir / f"{DAY}.json").write_text("[]")
    assert (await job.tick())["reason"] == "invalid_state"
    job._launch.assert_not_awaited()


async def test_local_worker_pins_date_api_and_recipient_scope_in_environment(job, monkeypatch):
    worker = jobs.DailyReportMaintenance(job.root)
    proc = Mock(returncode=0)
    proc.poll.return_value = 0
    launch = Mock(return_value=proc)
    monkeypatch.setattr(jobs.subprocess, "Popen", launch)
    monkeypatch.setenv("DAILY_REPORT_BACKEND_EMAIL_URL", "https://invalid.example/")
    assert await worker._launch(DAY) == 0
    args, kwargs = launch.call_args
    assert "--scheduled-fallback" in args[0] and DAY in args[0] and TO not in str(args)
    assert kwargs["env"]["DAILY_REPORT_BACKEND_EMAIL_URL"] == "http://127.0.0.1:8001/api/reports/daily-tw/email"
    assert kwargs["stdout"] == jobs.subprocess.DEVNULL and kwargs["stderr"] == jobs.subprocess.DEVNULL


@pytest.mark.parametrize("degraded,failed,expected", [(False, 0, True), (True, 0, False), (False, 1, False)])
async def test_readiness_ignores_own_business_alert_but_not_failed_tasks(job, monkeypatch, degraded, failed, expected):
    def serve(request):
        if request.url.path == "/api/ready":
            return jobs.httpx.Response(200, json={"ready": True, "degraded": degraded})
        assert request.url.path == "/api/scheduler/health"
        return jobs.httpx.Response(200, json={"running": True, "active_count": 32,
            "failed_count": failed, "unexpected_stopped_count": 0, "business_failed_count": 1})
    client = jobs.httpx.AsyncClient
    monkeypatch.setattr(jobs.httpx, "AsyncClient",
                        lambda **kw: client(transport=jobs.httpx.MockTransport(serve), **kw))
    assert await jobs.DailyReportMaintenance(job.root)._ready() is expected


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows entry point")
def test_legacy_what_if_uses_project_venv_and_no_recipient_arguments(tmp_path):
    entry = "run_daily_tw_report_email.ps1"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(Path(__file__).resolve().parents[2] / "scripts" / entry, scripts / entry)
    output = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                             str(scripts / entry), "-WhatIf"], cwd=tmp_path, check=True, timeout=20,
                            capture_output=True).stdout
    assert b"WhatIf OK" in output and b"venv\\Scripts\\python.exe" in output
    assert b"--min-stock-kline-ready-pct 99" in output and b"--to " not in output and b"@" not in output
