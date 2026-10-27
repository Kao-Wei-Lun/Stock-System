import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fubon_history_pool import StockCandleBudget, FubonHistoryPool
from history_quota_monitor import HistoryQuotaMonitor
from history_diagnostics import history_context
from fubon_data_fetcher import HybridDataFetcher


@pytest.mark.anyio
async def test_caller_timeout_keeps_inflight_lock_and_records_real_success(tmp_path):
    budget=StockCandleBudget()
    monitor=HistoryQuotaMonitor(FubonHistoryPool(lambda:{},budget),tmp_path/'quota')
    entered,release,second_entered=asyncio.Event(),asyncio.Event(),asyncio.Event()
    async def slow():
        entered.set()
        await release.wait()
        return {'data':[]}
    async def other():
        second_entered.set()
        return {'data':[]}
    with history_context(caller='intraday_observation'):
        caller=asyncio.create_task(budget.run(slow,account_id=8))
    await entered.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):await caller
    assert budget.activity()['abandoned_inflight_requests']==1
    second=asyncio.create_task(budget.run(other,account_id=4))
    await asyncio.sleep(.01)
    assert not second_entered.is_set()
    release.set()
    await second
    events=list(monitor.events)
    assert sum(e['event_kind']=='caller_cancelled' for e in events)==1
    assert sum(e['event_kind']=='request_completed' and e['outcome']=='success' for e in events)==2
    assert monitor.totals[(8,'requests')]==1
    assert monitor.totals[(8,'success')]==1
    assert monitor.totals[(8,'caller_cancelled')]==1
    assert budget.activity()['inflight_requests']==0


@pytest.mark.anyio
async def test_abandoned_sdk_429_still_imposes_global_cooldown():
    budget=StockCandleBudget();events=[];budget.observer=events.append
    entered,release=asyncio.Event(),asyncio.Event()
    async def slow():
        entered.set()
        await release.wait()
        raise RuntimeError('Status: 429')
    caller=asyncio.create_task(budget.run(slow,account_id=1))
    await entered.wait();caller.cancel()
    with pytest.raises(asyncio.CancelledError):await caller
    release.set()
    for _ in range(100):
        if not budget.activity()['inflight_requests']:break
        await asyncio.sleep(.001)
    assert budget.cooldown_seconds>59
    assert budget.rate_limit_count==1
    assert [e['outcome'] for e in events]==['cancelled','rate_limited']


@pytest.mark.anyio
async def test_quota_wait_cancellation_is_not_a_physical_request(tmp_path):
    budget=StockCandleBudget();budget._next_at=__import__('time').monotonic()+30
    monitor=HistoryQuotaMonitor(FubonHistoryPool(lambda:{},budget),tmp_path/'quota')
    request=AsyncMock()
    caller=asyncio.create_task(budget.run(request,account_id=4))
    await asyncio.sleep(.01);caller.cancel()
    with pytest.raises(asyncio.CancelledError):await caller
    await asyncio.sleep(0)
    request.assert_not_awaited()
    assert monitor.totals[(4,'requests')]==0
    assert monitor.totals[(4,'queue_cancelled')]==1


@pytest.mark.anyio
async def test_explicit_deadline_is_distinct_from_manual_cancellation():
    budget=StockCandleBudget();events=[];budget.observer=events.append
    budget._next_at=__import__('time').monotonic()+30
    with history_context(caller='intraday_observation',timeout_seconds=.01):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(budget.run(AsyncMock(),account_id=8),.01)
    assert events[0]['event_kind']=='queue_cancelled'
    assert events[0]['error_category']=='caller_timeout'


@pytest.mark.anyio
async def test_negative_cache_is_exact_bounded_expiring_and_forceable(monkeypatch):
    import fubon_data_fetcher as module
    clock=[100.]
    monkeypatch.setattr(module,'time',SimpleNamespace(monotonic=lambda:clock[0]))
    provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock(side_effect=RuntimeError('Status: 404')))
    fetcher=HybridDataFetcher(None,provider)
    kwargs=dict(from_date='2026-10-20',to_date='2026-10-22',timeframe='D',adjusted=True,sort='asc')
    async def fetch(**updates):
        return await fetcher._fetch_fubon_historical_candle_chunk('2330',**{**kwargs,**updates})
    assert await fetch() is None
    assert await fetch() is None
    assert provider.fetch_stock_historical_candles.await_count==1
    await fetch(to_date='2026-10-27')
    assert provider.fetch_stock_historical_candles.await_count==2
    with history_context(force=True):
        await fetch()
    assert provider.fetch_stock_historical_candles.await_count==3
    clock[0]+=3601
    await fetch()
    assert provider.fetch_stock_historical_candles.await_count==4
    for index in range(520):
        await fetcher._fetch_fubon_historical_candle_chunk(str(index),**kwargs)
    assert len(fetcher._empty_history_chunks)==512
    # Unknown/temporary errors are never cached as an empty market interval.
    provider.fetch_stock_historical_candles.side_effect=TimeoutError()
    for _ in range(2):
        with pytest.raises(TimeoutError):await fetch(timeframe='W')
