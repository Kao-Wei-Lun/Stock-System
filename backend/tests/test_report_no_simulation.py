import json
import pytest
from scripts.daily_report.scope import public_report_context, stock_only_markdown
from scripts.daily_report.feedback import build_feedback, feedback_lines
from scripts.daily_report.decision import decision_lines


def test_ai_context_excludes_simulation_and_budget_without_mutating_research():
    original = {'report_scope':'old','plan_evaluations':[{'net_return_pct':99}],
                'signal_validation':[{'return_3d':2}], 'decision_feedback':{
                'strategy_performance':[{'win_rate_pct':99}], 'intraday':{'portfolio_budget':{'equity':777777},'items':[{'portfolio_risk':42,'ticker':'2330.TW'}]}}}
    public = public_report_context(original)
    assert 'plan_evaluations' not in public and 'strategy_performance' not in public['decision_feedback']
    assert '777777' not in json.dumps(public)
    assert public['signal_validation'] == original['signal_validation']
    assert original['plan_evaluations'][0]['net_return_pct'] == 99
    text='\n'.join(decision_lines({**original,'report_date':'2026-10-12'}))
    assert '成本後報酬' not in text and '成本後勝率' not in text and '777777' not in text
    assert '1／3／5／10' in text and '風險提醒' in text


def test_cached_preview_delivery_filters_both_html_and_plain_text():
    from scripts.daily_report.delivery import build_delivery_bodies
    result=build_delivery_bodies('## 股票\n保留股票\n## 模擬交易\n獲利777777\n### 帳戶\n持倉999\n## 風險提醒\n可能損失',title='日報')
    for text in [result.html_text,result.plain_text]:
        assert '777777' not in text and '持倉999' not in text and '模擬交易' not in text
        assert '保留股票' in text and '可能損失' in text


@pytest.mark.parametrize('module',['codex_daily_report_fallback','codex_daily_report_direct_db'])
def test_legacy_simulation_sections_cannot_leak_through_fallback(module, tmp_path, monkeypatch):
    import importlib
    report=importlib.import_module('scripts.'+module)
    monkeypatch.setattr(report,'PROJECT_ROOT',tmp_path)
    context={'report_date':'2026-10-12','coverage':{},'analysis_coverage':{},'chip_coverage':{},
             'stock_candidates':[],'etf_fund_reit_candidates':[],'sector_rotation':[],'signal_validation':[]}
    analysis='### 股票觀察\n保留股票\n### 模擬交易\n獲利 777777\n#### 成交\n隱藏成交\n### 訊號驗證\n保留驗證\nPaper trading 帳戶 123456'
    text=report.build_report(context,analysis,'http://localhost')
    assert all(token not in text for token in ('777777','123456','隱藏成交','模擬交易','成本後勝率'))
    assert '保留股票' in text and '保留驗證' in text


def test_breadth_history_uses_last_five_matching_prior_dates_and_no_private_budget(tmp_path):
    folder=tmp_path/'opportunities';folder.mkdir()
    for n in range(1,9):
        day=f'2026-10-{n:02}'
        value={'as_of':day+'T13:35:00+08:00','market_breadth':{'date':day,'status':'partial','valid_count':10,
               'universe_count':20,'data_cutoff':day+'T13:30:00+08:00','observed_up_pct':50},'portfolio_budget':{'equity':777777}}
        (folder/f'opportunities_{day}.json').write_text(json.dumps(value),encoding='utf-8')
    result=build_feedback(tmp_path,{'report_date':'2026-10-08'})
    assert [r['date'] for r in result['breadth_history']] == [f'2026-10-{n:02}' for n in range(3,8)]
    assert 'portfolio_budget' not in result['intraday']
    text='\n'.join(feedback_lines({'report_date':'2026-10-08','decision_feedback':result}))
    assert '近五次股票廣度對照' in text and '777777' not in text
