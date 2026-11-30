from datetime import datetime, timedelta, timezone
import json

import pytest

from runtime_lock import runtime_lock
from service_supervisor import PAUSE_FILE, SUPERVISOR_LOCK
from service_watchdog import STATE_FILE, check_once, watchdog_status


START = datetime(2026, 11, 30, tzinfo=timezone.utc)


def check(tmp_path, minute=0, *, outcome=None, **kwargs):
    return check_once(tmp_path, now=START + timedelta(minutes=minute),
                      probe=lambda *args: outcome or (False, "connection_error"),
                      **kwargs)


def test_outage_is_debounced_and_requests_recovery_once_then_reports_health(tmp_path):
    requests = []
    callbacks = {"port_probe": lambda _: None, "launch": lambda: requests.append(1) or True}
    assert check(tmp_path, **callbacks)["status"] == "watching"
    failed = check(tmp_path, 1, **callbacks)
    assert failed["status"] == "recovering" and failed["notice"]["kind"] == "incident"
    assert check(tmp_path, 2, **callbacks)["notice"] is None
    assert check(tmp_path, 3, **callbacks)["notice"] is None
    escalated = check(tmp_path, 4, **callbacks)
    assert escalated["status"] == "action_required"
    assert escalated["notice"]["kind"] == "action_required"
    assert check(tmp_path, 5, **callbacks)["notice"] is None
    good = check(tmp_path, 6, outcome=(True, "ready"), **callbacks)
    assert good["status"] == "healthy" and good["notice"]["kind"] == "recovered"
    assert good["last_detected_at"] == START.isoformat()
    assert good["last_recovered_at"] == (START + timedelta(minutes=6)).isoformat()
    assert check(tmp_path, 7, outcome=(True, "ready"), **callbacks)["notice"] is None
    assert requests == [1]


@pytest.mark.parametrize("code,owner", [
    ("database_unavailable", None), ("frontend_unavailable", None),
    ("readiness_slow", None), ("connection_error", -1), ("connection_error", 412),
])
def test_dependencies_and_unknown_port_owner_never_trigger_a_start(tmp_path, code, owner):
    def forbidden():
        pytest.fail("must not start a service")

    args = {"outcome": (False, code), "port_probe": lambda _: owner, "launch": forbidden}
    check(tmp_path, **args)
    result = check(tmp_path, 1, **args)
    assert result["status"] == "action_required"
    assert result["code"] == ("occupied_port" if owner else code)


def test_pause_and_breaker_are_respected_across_checks(tmp_path):
    args = {"launch": lambda: pytest.fail("guarded"), "port_probe": lambda _: None}
    (tmp_path / PAUSE_FILE).write_text("{}")
    assert check(tmp_path, **args)["status"] == "paused"
    (tmp_path / PAUSE_FILE).unlink()
    (tmp_path / "backend-service-breaker.json").write_text("{}")
    assert check(tmp_path, 1, **args)["code"] == "restart_breaker"
    assert check(tmp_path, 2, **args)["notice"] is None


def test_existing_lock_waits_for_supervisor_without_starting_another(tmp_path):
    args = {"port_probe": lambda _: None, "launch": lambda: pytest.fail("existing supervisor")}
    with runtime_lock(tmp_path / SUPERVISOR_LOCK) as acquired:
        assert acquired
        check(tmp_path, **args)
        assert check(tmp_path, 1, **args)["code"] == "supervisor_active"
        assert check(tmp_path, 3, **args)["code"] == "supervisor_stalled"


def test_stale_planned_restart_prompts_user_and_keeps_marker(tmp_path):
    marker = tmp_path / "backend-service.restart"
    marker.write_text(json.dumps({"requested_at": START.isoformat()}))
    args = {"launch": lambda: pytest.fail("planned request")}
    assert check(tmp_path, **args)["notice"] is None
    result = check(tmp_path, 4, **args)
    assert result["code"] == "planned_restart_stalled" and result["notice"]
    assert marker.exists()


def test_dry_run_does_not_publish_or_start_and_freshness_is_explicit(tmp_path):
    assert watchdog_status(tmp_path, START)["status"] == "unconfigured"
    check(tmp_path, plan_only=True, launch=lambda: pytest.fail("dry run"))
    assert not list(tmp_path.iterdir())
    check(tmp_path, outcome=(True, "ready"))
    assert (tmp_path / STATE_FILE).exists()
    assert watchdog_status(tmp_path, START + timedelta(minutes=4))["status"] == "unavailable"


def test_application_incidents_reach_desktop_once_even_with_healthy_backend(tmp_path, monkeypatch):
    import operational_incidents

    issue = {"id": "id-1", "action": "manual"}
    feed = {"status": "monitoring", "active": [issue], "recent": []}
    monkeypatch.setattr(operational_incidents, "read_incidents", lambda *args, **kwargs: feed)
    args = {"outcome": (True, "ready"), "launch": lambda: pytest.fail("application data issue")}
    first = check(tmp_path, **args)
    assert first["status"] == "healthy" and first["notice"]["code"] == "application_incidents"
    assert check(tmp_path, 1, **args)["notice"] is None
    feed.update(status="unavailable", active=[])
    assert check(tmp_path, 2, **args)["notice"] is None
    feed.update(status="monitoring", active=[issue])
    assert check(tmp_path, 3, **args)["notice"] is None
    feed.update(active=[], recent=[{**issue, "recovered_at": START.isoformat()}])
    assert check(tmp_path, 4, **args)["notice"]["code"] == "application_recovered"
    assert check(tmp_path, 5, **args)["notice"] is None
