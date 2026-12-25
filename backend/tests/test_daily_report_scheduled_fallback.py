"""Offline report pipeline tests. No SDK, production log, credentials or SMTP."""
from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from scripts import send_daily_tw_report_email as cli
from report_delivery_state import claim_delivery, mark_sent, report_run_guard

DAY = "2026-10-02"
NOW = datetime.fromisoformat(DAY + "T19:55:00+08:00")
TO = "paper@example.invalid"


def blocked(*args, **kwargs):
    pytest.fail("Forbidden network, SMTP or AI call in offline fallback")


@pytest.fixture
def run(tmp_path, monkeypatch):
    log = tmp_path / "log"
    log.mkdir()
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(cli, "_load_dotenv", lambda _: None)
    monkeypatch.setenv("DAILY_REPORT_EMAIL_TO", TO)
    monkeypatch.setenv("DAILY_REPORT_AI_ANALYSIS_ENABLED", "true")
    monkeypatch.setenv("AFTERHOURS_REPORT_ENABLED", "true")
    monkeypatch.setenv("DAILY_REPORT_MIN_STOCK_KLINE_READY_PCT", "80")
    monkeypatch.setattr(cli, "_now_tw", lambda: NOW)
    monkeypatch.setattr(cli, "check_api", lambda _: SimpleNamespace(ok=True))
    monkeypatch.setattr(cli, "urlopen", blocked)
    monkeypatch.setattr(cli, "_send_with_smtp", blocked)
    monkeypatch.setattr(cli, "_smtp_config", blocked)
    engine = sys.modules[cli.build_report.__module__]
    monkeypatch.setattr(engine, "_report_log_dir", lambda: log)
    monkeypatch.setattr(engine, "_market_news_records", lambda *a, **kw: [])
    monkeypatch.setattr(engine, "_http_json", lambda *a, **kw: {})
    monkeypatch.setattr(engine, "_read_codex_automation_analysis", blocked)
    monkeypatch.setattr(engine, "_call_openai_for_codex_analysis", blocked)
    monkeypatch.setattr(engine, "fetch_report_context", lambda *a, **kw: {
        "schema_version": "afterhours_research_context_v1",
        "data_revision": "fixture",
        "facts": [{"evidence_id": "stock-evidence", "text": "測試收盤事實"}],
    })
    ready = cli.DataReadiness(True, False, DAY, NOW.isoformat(), True, 0, 0,
                              None, DAY, DAY, 100, 100, 100)
    check = Mock(return_value=ready)
    send = Mock(return_value={"status": "sent"})
    monkeypatch.setattr(cli, "check_data_readiness", check)
    backend_api = cli._send_via_backend_email_api
    monkeypatch.setattr(cli, "_send_via_backend_email_api", send)

    def execute(*flags, day=DAY, mode="--scheduled-fallback"):
        monkeypatch.setattr(sys, "argv", ["daily", "--date", day, mode, *flags])
        return cli.main()

    return SimpleNamespace(log=log, check=check, ready=ready, send=send, execute=execute, backend_api=backend_api)


@pytest.mark.anyio
async def test_takeover_through_report_api_and_late_primary(run, monkeypatch):
    """Drive the scheduler, CLI, API, MIME builder and ledger together, entirely offline."""
    import io
    from unittest.mock import AsyncMock
    import email_delivery
    from daily_report_maintenance import DailyReportMaintenance
    from routers import reports
    from test_report_email_api import _client

    monkeypatch.setattr(reports, "PROJECT_ROOT", run.log.parent)
    monkeypatch.setattr(cli, "_send_via_backend_email_api", run.backend_api)
    monkeypatch.setenv("REPORT_EMAIL_API_TOKEN", "offline")
    monkeypatch.setenv("REPORT_EMAIL_ALLOWED_TO", TO)
    monkeypatch.setattr(email_delivery, "load_smtp_config", lambda: {"sender": TO})
    smtp = Mock(return_value=email_delivery.SmtpSendResult("localhost", 25, False, False))
    monkeypatch.setattr(email_delivery, "send_prebuilt_message", smtp)

    def local_post(request, timeout):
        with _client() as client:
            response = client.post("/api/reports/daily-tw/email", content=request.data,
                                   headers=dict(request.header_items()))
            assert response.status_code == 200
            return io.BytesIO(response.content)

    monkeypatch.setattr(cli, "urlopen", local_post)
    monitor = DailyReportMaintenance(run.log.parent, clock=lambda: NOW)
    monitor._ready = AsyncMock(return_value=True)
    monitor._launch = AsyncMock(side_effect=lambda day: run.execute(day=day))
    result = await monitor.tick()
    assert result["status"] == "sent" and result["source"] == "backend"
    assert run.execute(mode="--context-only") == 0
    assert run.execute(mode="--require-snapshot") == 0
    assert await monitor.tick() == result
    monitor._launch.assert_awaited_once_with(DAY)
    smtp.assert_called_once()
    run.check.assert_called_once()
    saved = (run.log / f"ai_daily_tw_report_{DAY}.eml").read_bytes()
    assert bytes(smtp.call_args.args[0]) == saved


def test_fresh_stock_only_fixed_facts_brief_full_and_signal_archive(run):
    analysis = cli._codex_analysis_path(DAY)
    analysis.write_text("stale text must not appear", encoding="utf-8")
    cli._context_preview_path(DAY).write_text("old preview", encoding="utf-8")
    assert run.execute("--skip-data-ready-wait", "--send-mode", "direct", "--dry-run") == 0
    run.send.assert_not_called()
    run.check.assert_called_once()
    assert run.check.call_args.kwargs["min_stock_kline_ready_pct"] == 99
    assert analysis.read_text(encoding="utf-8") == "stale text must not appear"
    frozen = cli._read_verified_snapshot(DAY)
    assert frozen["report_mode"] == "backend_fallback"
    assert frozen["snapshot_id"] == cli.snapshot_id(frozen)
    assert (run.log / f"signals_{DAY}.json").exists()
    assert json.loads((run.log / f"report_readiness_{DAY}.json").read_bytes())["ready"]
    base = run.log / f"ai_daily_tw_report_{DAY}"
    md = base.with_suffix(".md").read_text(encoding="utf-8")
    assert "測試收盤事實" in md and "stock-evidence" in md
    assert "Codex 自動化分析" not in md and "stale text" not in md
    assert "風險提醒" in md and "期貨" not in md and "模擬交易" not in md
    message = BytesParser(policy=policy.default).parsebytes(base.with_suffix(".eml").read_bytes())
    assert "後端備援" in message["Subject"]
    for kind in ("plain", "html"):
        brief = message.get_body(preferencelist=(kind,)).get_content()
        assert "後端備援" in brief and "未使用 AI" in brief and "風險提醒" in brief
    attachment, = message.iter_attachments()
    assert attachment.get_payload(decode=True).decode("utf-8") == base.with_suffix(".html").read_text(encoding="utf-8")
    assert "後端備援" in base.with_suffix(".html").read_text(encoding="utf-8")


def test_fallback_uses_only_backend_with_verified_files(run):
    assert run.execute("--send-mode", "direct", "--min-stock-kline-ready-pct", "100") == 0
    assert run.check.call_args.kwargs["min_stock_kline_ready_pct"] == 100
    run.send.assert_called_once()
    sent = run.send.call_args.kwargs
    assert sent["to"] == TO and sent["report_date"] == DAY
    assert "後端備援" in sent["subject"]
    assert sent["markdown"] == cli._context_preview_path(DAY).read_text(encoding="utf-8")
    assert "quantvision-report-presentation" in sent["html"]


def test_fallback_never_waits_or_uses_old_preview_when_data_unready(run, monkeypatch):
    run.ready.ready = False
    monkeypatch.setattr(cli.time, "sleep", blocked)
    monkeypatch.setattr(cli, "build_report", blocked)
    cli._context_preview_path(DAY).write_text("stale", encoding="utf-8")
    assert run.execute("--skip-data-ready-wait", "--min-stock-kline-ready-pct", "50") == 2
    run.check.assert_called_once()
    assert run.check.call_args.kwargs["min_stock_kline_ready_pct"] == 99
    run.send.assert_not_called()
    assert not cli._snapshot_manifest(DAY).exists()
    assert not json.loads((run.log / f"report_readiness_{DAY}.json").read_bytes())["ready"]


@pytest.mark.parametrize("mode", ["--scheduled-fallback", "--context-only", "--require-snapshot",
                                  "--dry-run", "--wait-for-data-ready"])
@pytest.mark.parametrize("sent", [True, False])
def test_primary_and_fallback_skip_without_overwriting_sent_or_uncertain(run, mode, sent):
    marker = claim_delivery(run.log / "report_deliveries", report_date=DAY,
                            recipients=[TO], markdown="body", html="<p>body</p>")
    if sent:
        mark_sent(marker)
    assert run.execute(mode=mode) == (0 if sent else 3)
    run.check.assert_not_called()
    run.send.assert_not_called()
    assert not cli._snapshot_manifest(DAY).exists()


@pytest.mark.parametrize("mode", ["--scheduled-fallback", "--context-only", "--require-snapshot"])
def test_busy_primary_or_fallback_holds_same_lock(run, mode):
    with report_run_guard(run.log / "report_deliveries", DAY):
        assert run.execute(mode=mode) == 75
    run.check.assert_not_called()
    run.send.assert_not_called()


def test_closed_market_or_previous_day_never_sends(run):
    assert run.execute(day="2026-10-09") == 0
    with pytest.raises(RuntimeError, match="台北當日"):
        run.execute(day="2026-10-01")
    run.check.assert_not_called()
    run.send.assert_not_called()
    assert not list(run.log.iterdir())


def test_crossing_midnight_during_report_generation_blocks_delivery(run, monkeypatch):
    # Keep the report date unchanged throughout readiness, then advance the clock.
    render = cli.build_delivery_bodies

    def late(*a, **kw):
        monkeypatch.setattr(cli, "_now_tw", lambda: NOW + timedelta(days=1))
        return render(*a, **kw)

    monkeypatch.setattr(cli, "build_delivery_bodies", late)
    with pytest.raises(RuntimeError, match="跨日"):
        run.execute()
    run.send.assert_not_called()


def test_tampered_fixed_snapshot_cannot_be_sent(run, monkeypatch):
    freeze = cli._freeze_snapshot

    def tamper(day, preview):
        freeze(day, preview)
        cli._context_path(day).write_text("{}", encoding="utf-8")

    monkeypatch.setattr(cli, "_freeze_snapshot", tamper)
    with pytest.raises(RuntimeError, match="快照已變更"):
        run.execute()
    run.send.assert_not_called()
