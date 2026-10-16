from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from stock_bar_time import TZ
from report_data_repair import ReportDataRepair
from opportunity_queue import save_json


@pytest.mark.anyio
async def test_repair_does_not_run_during_session_or_claim_fallback_is_complete(tmp_path):
    save_json(tmp_path/'trade_plans/plans_2026-10-15.json',{'plans':[{'ticker':'2330.TW','plan_id':'p','setup_id':'p','signal_date':'2026-10-15'}]})
    db=SimpleNamespace(get_recent_ohlcv_rows=AsyncMock(return_value=[]))
    fetcher=SimpleNamespace(fetch_and_store=AsyncMock(return_value=0))
    chips=SimpleNamespace(sync_ticker_snapshot=AsyncMock(return_value={'snapshot_date':'2026-10-14'}))
    service=ReportDataRepair(db,fetcher,chips,tmp_path)
    await service.refresh(datetime(2026,10,16,10,tzinfo=TZ))
    fetcher.fetch_and_store.assert_not_awaited()
    for _ in range(4):await service.refresh(datetime(2026,10,16,8,tzinfo=TZ))
    assert fetcher.fetch_and_store.await_count==3 and chips.sync_ticker_snapshot.await_count==3
