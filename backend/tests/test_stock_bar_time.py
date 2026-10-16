import pytest
from stock_bar_time import normalized, query_bounds, select_range
from opportunity_tracking import evaluate_intraday_plan
from test_opportunity_tracking import plan, bars


def test_equivalent_timezones_deduplicate_and_sort_without_volume_doubling():
    rows = [{**r, 'source': 'fubon_neo'} for r in bars()]
    aliases = [{**r, 'date': r['date'].replace('T', ' ')[:19], 'adj_close': None} for r in rows]
    utc = {**rows[0], 'date': '2026-10-05T01:00:00Z'}
    out = normalized(aliases + rows + [utc])
    assert len(out) == 4 and sum(r['volume'] for r in out) == 80
    rows[1].update(high=101.5, close=101)
    aliases[1].update(high=101.5, close=101)
    assert evaluate_intraday_plan(plan(), aliases+rows, '2026-10-05T09:04:00+08:00')['execution_status'] == 'triggered'


def test_conflict_blocks_signals_and_partial_range_does_not_inspect_future():
    rows = bars()
    conflict = {**rows[0], 'close': 99}
    with pytest.raises(ValueError, match='衝突'):
        normalized(rows + [conflict])
    assert not evaluate_intraday_plan(plan(), rows+[conflict], '2026-10-05T09:04:00+08:00')['actionable_observation']
    sql_start, sql_end, low, high = query_bounds('2026-10-05', '2026-10-05 09:01:00')
    assert sql_start == '2026-10-04' and sql_end == '2026-10-06'
    assert len(select_range(rows, low, high)) == 2
    _, _, low, high = query_bounds('2026-10-05', '2026-10-05')
    assert len(select_range(rows, low, high)) == 4


def test_repair_preserves_conflicts_and_is_idempotent():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('repair', Path(__file__).resolve().parents[2] / 'scripts/repair_stock_minute_times.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    row = {**bars()[0], 'id': 1, 'source': 'fubon_neo'}
    alias = {**row, 'id': 2, 'date': '2026-10-05 09:00:00'}
    changes, conflicts = module.repair_plan([row, alias])
    assert changes == [{'keep_id': 2, 'date': alias['date'], 'remove_ids': [1]}] and not conflicts
    assert module.repair_plan([alias]) == ([], [])
    assert module.repair_plan([row, {**alias, 'volume': 99}]) == ([], [alias['date']])
