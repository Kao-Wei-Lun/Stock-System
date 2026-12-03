from __future__ import annotations

from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
for path in (str(PROJECT_ROOT), str(BACKEND_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import email_delivery  # noqa: E402
from routers import reports  # noqa: E402


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(reports.router)
    return TestClient(app)


def _complete_report(report_date: str = "2026-05-18") -> str:
    sections = [
        "API/資料池檢查",
        "今日結論",
        "Codex/AI 綜合分析",
        "法人偏多個股與 ETF 分類",
        "強勢股",
        "多頭股",
        "持續沿5日均線上漲的個股",
        "近5日訊號驗證",
        "訊號後績效驗證",
        "可能轉強族群",
        "個股潛伏起漲候選",
        "ETF/基金/REIT 候選",
        "新聞與事件雷達",
        "隔日三情境交易策略",
    ]
    lines = [f"# 台股每日盤後 AI 交易策略報告｜{report_date}", ""]
    for section in sections:
        lines.extend([f"## {section}", "| 欄位 | 值 |", "|---|---|", "| 風險 | 觀察清單，不是買賣建議 |", ""])
    return "\n".join(lines)


def test_daily_tw_report_email_endpoint_sends_existing_report(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_EMAIL_API_TOKEN", "secret")
    monkeypatch.setenv("REPORT_EMAIL_ALLOWED_TO", "alpha@example.com,beta@example.com")
    monkeypatch.setattr(reports, "PROJECT_ROOT", tmp_path)

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    (log_dir / "ai_daily_tw_report_2026-05-18.md").write_text(_complete_report(), encoding="utf-8")
    (log_dir / "ai_daily_tw_report_2026-05-18.html").write_text(
        '<html><body><table style="border:1px solid #999"><tr><td>Report</td></tr></table></body></html>',
        encoding="utf-8",
    )

    captured: dict[str, str] = {}

    def fake_send_email(*, to: str, subject: str, plain_text: str, html_text: str):
        captured.update({"to": to, "subject": subject, "plain_text": plain_text, "html_text": html_text})
        message = email_delivery.build_message(
            sender="sender@example.com",
            to=to,
            subject=subject,
            plain_text=plain_text,
            html_text=html_text,
        )
        return message, email_delivery.SmtpSendResult(host="smtp.example.com", port=587, ssl=False, starttls=True)

    monkeypatch.setattr(reports.email_delivery, "send_email", fake_send_email)

    response = _client().post(
        "/api/reports/daily-tw/email",
        headers={"X-Report-Email-Token": "secret"},
        json={
            "report_date": "2026-05-18",
            "to": ["alpha@example.com", "beta@example.com"],
            "subject": "台股每日盤後 AI 交易策略報告｜2026-05-18",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "sent"
    assert payload["smtp"] == {"host": "smtp.example.com", "port": 587, "ssl": False, "starttls": True}
    assert captured["to"] == "alpha@example.com,beta@example.com"
    assert "觀察清單，不是買賣建議" in captured["plain_text"]
    assert "border:1px solid" in captured["html_text"]
    saved = log_dir / "ai_daily_tw_report_2026-05-18.eml"
    message = BytesParser(policy=policy.default).parsebytes(saved.read_bytes())
    assert message.get_content_type() == "multipart/alternative"
    assert list(message.iter_attachments()) == []
    repeated = _client().post('/api/reports/daily-tw/email', headers={'X-Report-Email-Token': 'secret'},
        json={'report_date': '2026-05-18', 'to': ['beta@example.com', 'alpha@example.com']})
    assert repeated.status_code == 409
    stale = _client().post('/api/reports/daily-tw/email', headers={'X-Report-Email-Token': 'secret'},
        json={'report_date': '2026-05-18', 'to': ['alpha@example.com'], 'markdown_sha256': 'wrong'})
    assert stale.status_code == 409


def _presented_report(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_EMAIL_API_TOKEN", "test-token")
    monkeypatch.setenv("REPORT_EMAIL_ALLOWED_TO", "alpha@example.com")
    monkeypatch.setattr(reports, "PROJECT_ROOT", tmp_path)
    day = "2026-05-18"
    markdown_path, html_path, eml_path = reports._report_paths(day)
    markdown_path.parent.mkdir()
    markdown = _complete_report(day)
    html = (
        '<!doctype html><html><head><meta name="quantvision-report-presentation" content="1">'
        '</head><body><table><tr><td>完整版研究資料</td></tr></table></body></html>'
    )
    markdown_path.write_text(markdown, encoding="utf-8")
    html_path.write_text(html, encoding="utf-8")
    presentation = {
        "version": 1,
        "report_date": day,
        "markdown_sha256": reports.content_hash(markdown),
        "html_sha256": reports.content_hash(html),
        "plain_text": "盤後摘要",
        "html_text": "<html><body><p>盤後摘要</p></body></html>",
    }
    sidecar = html_path.with_suffix(".presentation.json")
    sidecar.write_text(json.dumps(presentation, ensure_ascii=False), encoding="utf-8")
    return day, html_path, html, eml_path, sidecar, presentation


def test_daily_tw_report_email_uses_compact_alternatives_and_full_html_attachment(tmp_path, monkeypatch):
    day, html_path, html, eml_path, _, presentation = _presented_report(tmp_path, monkeypatch)
    transmissions = []
    monkeypatch.setattr(email_delivery, "load_smtp_config", lambda: {"sender": "test@example.com"})

    def capture_smtp(message, config):
        transmissions.append(message)
        return email_delivery.SmtpSendResult(host="smtp.example.com", port=587, ssl=False, starttls=True)

    monkeypatch.setattr(email_delivery, "send_prebuilt_message", capture_smtp)
    response = _client().post(
        "/api/reports/daily-tw/email",
        headers={"X-Report-Email-Token": "test-token"},
        json={"report_date": day, "to": ["alpha@example.com"],
              "markdown_sha256": presentation["markdown_sha256"], "html_sha256": presentation["html_sha256"]},
    )
    assert response.status_code == 200
    assert len(transmissions) == 1
    message = BytesParser(policy=policy.default).parsebytes(eml_path.read_bytes())
    assert message.get_content_type() == "multipart/mixed"
    alternative, attachment = message.iter_parts()
    assert alternative.get_content_type() == "multipart/alternative"
    assert [part.get_content_type() for part in alternative.iter_parts()] == ["text/plain", "text/html"]
    assert alternative.get_body(("plain",)).get_content().strip() == presentation["plain_text"]
    assert alternative.get_body(("html",)).get_content().strip() == presentation["html_text"]
    assert attachment.get_filename() == html_path.name
    assert attachment.get_content_disposition() == "attachment"
    assert attachment.get_content_type() == "text/html" and attachment.get_content_charset() == "utf-8"
    assert attachment.get_payload(decode=True) == html.encode("utf-8")
    claim_file, = (html_path.parent / "report_deliveries").glob("*.json")
    claim = json.loads(claim_file.read_text(encoding="utf-8"))
    assert claim["status"] == "sent"
    assert claim["markdown_sha256"] == presentation["markdown_sha256"]
    assert claim["html_sha256"] == presentation["html_sha256"]


@pytest.mark.parametrize("invalid", [
    None, "invalid JSON", {"version": True}, {"version": 2}, {"report_date": "2026-05-19"},
    {"markdown_sha256": "stale"}, {"html_sha256": "stale"}, {"plain_text": " "}, {"html_text": []},
])
def test_marked_report_rejects_invalid_presentation_before_claim_or_send(tmp_path, monkeypatch, invalid):
    day, html_path, _, eml_path, sidecar, presentation = _presented_report(tmp_path, monkeypatch)
    if invalid is None:
        sidecar.unlink()
    else:
        content = invalid if isinstance(invalid, str) else json.dumps({**presentation, **invalid})
        sidecar.write_text(content, encoding="utf-8")

    def must_not_run(**_kwargs):
        raise AssertionError("Invalid compact presentation must be rejected before delivery")

    monkeypatch.setattr(reports, "claim_delivery", must_not_run)
    monkeypatch.setattr(email_delivery, "send_email", must_not_run)
    response = _client().post(
        "/api/reports/daily-tw/email",
        headers={"X-Report-Email-Token": "test-token"},
        json={"report_date": day, "to": ["alpha@example.com"]},
    )
    assert response.status_code == 409
    assert "摘要" in response.json()["detail"]
    assert not (html_path.parent / "report_deliveries").exists()
    assert not eml_path.exists()


def test_daily_tw_report_email_endpoint_rejects_unallowed_recipient(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_EMAIL_API_TOKEN", "secret")
    monkeypatch.setenv("REPORT_EMAIL_ALLOWED_TO", "alpha@example.com")
    monkeypatch.setattr(reports, "PROJECT_ROOT", tmp_path)

    response = _client().post(
        "/api/reports/daily-tw/email",
        headers={"X-Report-Email-Token": "secret"},
        json={"report_date": "2026-05-18", "to": ["other@example.com"]},
    )

    assert response.status_code == 403
    assert "not allowed" in response.json()["detail"]


def test_daily_tw_report_email_endpoint_reports_missing_files(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_EMAIL_API_TOKEN", "secret")
    monkeypatch.setenv("REPORT_EMAIL_ALLOWED_TO", "alpha@example.com")
    monkeypatch.setattr(reports, "PROJECT_ROOT", tmp_path)

    response = _client().post(
        "/api/reports/daily-tw/email",
        headers={"X-Report-Email-Token": "secret"},
        json={"report_date": "2026-05-18", "to": ["alpha@example.com"]},
    )

    assert response.status_code == 404
    assert "Markdown report not found" in response.json()["detail"]


def test_daily_tw_report_email_endpoint_rejects_incomplete_report(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_EMAIL_API_TOKEN", "secret")
    monkeypatch.setenv("REPORT_EMAIL_ALLOWED_TO", "alpha@example.com")
    monkeypatch.setattr(reports, "PROJECT_ROOT", tmp_path)

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    (log_dir / "ai_daily_tw_report_2026-05-18.md").write_text("# Report\n\n## 今日結論\n缺章節\n", encoding="utf-8")
    (log_dir / "ai_daily_tw_report_2026-05-18.html").write_text("<html><body>Report</body></html>", encoding="utf-8")

    def fail_send_email(**_kwargs):
        raise AssertionError("SMTP should not be called for incomplete reports")

    monkeypatch.setattr(reports.email_delivery, "send_email", fail_send_email)

    response = _client().post(
        "/api/reports/daily-tw/email",
        headers={"X-Report-Email-Token": "secret"},
        json={"report_date": "2026-05-18", "to": ["alpha@example.com"]},
    )

    assert response.status_code == 422
    assert "missing required sections" in response.json()["detail"]


def test_backend_refuses_content_revision_already_claimed_by_direct_delivery(tmp_path, monkeypatch):
    from report_delivery_state import claim_delivery, mark_sent

    monkeypatch.setenv('REPORT_EMAIL_API_TOKEN', 'test-token')
    monkeypatch.setenv('REPORT_EMAIL_ALLOWED_TO', 'alpha@example.com')
    monkeypatch.setattr(reports, 'PROJECT_ROOT', tmp_path)
    log_dir = tmp_path / 'log'
    day = '2026-05-18'
    claim = claim_delivery(log_dir / 'report_deliveries', report_date=day,
                           recipients=['alpha@example.com'], markdown='original', html='<p>original</p>')
    mark_sent(claim)
    (log_dir / f'ai_daily_tw_report_{day}.md').write_text(_complete_report(day), encoding='utf-8')
    (log_dir / f'ai_daily_tw_report_{day}.html').write_text('<p>revised</p>', encoding='utf-8')

    def fail_send_email(**_kwargs):
        raise AssertionError('SMTP must not receive a second claim')

    monkeypatch.setattr(reports.email_delivery, 'send_email', fail_send_email)
    response = _client().post('/api/reports/daily-tw/email', headers={'X-Report-Email-Token': 'test-token'},
                              json={'report_date': day, 'to': ['alpha@example.com']})
    assert response.status_code == 409
    assert '收件範圍' in response.json()['detail']
