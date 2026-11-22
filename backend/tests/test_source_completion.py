import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest


@pytest.mark.anyio
async def test_slow_macro_never_blocks_next_news_refresh(monkeypatch):
    from background_tasks import BackgroundTaskService
    from market_news_service import market_news_service
    gate=asyncio.Event()
    async def macro():
        await gate.wait()
        return []
    collector=AsyncMock(return_value={'run_counts':{},'status':'available'})
    monkeypatch.setattr(market_news_service,'refresh',collector)
    monkeypatch.setattr(market_news_service,'_task',None)
    s=BackgroundTaskService(db=Mock(),fetcher=Mock(),quote_provider=Mock(),
        macro_snapshot_provider=SimpleNamespace(sync_macro_snapshots=AsyncMock(side_effect=macro)),
        market_event_provider=Mock(),news_provider=Mock(),startup_download_tickers=[],
        startup_download_delay_seconds=0,latest_data_sync_period='1d',latest_data_sync_interval='1d')
    try:
        for _ in range(2):
            result=await asyncio.wait_for(s.sync_market_intelligence_snapshot(),3)
            assert result['macro_status']=='running'
        assert collector.await_count==2
        assert s.macro_snapshot_provider.sync_macro_snapshots.await_count==1
    finally:
        gate.set()
        if s._macro_task:await s._macro_task


@pytest.mark.anyio
async def test_source_deadline_preserves_other_publishers(tmp_path):
    from market_news_service import MarketNewsService
    s=MarketNewsService(tmp_path/'news.sqlite')
    async def stuck():await asyncio.Event().wait()
    s.register('stuck',stuck,label='stuck',markets=['TW'])
    s.collectors['stuck']['timeout_seconds']=.02
    s.register('next',AsyncMock(return_value=[]),label='next',markets=['TW'])
    result=await asyncio.wait_for(s.refresh(),2)
    assert result['run_counts']['failed']==1
    states=s.store.source_states()
    assert states['stuck']['status']=='failed'
    assert states['next']['status']=='no_results'


@pytest.mark.anyio
async def test_minute_capacity_is_coalesced_and_independent_of_default_pool(tmp_path,monkeypatch):
    from stock_minute_ingestion import MinuteIngestion
    loop=asyncio.get_running_loop();old=loop._default_executor
    executor=ThreadPoolExecutor(max_workers=1);loop.set_default_executor(executor)
    gate=threading.Event();blocked=loop.run_in_executor(None,gate.wait,3)
    db=SimpleNamespace(minute_storage_bytes=AsyncMock(return_value=10))
    service=MinuteIngestion(db,None,tmp_path)
    capacity=Mock(return_value={'allowed':True,'used_bytes':10,'budget_bytes':1000})
    monkeypatch.setattr(service,'capacity',capacity)
    try:
        results=await asyncio.wait_for(asyncio.gather(*[service.storage_status() for _ in range(5)]),1)
        assert all(r['used_pct']==2 for r in results)
        assert capacity.call_count==db.minute_storage_bytes.await_count==1
    finally:
        gate.set();await blocked;loop._default_executor=old;executor.shutdown()
