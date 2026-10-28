import json
import pytest
from scripts.daily_report.feedback import build_feedback, feedback_lines
from scripts.daily_report.decision import decision_lines, snapshot_id


def test_mature_samples_are_deduplicated_and_pending_is_not_a_loss(tmp_path):
    context = {'report_date': '2026-10-05', 'plan_evaluations': [
        dict(plan_id='a', setup_id='same', strategy_id='s', signal_date='2026-09-01', execution_status='closed', net_return_pct=2),
        dict(plan_id='b', setup_id='same', strategy_id='s', signal_date='2026-09-02', execution_status='closed', net_return_pct=-8),
        dict(plan_id='c', setup_id='other', strategy_id='s', signal_date='2026-09-03', execution_status='open', net_return_pct=None)]}
    result = build_feedback(tmp_path, context)
    stats = result['strategy_performance'][0]
    assert stats['distinct_setups'] == 2 and stats['mature_count'] == 1
    assert stats['win_rate_pct'] == 100 and stats['mean_net_return_pct'] == 2
    assert result['intraday']['status'] == 'unavailable'


def test_history_excludes_today_future_and_uses_last_five(tmp_path):
    for day in range(1, 9):
        date = f'2026-10-{day:02}'
        (tmp_path / f'codex_report_context_{date}.json').write_text(json.dumps({'report_date': date, 'market_context': {'regime': 'neutral'}}))
    result = build_feedback(tmp_path, {'report_date': '2026-10-08'})
    assert [r['date'] for r in result['market_history']] == [f'2026-10-{n:02}' for n in range(3, 8)]
    assert result['market_history'][0]['plan_count'] is None  # Old format is not zero opportunities.


def test_feedback_is_hashed_and_rendered_without_removing_existing_sections(tmp_path):
    context = {'report_date': '2026-10-05', 'market_context': {}, 'observation_plans': []}
    old_hash = snapshot_id(context)
    context['decision_feedback'] = build_feedback(tmp_path, context)
    assert old_hash != snapshot_id(context)
    text = '\n'.join(decision_lines(context))
    assert '前次計畫與訊號驗證' in text
    assert '期貨' not in text
    assert '今日盤中計畫追蹤' in text
    assert '不能解讀為沒有交易機會' in text
    assert '歷史快照不足三次' in text


@pytest.mark.parametrize('name', ['codex_daily_report_fallback', 'codex_daily_report_direct_db'])
def test_fallback_reports_include_shared_feedback(name, tmp_path, monkeypatch):
    import importlib
    report = importlib.import_module('scripts.' + name)
    monkeypatch.setattr(report, 'PROJECT_ROOT', tmp_path)
    context = {'report_date': '2026-10-05', 'coverage': {}, 'analysis_coverage': {}, 'chip_coverage': {},
               'taifex': {}, 'stock_candidates': [], 'etf_fund_reit_candidates': [], 'sector_rotation': [],
               'signal_validation': []}
    text = report.build_report(context, '### 股票觀察\n保留股票分析\n### 期貨策略\n舊分析不應出現\n#### 部位\n不可洩漏\n### 風險提醒\n保留風險', 'http://localhost')
    assert '期貨' not in text and '不可洩漏' not in text and '舊分析不應出現' not in text
    assert '保留股票分析' in text and '保留風險' in text
    assert '今日盤中計畫追蹤' in text and '盤中追蹤與計畫檢討（備援資料）' in text
    assert '不下單' in text


def test_volume_and_breadth_use_saved_evidence_without_zero_filling(tmp_path):
    from opportunity_context import summarize_watchlist
    folder = tmp_path / 'opportunities'; folder.mkdir()
    items = [dict(ticker='2330.TW', quality='current', sector='電子',
                  price_context=dict(status='available', change_pct=2),
                  same_time_volume=dict(status='available', ratio=1.5, sample_count=3, cutoff='2026-10-08T13:29:00+08:00')),
             dict(ticker='2317.TW', quality='unavailable', same_time_volume=dict(status='unavailable', ratio=None, sample_count=0, reason='缺少歷史分鐘'))]
    snapshot = dict(as_of='2026-10-08T13:31:00+08:00', status='available', items=items, events=[], watchlist_breadth=summarize_watchlist(items))
    (folder / 'opportunities_2026-10-08.json').write_text(json.dumps(snapshot), encoding='utf-8')
    context = dict(report_date='2026-10-08')
    context['decision_feedback'] = build_feedback(tmp_path, context)
    text = '\n'.join(feedback_lines(context))
    assert '非全市場：可用 1／2 檔' in text and '1.50 倍' in text
    assert '| 名稱待補（2317.TW） | 未提供 | 0 | 缺少歷史分鐘 |' in text
    assert '期貨' not in text


def test_market_breadth_saved_provenance_partial_source_and_early_cutoff(tmp_path):
    from test_market_breadth import fixture, NOW
    from market_breadth import build_market_breadth
    from scripts.daily_report.feedback import market_breadth_lines
    universe, snapshots = fixture()
    snapshots.pop('OTC')
    breadth = build_market_breadth(universe, snapshots, NOW)
    folder = tmp_path / 'opportunities'; folder.mkdir()
    (folder / 'opportunities_2026-10-12.json').write_text(json.dumps(dict(
        as_of=NOW.isoformat(), status='awaiting_plans', market_breadth=breadth)), encoding='utf-8')
    context = dict(report_date='2026-10-12')
    context['decision_feedback'] = build_feedback(tmp_path, context)
    text = '\n'.join(feedback_lines(context))
    assert '| 上市 | 2／2 | 100.00% | 1／1／0 | 50.00% |' in text
    assert '| 上櫃 | 0／1 | 0.00% | 0／0／0 | 未提供 |' in text
    assert '| 電子 | 2／3 | 1／1／0 | 50.00% | 1 |' in text
    assert '部分資料可用' in text and '尚未涵蓋收盤' in text and '行情來源不可用' in text
    assert '名冊行情日期 2026-10-08' in text and '不是官方全市場完整率' in text
    assert '期貨' not in text
    # A historical payload stored under a wrong filename is not today's evidence.
    assert '尚無當日市場廣度' in '\n'.join(market_breadth_lines({'market_breadth': breadth}, '2026-10-13'))
