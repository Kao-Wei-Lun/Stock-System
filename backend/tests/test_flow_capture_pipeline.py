import asyncio
from datetime import datetime,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from capital_flow import CapitalFlowService
from opportunity_service import OpportunityService
from stock_bar_time import TZ


@pytest.mark.anyio
async def test_slow_analysis_does_not_delay_durable_capture(monkeypatch,tmp_path):
    import opportunity_service as module
    stamp=datetime(2026,10,12,10,tzinfo=TZ)
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return stamp
    monkeypatch.setattr(module,'datetime',Clock)
    db=SimpleNamespace(list_tw_equity_universe=AsyncMock(return_value=[]),get_tw_day_exclusions=AsyncMock(return_value={}))
    async def fetch(market):
        return {'market':market,'date':str(stamp.date()),'time':stamp.strftime('%H%M%S'),'data':[]}
    service=OpportunityService(db,None,tmp_path,snapshot_provider=SimpleNamespace(fetch_snapshot=fetch),
                               pipeline_mode=True,capital_flow=CapitalFlowService(tmp_path))
    gate,entered=asyncio.Event(),asyncio.Event();analysed=[]
    async def blocked(work):
        analysed.append(work[1]);entered.set();await gate.wait()
    monkeypatch.setattr(service,'_analyse_flow',blocked)
    try:
        await asyncio.wait_for(service.collect_market_breadth(),1)
        await asyncio.wait_for(entered.wait(),1)
        for _ in range(2):
            stamp+=timedelta(minutes=1)
            await asyncio.wait_for(service.collect_market_breadth(),1)
        assert len(list((tmp_path/'flow_snapshots/2026-10-12').glob('*.json')))==6
        assert service._flow_coalesced==1
        gate.set();await asyncio.wait_for(service._flow_task,1)
        assert len(analysed)==2 and analysed[-1]==stamp
    finally:
        gate.set()
        if service._flow_task:await service._flow_task
