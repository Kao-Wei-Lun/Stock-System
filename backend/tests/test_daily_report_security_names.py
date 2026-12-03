import copy
import json

from scripts.daily_report.security_names import freeze_names, security_label
from scripts.daily_report.decision import decision_lines, snapshot_id
from scripts.daily_report.afterhours import context_lines, validated_memo
from scripts.daily_report.feedback import feedback_lines


def research_context():
    return {
        'schema_version': 'afterhours_research_context_v1', 'data_revision': 'immutable',
        'watch_plans': [{'ticker': '2330.TW', 'plan_id': 'p1', 'revision': 1,
                         'target_session': '2026-10-29', 'evidence_status': 'verified'}],
        'signal_validation': [{'ticker': '0050.TW', 'signal_date': '2026-10-28', 'return_1d': 1.25}],
        'facts': [{'evidence_id': 'fixed-id', 'text': '2330.TW 確認價 1234.50。', 'references': ['p1', 1]}],
    }


def test_names_are_exact_frozen_metadata_and_do_not_mutate_evidence():
    context = {'candidates': [{'ticker': '2330.TW', 'name': '當時公司名稱'}],
               'afterhours_research_context': research_context(),
               'events': [{'ticker': '2330.TWO'}, {'ticker': '9999.TW', 'name': '名稱待補'}]}
    original = copy.deepcopy(context)
    registry = [{'ticker': '2330.TW', 'name': '現在公司名稱'},
                {'ticker': '0050.TW', 'name': '元大台灣50'}, {'ticker': '6666.TW', 'name': '不在報告'}]
    names = freeze_names(context, registry)
    assert names == {'0050.TW': '元大台灣50', '2330.TW': '當時公司名稱'}
    assert context == original
    context['security_names'] = names
    assert security_label({'ticker': '2330.TW'}, context) == '當時公司名稱（2330.TW）'
    assert security_label({'ticker': '2330.TWO'}, context) == '名稱待補（2330.TWO）'
    assert security_label({'ticker': '9999.TW'}, context) == '名稱待補（9999.TW）'
    before = snapshot_id(context)
    context['security_names']['2330.TW'] = '異動'
    assert snapshot_id(context) != before


def test_names_escape_markdown_html_and_keep_etf_leading_zeroes():
    label = security_label({'ticker': '0050.TW', 'name': '<基金>|[連結]\n*測試*'})
    assert label == '&lt;基金&gt;&#124;&#91;連結&#93; &#42;測試&#42;（0050.TW）'
    assert security_label({}) == '—'


def test_all_new_report_sections_use_names_without_changing_facts():
    research = research_context()
    original = copy.deepcopy(research)
    context = {'security_names': {'2330.TW': '台積電', '0050.TW': '元大台灣50'},
               'afterhours_research_context': research,
               'observation_plans': [{'ticker': '2330.TW', 'execution_status': 'pending_trigger',
                   'strategy_id': 'stock_compression_breakout', 'entry_trigger': 1234.5,
                   'max_entry_price': 1240, 'stop_price': 1200, 'expiry_trading_bars': 3}],
               'decision_feedback': {'intraday': {'events': [{'ticker': '2330.TW'}],
                   'items': [{'ticker': '2330.TW', 'quality': 'unknown'}]},
                   'rejected_plans': [{'ticker': '2330.TW'}]}}
    rendered = '\n'.join(decision_lines(context))
    assert rendered.count('台積電（2330.TW）') >= 7
    assert '元大台灣50（0050.TW）' in rendered
    assert '1.25%' in rendered and '未成熟／缺資料' in rendered
    assert '| 台積電（2330.TW） | 收斂突破 | 1234.50 | 1240.00 | 1200.00 |' in rendered
    for text in ('invalid AI', json.dumps({'evidence_ids': ['fixed-id']})):
        memo = validated_memo(text, research, name_context=context)
        assert '台積電（2330.TW）' in memo
        assert '2330.TW 確認價 1234.50。' in memo and '`fixed-id`' in memo
    assert research == original
    # Older snapshots can still render without registry access or schema migration.
    assert '名稱待補（2330.TW）' in '\n'.join(context_lines(research))
    assert '名稱待補（2330.TW）' in '\n'.join(feedback_lines({'decision_feedback': context['decision_feedback']}))


def test_final_sender_reuses_frozen_names_without_lookup(tmp_path, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / 'scripts'))
    from scripts import send_daily_tw_report_email as sender
    monkeypatch.setattr(sender, 'PROJECT_ROOT', tmp_path)
    folder = tmp_path / 'log'
    folder.mkdir()
    day = '2026-10-28'
    context = {'afterhours_research_context': research_context(), 'security_names': {'2330.TW': '台積電'}}
    (folder / f'codex_report_context_{day}.json').write_text(json.dumps(context), encoding='utf-8')
    (folder / f'ai_daily_tw_report_{day}.context-preview.md').write_text('## 1A) AI\nold\n## 1B) 固定\n保留', encoding='utf-8')
    (folder / f'codex_ai_analysis_{day}.md').write_text('{"evidence_ids":["fixed-id"]}', encoding='utf-8')
    report, _, _ = sender._report_from_context_preview(day)
    assert '台積電（2330.TW）' in report and '保留' in report
    assert '固定事實摘要' not in report


def test_report_pipeline_freezes_registry_before_hash_and_survives_registry_failure(tmp_path, monkeypatch):
    from scripts import ai_daily_report_tw as report
    monkeypatch.setattr(report, '_report_log_dir', lambda: tmp_path)
    monkeypatch.setattr(report, '_market_news_records', lambda *a, **kw: [])
    monkeypatch.setenv('DAILY_REPORT_AI_ANALYSIS_ENABLED', 'false')
    registry_calls = []
    unavailable = False
    request_metadata = {}

    def fake_http(url, **kwargs):
        if url.endswith('/reports/afterhours-context-jobs'):
            request_metadata.update({k:kwargs['json_body'][k] for k in ('report_date','cutoff')})
            return {'status':'queued','job_id':'report-context'}
        if url.endswith('/reports/afterhours-context-jobs/report-context'):
            return {'status':'ready','context':{**research_context(),**request_metadata}}
        if '/tw/universe?' in url:
            registry_calls.append(url)
            if unavailable:
                raise TimeoutError('registry offline')
            return {'items': [{'ticker': '2330.TW', 'name': '台積電'},
                              {'ticker': '0050.TW', 'name': '元大台灣50'}]}
        return {}

    monkeypatch.setattr(report, '_http_json', fake_http)
    for unavailable in (False, True):
        rendered = report.build_report(base_url='http://example.invalid', report_date='2026-10-28')
        context = json.loads((tmp_path / 'codex_report_context_2026-10-28.json').read_text(encoding='utf-8'))
        assert context['snapshot_id'] == snapshot_id(context)
        assert context['afterhours_research_context'] == {**research_context(),**request_metadata}
        assert ('名稱待補（2330.TW）' if unavailable else '台積電（2330.TW）') in rendered
        assert bool(context['security_names']) is not unavailable
    assert len(registry_calls) == 2  # One local registry read per report, no per-ticker requests.
