import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from scripts import send_daily_tw_report_email as sender
from scripts.daily_report.decision import decision_lines, snapshot_id
from report_delivery_state import claim_delivery, content_hash, mark_sent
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
    with pytest.raises(RuntimeError, match='snapshot_id'):
        sender._verify_snapshot('2026-10-02', 'wrong first line\n' + analysis)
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


def test_revised_content_cannot_bypass_common_delivery_scope(tmp_path):
    kwargs = dict(report_date='2026-10-02', recipients=['first@example.com', 'second@example.com'],
                  markdown='original', html='<p>original</p>')
    mark_sent(claim_delivery(tmp_path, **kwargs))
    with pytest.raises(RuntimeError, match='收件範圍'):
        claim_delivery(tmp_path, **{**kwargs, 'recipients': ['SECOND@example.com', 'first@example.com'],
                                    'markdown': 'edited', 'html': '<p>edited</p>'})
    assert claim_delivery(tmp_path, **{**kwargs, 'report_date': '2026-10-05'}).exists()


def test_concurrent_delivery_channels_share_one_exclusive_claim(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    simultaneous = Barrier(2)

    def claim(body):
        simultaneous.wait(timeout=5)
        try:
            return claim_delivery(tmp_path, report_date='2026-10-02', recipients=['test@example.com'],
                                  markdown=body, html=f'<p>{body}</p>')
        except RuntimeError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ['direct CLI', 'backend API']))
    assert sum(result is not None for result in results) == 1
    assert len(list(tmp_path.glob('*.json'))) == 1


def test_legacy_delivery_prevents_retry_with_revised_content(tmp_path):
    legacy = tmp_path / 'cli'
    legacy.mkdir()
    (legacy / 'old-hash.json').write_text('{"report_date":"2026-10-02","status":"sent"}', encoding='utf-8')
    with pytest.raises(RuntimeError, match='舊版寄送紀錄'):
        claim_delivery(tmp_path, report_date='2026-10-02', recipients=['first@example.com'],
                       markdown='edited', html='<p>edited</p>')


def test_empty_and_degraded_front_page_does_not_invent_opportunities():
    report = '\n'.join(decision_lines({}, degraded=True))
    assert '新機會不可判定' in report and '尚無合格計畫' in report
    assert '未取得真實持倉' in report and '期貨' not in report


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
    requests = []
    def fake_http(url, **kwargs):
        requests.append(url)
        if '/api/reports/daily-tw/spot-reference' in url:
            run = report.report_evidence.RUN.get()
            return {'spot_reference': [{'ticker': '^TWII', 'price': 22000, 'low': 21900}],
                    'report_date': run['report_date'], 'cutoff': run['analysis_cutoff'],
                    'futures': {'private_derivative_marker': 'must_not_appear'}}
        return {}
    monkeypatch.setattr(report, '_http_json', fake_http)
    monkeypatch.setattr(report, '_market_news_records', lambda *args, **kwargs: [])
    monkeypatch.setenv('DAILY_REPORT_AI_ANALYSIS_ENABLED', 'false')
    markdown = report.build_report(base_url='http://example.invalid', report_date='2026-10-02')
    validate_daily_tw_report_sections(markdown)
    assert '新機會不可判定' in markdown
    assert '大盤（^TWII）' in markdown and '22000.00' in markdown
    assert '期貨' not in markdown and '選擇權' not in markdown and '夜盤' not in markdown
    assert not any('/structured/' in url or '/research/health' in url for url in requests)
    monkeypatch.setattr(sender, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(sender, '_load_dotenv', lambda _: None)
    monkeypatch.setattr(sender, '_send_via_backend_email_api', lambda **kwargs: pytest.fail('must not send'))
    monkeypatch.setattr(sender, '_send_with_smtp', lambda *args: pytest.fail('must not send'))
    sender._freeze_snapshot('2026-10-02', markdown)
    context = json.loads((tmp_path / 'log/codex_report_context_2026-10-02.json').read_text(encoding='utf-8'))
    assert 'taifex_summary' not in context and 'futures_research_health' not in context
    assert 'must_not_appear' not in json.dumps(context)
    sender._codex_analysis_path('2026-10-02').write_text(
        f"<!-- snapshot_id: {context['snapshot_id']} -->\n### 一句話結論\n資料不足，暫無可判定新機會。\n### 期貨策略\nTMF 舊建議\n#### 訊號\n舊部位內容\n### 今日不做什麼\n不追價", encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['send_daily_tw_report_email.py', '--date', '2026-10-02',
        '--skip-data-ready-wait', '--require-snapshot', '--dry-run', '--to', 'test@example.com'])
    assert sender.main() == 0
    assert (tmp_path / 'log/ai_daily_tw_report_2026-10-02.eml').exists()
    assert not (tmp_path / 'log/report_deliveries').exists()
    from email import policy
    from email.parser import BytesParser
    message = BytesParser(policy=policy.default).parsebytes((tmp_path / 'log/ai_daily_tw_report_2026-10-02.eml').read_bytes())
    archive = tmp_path / 'log/ai_daily_tw_report_2026-10-02.html'
    html = archive.read_text(encoding='utf-8')
    attachment, = message.iter_attachments()
    assert attachment.get_filename() == archive.name
    assert attachment.get_content().rstrip() == html.rstrip()
    assert 'quantvision-report-presentation' in html
    manifest = json.loads(archive.with_suffix('.presentation.json').read_text(encoding='utf-8'))
    assert manifest['html_sha256'] == content_hash(html)
    assert manifest['markdown_sha256'] == content_hash(archive.with_suffix('.md').read_text(encoding='utf-8'))
    compact_html = message.get_body(preferencelist=('html',)).get_content()
    assert '附件' in compact_html and len(compact_html) < len(html)
    for part in message.walk():
        if part.get_content_type() in ('text/plain', 'text/html'):
            body = part.get_content()
            assert '期貨' not in body and 'TMF' not in body and '舊部位內容' not in body
            assert '不追價' in body and '風險提醒' in body
