import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from scripts import send_daily_tw_report_email as sender
from scripts.daily_report.decision import decision_lines, snapshot_id
from report_delivery_state import claim_delivery, mark_sent
import email_delivery


def test_snapshot_rejects_stale_context_preview_or_ai(tmp_path, monkeypatch):
    monkeypatch.setattr(sender, 'PROJECT_ROOT', tmp_path)
    log = tmp_path / 'log'
    log.mkdir()
    path = log / 'codex_report_context_2026-10-02.json'
    context = {'report_date': '2026-10-02', 'observation_plans': []}
    context['snapshot_id'] = snapshot_id(context)
    text = json.dumps(context)
    path.write_text(text, encoding='utf-8')
    with pytest.raises(RuntimeError, match='不同步'):
        sender._freeze_snapshot('2026-10-02', 'wrong preview')
    sender._freeze_snapshot('2026-10-02', 'preview ' + context['snapshot_id'])
    analysis = f"<!-- snapshot_id: {context['snapshot_id']} -->"
    sender._verify_snapshot('2026-10-02', analysis)
    with pytest.raises(RuntimeError, match='snapshot_id'):
        sender._verify_snapshot('2026-10-02', 'wrong')
    path.write_text(text + ' ', encoding='utf-8')
    with pytest.raises(RuntimeError, match='快照已變更'):
        sender._verify_snapshot('2026-10-02', analysis)
    path.write_text(text, encoding='utf-8')
    sender._context_preview_path('2026-10-02').write_text('changed', encoding='utf-8')
    with pytest.raises(RuntimeError, match='預覽報告'):
        sender._verify_snapshot('2026-10-02', analysis)


def test_delivery_guard_blocks_pending_and_sent_reruns(tmp_path):
    kwargs = dict(report_date='2026-10-02', recipients=['test@example.com'], markdown='body', html='<p>body</p>')
    path = claim_delivery(tmp_path, **kwargs)
    with pytest.raises(RuntimeError):
        claim_delivery(tmp_path, **kwargs)
    mark_sent(path)
    with pytest.raises(RuntimeError):
        claim_delivery(tmp_path, **kwargs)
    assert json.loads(path.read_text())['status'] == 'sent'


def test_empty_and_degraded_front_page_does_not_invent_opportunities():
    report = '\n'.join(decision_lines({}, degraded=True))
    assert '新機會不可判定' in report and '尚無合格計畫' in report
    assert '未取得真實持倉' in report and '未取得新版策略健康度' in report


def test_smtp_timeout_after_data_is_not_retried(monkeypatch):
    calls = []
    class SMTP:
        def __init__(self, *args, **kwargs): calls.append('connect')
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def ehlo(self): pass
        def login(self, *args): pass
        def send_message(self, message): raise TimeoutError('uncertain')
    monkeypatch.setattr(email_delivery.smtplib, 'SMTP', SMTP)
    config = dict(host='example.com', port=25, username='test', password='test', ssl=False, starttls=False)
    monkeypatch.setattr(email_delivery, 'smtp_attempts', lambda _: [config, config])
    with pytest.raises(email_delivery.DeliveryUncertainError):
        email_delivery.send_prebuilt_message(None, config)
    assert calls == ['connect']


def test_date_lookup_never_uses_future_or_past_as_missing_match():
    from scripts.ai_daily_report_tw import _first_row_on_or_after, _latest_row_on_or_before
    assert _latest_row_on_or_before([{'date': '2026-10-03'}], '2026-10-02') is None
    assert _first_row_on_or_after([{'date': '2026-10-01'}], '2026-10-02') is None


def test_full_degraded_report_snapshot_to_dry_run_without_network_or_email(tmp_path, monkeypatch):
    from scripts import ai_daily_report_tw as report
    from report_validation import validate_daily_tw_report_sections
    monkeypatch.setattr(report, '_report_log_dir', lambda: tmp_path / 'log')
    monkeypatch.setattr(report, '_http_json', lambda *args, **kwargs: {})
    monkeypatch.setattr(report, '_market_news_records', lambda *args, **kwargs: [])
    monkeypatch.setenv('DAILY_REPORT_AI_ANALYSIS_ENABLED', 'false')
    markdown = report.build_report(base_url='http://example.invalid', report_date='2026-10-02')
    validate_daily_tw_report_sections(markdown)
    assert '新機會不可判定' in markdown
    monkeypatch.setattr(sender, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(sender, '_load_dotenv', lambda _: None)
    monkeypatch.setattr(sender, '_send_via_backend_email_api', lambda **kwargs: pytest.fail('must not send'))
    monkeypatch.setattr(sender, '_send_with_smtp', lambda *args: pytest.fail('must not send'))
    sender._freeze_snapshot('2026-10-02', markdown)
    context = json.loads((tmp_path / 'log/codex_report_context_2026-10-02.json').read_text(encoding='utf-8'))
    sender._codex_analysis_path('2026-10-02').write_text(
        f"<!-- snapshot_id: {context['snapshot_id']} -->\n### 一句話結論\n資料不足，暫無可判定新機會。", encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['send_daily_tw_report_email.py', '--date', '2026-10-02',
        '--skip-data-ready-wait', '--require-snapshot', '--dry-run', '--to', 'test@example.com'])
    assert sender.main() == 0
    assert (tmp_path / 'log/ai_daily_tw_report_2026-10-02.eml').exists()
    assert not (tmp_path / 'log/report_deliveries').exists()
