import json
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


def test_feedback_is_hashed_and_rendered_without_removing_existing_sections(tmp_path):
    context = {'report_date': '2026-10-05', 'market_context': {}, 'observation_plans': []}
    old_hash = snapshot_id(context)
    context['decision_feedback'] = build_feedback(tmp_path, context)
    assert old_hash != snapshot_id(context)
    text = '\n'.join(decision_lines(context))
    assert '前次計畫與訊號驗證' in text
    assert '期貨策略研究健康度' in text
    assert '今日盤中計畫追蹤' in text
    assert '不能解讀為沒有交易機會' in text
    assert '歷史快照不足三次' in text
