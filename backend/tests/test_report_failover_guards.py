"""No network. Reproduce overlap and SMTP uncertainty in a temporary log root."""
from unittest.mock import Mock

import pytest

import email_delivery
from report_delivery_state import (ReportBusy, claim_delivery, delivery_status, mark_sent,
                                   report_run_guard)
from routers import reports
from test_report_email_api import _client, _complete_report

DAY = "2026-12-24"
TO = ["report@example.com"]


def test_day_lock_is_shared_between_jobs_and_released_on_interruption(tmp_path):
    with pytest.raises(InterruptedError):
        with report_run_guard(tmp_path, DAY):
            with pytest.raises(ReportBusy):
                with report_run_guard(tmp_path, DAY):
                    pytest.fail("cannot overlap primary and fallback")
            with report_run_guard(tmp_path, "2026-12-23"):
                raise InterruptedError
    with report_run_guard(tmp_path, DAY):
        assert delivery_status(tmp_path, DAY, TO) == "absent"


def test_delivery_status_normalizes_scope_and_blocks_uncertain_claims(tmp_path):
    with report_run_guard(tmp_path, DAY):
        path = claim_delivery(tmp_path, report_date=DAY, recipients=TO, markdown="report", html="html")
    assert delivery_status(tmp_path, DAY, TO) == "unknown"
    mark_sent(path)
    assert delivery_status(tmp_path, DAY, ["REPORT@EXAMPLE.COM", *TO]) == "sent"
    assert delivery_status(tmp_path, DAY, ["changed@example.com"]) == "unknown"
    assert delivery_status(tmp_path, "2026-12-23", TO) == "absent"
    path.write_bytes(b"{")
    assert delivery_status(tmp_path, DAY, TO) == "unknown"


def test_legacy_sends_never_trigger_fallback(tmp_path):
    path = claim_delivery(tmp_path / "cli", report_date=DAY, recipients=TO, markdown="v1", html="v1")
    mark_sent(path)
    assert delivery_status(tmp_path, DAY, TO) == "unknown"


@pytest.mark.parametrize("exception,expected,requests", [
    (email_delivery.DeliveryUncertainError, "unknown", 1),
    (TimeoutError, "unknown", 1),
    (email_delivery.DeliveryNotStartedError, "absent", 2),
])
def test_api_retry_allowed_only_for_proven_pre_handoff_failure(tmp_path, monkeypatch,
                                                               exception, expected, requests):
    monkeypatch.setattr(reports, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("REPORT_EMAIL_API_TOKEN", "test")
    monkeypatch.setenv("REPORT_EMAIL_ALLOWED_TO", TO[0])
    logs = tmp_path / "log"
    logs.mkdir()
    (logs / f"ai_daily_tw_report_{DAY}.md").write_text(_complete_report(DAY), encoding="utf8")
    (logs / f"ai_daily_tw_report_{DAY}.html").write_text("<p>report</p>", encoding="utf8")
    send = Mock(side_effect=exception("mock failure"))
    monkeypatch.setattr(email_delivery, "send_email", send)
    with _client() as client:
        for i in range(2):
            response = client.post("/api/reports/daily-tw/email", headers={"X-Report-Email-Token": "test"},
                                   json={"to": TO, "report_date": DAY})
            assert response.status_code == (409 if i and requests == 1 else 502)
    assert send.call_count == requests
    claims = logs / "report_deliveries"
    assert delivery_status(claims, DAY, TO) == expected
    assert len(list((claims / "not_sent").glob("*.json"))) == (2 if requests == 2 else 0)


def test_pre_handoff_failure_classification(monkeypatch):
    monkeypatch.setattr(email_delivery, "smtp_attempts", lambda cfg: [cfg])
    monkeypatch.setattr(email_delivery, "socket_probe", lambda *args: "mock")
    monkeypatch.setattr(email_delivery.smtplib, "SMTP", Mock(side_effect=ConnectionRefusedError))
    with pytest.raises(email_delivery.DeliveryNotStartedError):
        email_delivery.send_prebuilt_message(None, dict(host="test", port=25, username="test",
                                                         password="test", ssl=False, starttls=False))
