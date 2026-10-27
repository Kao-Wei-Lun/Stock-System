import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def test_fixed_cadence_skips_overrun_and_keeps_legacy_loop(monkeypatch):
    import scheduler
    real_run = asyncio.run
    async def run(fixed):
        clock = [0.0]
        starts = []
        async def sleep(delay):
            clock[0] += delay
        async def work():
            starts.append(clock[0])
            if len(starts) == 4:
                raise asyncio.CancelledError
            clock[0] += [2, 70, 3][len(starts)-1]
            if len(starts) == 2:
                raise TimeoutError('bounded provider failure')
        monkeypatch.setattr(scheduler, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
        monkeypatch.setattr(scheduler, 'asyncio', SimpleNamespace(sleep=sleep))
        with pytest.raises(asyncio.CancelledError):
            await scheduler.alert_evaluator_loop(work, 60, startup_delay_seconds=0, fixed_cadence=fixed)
        return starts
    assert real_run(run(True)) == [0, 60, 180, 240]
    assert real_run(run(False)) == [0, 62, 192, 255]


@pytest.mark.anyio
async def test_live_collection_uses_receive_clock_but_replay_keeps_explicit_clock(monkeypatch, tmp_path):
    import opportunity_service as module
    from capital_flow import CapitalFlowService
    start = datetime.fromisoformat('2026-10-21T10:00:00+08:00')
    clock = [start]
    class Clock:
        @staticmethod
        def now(tz):
            return clock[0]
    monkeypatch.setattr(module, 'datetime', Clock)
    async def fetch(market):
        clock[0] = start + timedelta(seconds=2)
        return {'market': market, 'date': str(start.date()), 'time': '100001', 'data': []}
    service = module.OpportunityService(
        SimpleNamespace(list_tw_equity_universe=AsyncMock(return_value=[])), None, tmp_path,
        snapshot_provider=SimpleNamespace(fetch_snapshot=fetch), capital_flow=CapitalFlowService(tmp_path))
    await service.refresh_market()
    assert service.capital_flow.latest['source_errors'] == []
    assert service._breadth['as_of'] == clock[0].isoformat()
    assert service._breadth['collection']['requested_at'] == start.isoformat()
    assert service._breadth['collection']['received_at']['TSE'] == clock[0].isoformat()
    # A genuine source later than the explicit historical clock remains rejected.
    await service.refresh_market(start)
    assert service.capital_flow.latest['source_errors'] == ['TSE', 'OTC']


@pytest.mark.anyio
async def test_sampling_cache_is_fresh_and_concurrent_readers_share_request(monkeypatch):
    import fubon_market_snapshot_provider as module
    clock = [0.0]
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    async def fetch(**kwargs):
        await asyncio.sleep(0)
        return {'date': '2026-10-21', 'time': '100000', 'data': []}
    manager = SimpleNamespace(fetch_stock_snapshot_quotes=AsyncMock(side_effect=fetch))
    provider = module.FubonMarketSnapshotProvider(manager)
    await provider.fetch_snapshot('TSE')
    clock[0] = 59
    await provider.fetch_snapshot('TSE')
    assert manager.fetch_stock_snapshot_quotes.await_count == 1
    await asyncio.gather(*(provider.fetch_snapshot('TSE', max_age_seconds=30) for _ in range(5)))
    assert manager.fetch_stock_snapshot_quotes.await_count == 2
    clock[0] = 61
    await provider.fetch_snapshot('TSE', max_age_seconds=30)
    assert manager.fetch_stock_snapshot_quotes.await_count == 2
