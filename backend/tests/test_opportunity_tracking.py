from datetime import datetime, timedelta
import json
import asyncio
from types import SimpleNamespace

import pytest

from opportunity_tracking import evaluate_intraday_plan, load_frozen_plans, persist_snapshot, read_opportunity_snapshot, TZ
from opportunity_service import OpportunityService


def plan():
    return dict(plan_id='p1', setup_id='s1', ticker='2330.TW', signal_date='2026-10-02',
                entry_trigger=101, max_entry_price=102, stop_price=98, expiry_trading_bars=3,
                strategy_id='stock_trend_pullback')


def test_prior_session_is_available_for_review_without_current_observations(tmp_path):
    service = OpportunityService(None,None,tmp_path)
    previous = datetime(2026,11,20,13,35,tzinfo=TZ)
    current = datetime(2026,11,23,8,50,tzinfo=TZ)
    row = {**plan(),'execution_status':'triggered','actionable_observation':True,'events':[]}
    persist_snapshot(tmp_path,[row],previous)
    preopen = service.snapshot(now=current)
    assert preopen['display_state']=='preopen' and preopen['items']==[]
    assert preopen['previous_session']['date']=='2026-11-20'
    archive = service.snapshot('2026-11-20',now=current)
    assert archive['display_state']=='historical' and not archive['items'][0]['actionable_observation']


def test_snapshot_preserves_database_status_dates_without_stalling(tmp_path):
    now = datetime(2026, 10, 16, 9, 25, tzinfo=TZ)
    evidence = {'status': 'partial', 'dated_eligibility': {
        'exclusions': [{'ticker': '1234.TW', 'effective_from': now.date()}],
        'status_sources': [{'fetched_at': now}]}}
    persist_snapshot(tmp_path, [], now, market_breadth=evidence)
    saved = read_opportunity_snapshot(tmp_path, str(now.date()))
    dated = saved['market_breadth']['dated_eligibility']
    assert saved['as_of'] == now.isoformat()
    assert dated['exclusions'][0]['effective_from'] == '2026-10-16'
    assert dated['status_sources'][0]['fetched_at'] == now.isoformat()
    with pytest.raises(TypeError):
        persist_snapshot(tmp_path, [], now, market_breadth={'unexpected': object()})
    assert read_opportunity_snapshot(tmp_path, str(now.date())) == saved


@pytest.mark.anyio
async def test_historical_backfill_is_separate_bounded_and_persistently_deduplicated(tmp_path,monkeypatch):
    from unittest.mock import AsyncMock
    import opportunity_service
    monkeypatch.setattr(opportunity_service,'load_frozen_plans',lambda *_:[plan(),plan()])
    fetcher=SimpleNamespace(backfill_stock_minutes=AsyncMock(return_value={'inserted':5}))
    service=OpportunityService(None,fetcher,tmp_path)
    now=datetime(2026,10,15,8,tzinfo=TZ)
    assert await service.backfill_plan_history(now)==1
    restarted=OpportunityService(None,fetcher,tmp_path)
    assert await restarted.backfill_plan_history(now)==0
    fetcher.backfill_stock_minutes.assert_awaited_once()


def bars(count=4):
    start = datetime(2026, 10, 5, 9, tzinfo=TZ)
    return [dict(date=(start + timedelta(minutes=i)).isoformat(), open=100, high=100.5,
                 low=99, close=100, volume=20) for i in range(count)]


def test_completed_bar_only_and_then_invalidation():
    rows = bars()
    rows[1].update(high=101.5, close=101)
    rows[2].update(low=97, close=98)
    before = evaluate_intraday_plan(plan(), rows, '2026-10-05T09:01:30+08:00')
    assert before['events'] == []
    result = evaluate_intraday_plan(plan(), rows, '2026-10-05T09:04:00+08:00')
    assert [e['status'] for e in result['events']] == ['triggered', 'invalidated']
    assert 'net_pnl' not in result


@pytest.mark.parametrize('mode,status', [('gap','data_unavailable'), ('stale','data_unavailable'), ('ambiguous','ambiguous'), ('chase','too_extended')])
def test_unreliable_or_unfillable_conditions(mode, status):
    rows = bars()
    now = '2026-10-05T09:04:00+08:00'
    if mode == 'gap':
        rows.pop(1); rows[1]['high'] = 102
    elif mode == 'stale':
        now = '2026-10-05T09:15:00+08:00'
    elif mode == 'ambiguous':
        rows[1].update(high=102, low=97)
    else:
        rows[1].update(open=103, high=104, low=102, close=103)
    result = evaluate_intraday_plan(plan(), rows, now)
    assert result['execution_status'] == status
    assert not result['actionable_observation']


def test_persist_is_deduplicated_after_restart_and_tracks_delays(tmp_path):
    rows = bars(); rows[1].update(high=101.5, close=101)
    result = evaluate_intraday_plan(plan(), rows, '2026-10-05T09:04:00+08:00')
    first = persist_snapshot(tmp_path, [result], '2026-10-05T09:10:00+08:00')
    second = persist_snapshot(tmp_path, [result], '2026-10-05T09:11:00+08:00')
    assert first['new_events'] == 1 and second['new_events'] == 0
    assert len(read_opportunity_snapshot(tmp_path, '2026-10-05')['events']) == 1
    assert second['events'][0]['delayed_observation']


def test_today_plan_never_uses_same_day_hindsight():
    p = {**plan(), 'signal_date': '2026-10-05'}
    assert evaluate_intraday_plan(p, bars(), '2026-10-05T09:04:00+08:00')['execution_status'] == 'not_eligible'


def test_missing_opening_bar_cannot_confirm_breakout():
    rows = bars()[1:]; rows[0]['high'] = 102
    result = evaluate_intraday_plan(plan(), rows, '2026-10-05T09:04:00+08:00')
    assert result['quality'] == 'gap' and not result['events']


def test_touch_without_close_confirmation_and_post_trigger_chase():
    rows = bars(); rows[1]['high'] = 101.5
    assert not evaluate_intraday_plan(plan(), rows, '2026-10-05T09:04:00+08:00')['events']
    rows[1]['close'] = 101
    rows[2].update(open=101, high=104, low=100, close=103)
    result = evaluate_intraday_plan(plan(), rows, '2026-10-05T09:04:00+08:00')
    assert [e['status'] for e in result['events']] == ['triggered', 'too_extended']
    assert not result['actionable_observation']


def test_revised_history_never_erases_old_events(tmp_path):
    rows = bars(); rows[1].update(high=101.5, close=101)
    first = evaluate_intraday_plan(plan(), rows, '2026-10-05T09:04:00+08:00')
    persist_snapshot(tmp_path, [first], '2026-10-05T09:04:00+08:00')
    revised = evaluate_intraday_plan(plan(), bars(), '2026-10-05T09:04:00+08:00')
    result = persist_snapshot(tmp_path, [revised], '2026-10-05T09:05:00+08:00')
    assert len(result['events']) == 1
    assert result['items'][0]['quality'] == 'revised'
    assert not result['items'][0]['actionable_observation']


def test_service_uses_existing_bars_on_provider_failure(tmp_path):
    folder = tmp_path / 'trade_plans'; folder.mkdir()
    (folder / 'plans_2026-10-02.json').write_text(json.dumps({'plans': [plan()]}))
    calls = []
    async def fetch(*args, **kwargs):
        raise TimeoutError()
    async def get_rows(*args, **kwargs):
        calls.append(kwargs['interval'])
        return bars() if kwargs['interval'] == '1m' else []
    service = OpportunityService(SimpleNamespace(get_ohlcv_range=get_rows), SimpleNamespace(fetch_and_store=fetch), tmp_path)
    asyncio.run(service.evaluate(datetime(2026, 10, 5, 9, 4, tzinfo=TZ)))
    assert calls == ['1m', '1d']
    assert service.snapshot('2026-10-05')['items'][0]['quality'] == 'current'
    assert service.snapshot('2026-10-05')['items'][0]['same_time_volume_ratio'] is None


def test_service_reuses_history_per_ticker_and_persists_context(tmp_path):
    folder = tmp_path / 'trade_plans'; folder.mkdir()
    (folder / 'plans_2026-10-02.json').write_text(json.dumps({'plans': [plan(), {**plan(), 'plan_id': 'p2', 'setup_id': 's2'}]}))
    requests = []
    history = []
    days = ['2026-09-28', '2026-09-29', '2026-09-30', '2026-10-01', '2026-10-02']
    for day in days + ['2026-10-05']:
        history.extend({**row, 'date': day + row['date'][10:], 'source': 'fubon_neo',
                        'volume': 40 if day == '2026-10-05' else 20} for row in bars())
    async def fetch(*args, **kwargs): requests.append('fetch')
    async def get_rows(ticker, start, end, **kwargs):
        requests.append(kwargs['interval'])
        assert start <= '2026-09-28'
        return history if kwargs['interval'] == '1m' else [dict(date=d, close=99) for d in days]
    service = OpportunityService(SimpleNamespace(get_ohlcv_range=get_rows), SimpleNamespace(fetch_and_store=fetch), tmp_path)
    asyncio.run(service.evaluate(datetime(2026, 10, 5, 9, 4, tzinfo=TZ)))
    snapshot = service.snapshot('2026-10-05')
    assert requests == ['fetch', '1m', '1d']
    assert all(item['same_time_volume_ratio'] == 2 for item in snapshot['items'])
    assert snapshot['watchlist_breadth']['total_count'] == 1
    assert snapshot['watchlist_breadth']['up'] == 1


def test_api_is_read_only_and_validates_dates(client, monkeypatch):
    import routers.alerts as route
    monkeypatch.setattr(route.opportunity_service, 'snapshot', lambda day: {'date': day, 'items': []})
    assert client.get('/api/opportunities?report_date=2026-10-05').json()['date'] == '2026-10-05'
    assert client.get('/api/opportunities?report_date=bad').status_code == 422


def test_market_breadth_runs_without_plans_and_failure_replaces_old_data(tmp_path):
    from test_market_breadth import fixture, NOW
    universe, snapshots = fixture()
    calls = []
    failed = set()
    async def list_universe(**kwargs):
        calls.append(kwargs)
        if 'universe' in failed:
            raise TimeoutError('private details must not enter reports')
        return universe
    async def fetch_snapshot(market):
        calls.append(market)
        if market in failed:
            raise TimeoutError('private details must not enter reports')
        return snapshots[market]
    service = OpportunityService(SimpleNamespace(list_tw_equity_universe=list_universe), None, tmp_path,
                                 snapshot_provider=SimpleNamespace(fetch_snapshot=fetch_snapshot))
    asyncio.run(service.evaluate(NOW))
    first = service.snapshot('2026-10-12')
    assert first['items'] == [] and first['status'] == 'awaiting_plans'
    assert first['market_breadth']['valid_count'] == 3
    assert len(calls) == 3 and 'limit' not in calls[0]
    failed.add('OTC')
    asyncio.run(service.evaluate(NOW))
    partial = service.snapshot('2026-10-12')['market_breadth']
    assert partial['status'] == 'partial' and partial['valid_count'] == 2
    assert partial['source_errors'] == [{'component': 'OTC', 'error_type': 'TimeoutError'}]
    failed.add('universe')
    asyncio.run(service.evaluate(NOW))
    last = service.snapshot('2026-10-12')['market_breadth']
    assert last['valid_count'] == 0 and last['coverage_pct'] is None
    assert 'private details' not in json.dumps(last)
    calls.clear()
    asyncio.run(service.evaluate(datetime(2026, 10, 9, 10, tzinfo=TZ)))
    assert calls == []  # Calendar still governs the scheduled workflow.
