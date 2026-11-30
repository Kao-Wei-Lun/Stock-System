from datetime import datetime
from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from opportunity_queue import admit, select_plans
from opportunity_tracking import evaluate_intraday_plan, TZ
from opportunity_service import OpportunityService
from test_opportunity_tracking import bars, plan


def test_admission_is_frozen_after_restart_and_never_uses_precreation_bars(tmp_path):
    now = datetime(2026, 10, 5, 9, 1, 30, tzinfo=TZ)
    discovery = {'date': str(now.date()), 'as_of': now.isoformat(), 'items': [{'ticker': '2330.TW', 'price': 100}]}
    p = admit(tmp_path, discovery, now)[0]
    discovery['items'][0]['price'] = 200
    assert admit(tmp_path, discovery, now)[0] == p
    rows = bars(); rows[0].update(high=103, close=101)
    result = evaluate_intraday_plan(p, rows, '2026-10-05T09:04:00+08:00')
    assert not result['events'] and result['quality'] == 'current'
    rows[2].update(high=101, close=101)
    result = evaluate_intraday_plan(p, rows, '2026-10-05T09:04:00+08:00')
    assert result['events'][0]['bar_time'].endswith('09:02:00+08:00')
    assert not result['actionable_observation']


def test_queue_reserves_new_slots_deduplicates_and_removes_terminal():
    old = [{**plan(), 'ticker': str(i), 'plan_id': str(i)} for i in range(30)]
    fresh = [{**p, 'ticker': 'new'+p['ticker'], 'plan_id': 'new'+p['plan_id'], 'created_at': '2026-10-05T09:00:00+08:00'} for p in old[:10]]
    selected, queue = select_plans(old+[old[0]], fresh, [{'plan_id': '0', 'execution_status': 'invalidated'}], datetime(2026,10,5,tzinfo=TZ), lambda *_: ['2026-10-05'])
    assert len(selected) == len({p['ticker'] for p in selected}) == 20
    assert sum(bool(p.get('created_at')) for p in selected) == 8
    assert '0' not in {p['plan_id'] for p in selected}


@pytest.mark.anyio
async def test_production_evaluation_does_not_wait_for_fetches(tmp_path):
    fetch = AsyncMock(side_effect=TimeoutError)
    service = OpportunityService(SimpleNamespace(), SimpleNamespace(fetch_and_store=fetch), tmp_path, pipeline_mode=True)
    await service.evaluate(datetime(2026,10,5,9,4,tzinfo=TZ))
    fetch.assert_not_awaited()
    assert service.snapshot('2026-10-05')['pipeline']['evaluation']['status'] == 'complete'


@pytest.mark.anyio
async def test_minute_collection_deduplicates_plans_and_favors_candles(tmp_path, monkeypatch):
    fetch = AsyncMock(return_value=1)
    reference = AsyncMock(side_effect=TimeoutError)
    service = OpportunityService(SimpleNamespace(), SimpleNamespace(fetch_and_store=fetch), tmp_path, pipeline_mode=True)
    service.stock_plans = SimpleNamespace(ingestion=SimpleNamespace(reference=SimpleNamespace(session=reference)))
    monkeypatch.setattr(service, '_select', lambda now: ([
        {'ticker': '2330.TW'},
        {'ticker': '2330.TW', 'schema_version': 'stock-observation-plan-v1'},
    ], []))
    await service.collect_minutes(datetime(2026, 10, 5, 9, 4, tzinfo=TZ))
    fetch.assert_awaited_once_with('2330.TW', period='1d', interval='1m', include_info=False)
    reference.assert_awaited_once()
    assert service._health['minutes']['failures'] == [
        {'ticker': '2330.TW', 'reason': 'TimeoutError', 'operation': 'reference'},
    ]


def test_terminal_plan_stays_removed_after_empty_round_and_restart(tmp_path, monkeypatch):
    from opportunity_tracking import persist_snapshot
    now = datetime(2026, 10, 5, 9, 4, tzinfo=TZ)
    rejected = {**plan(), 'execution_status': 'too_extended', 'events': [], 'quality': 'current'}
    persist_snapshot(tmp_path, [rejected], now)
    persist_snapshot(tmp_path, [], now)
    monkeypatch.setattr('opportunity_service.load_frozen_plans', lambda *_: [plan()])
    restarted = OpportunityService(None, None, tmp_path, pipeline_mode=True)
    selected, queue = restarted._select(now)
    assert selected == [] and queue == []
