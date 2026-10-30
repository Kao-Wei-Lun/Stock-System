import asyncio,json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from stock_minute_capability import verify_history
from test_sparse_contract import payloads


def fixture(tmp_path):
    async def provider(symbol,**kw):return payloads(kw['from_date'])[0 if kw['timeframe']=='1' else 1]
    path=tmp_path/'contracts.json'
    return SimpleNamespace(folder=tmp_path,lock=asyncio.Lock(),budget=None,
        provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock(side_effect=provider)),
        storage_status=AsyncMock(return_value={'allowed':True}),contract_path=path,
        contracts=lambda:json.loads(path.read_text())['contracts'] if path.exists() else {})


@pytest.mark.anyio
async def test_batch_is_six_requests_max_and_resumable_without_network(tmp_path):
    s=fixture(tmp_path);days=['2026-10-27','2026-10-28','2026-10-29']
    preview=await verify_history(s,'020000.TW',days)
    assert preview['estimated_requests']==6
    s.provider.fetch_stock_historical_candles.assert_not_awaited()
    result=await verify_history(s,'020000.TW',days,dry_run=False)
    assert result['status']=='verified' and result['requests']==6 and result['contract_activated']
    again=await verify_history(s,'020000.TW',days,dry_run=False)
    assert again['status']=='verified' and again['requests']==0
    assert s.provider.fetch_stock_historical_candles.await_count==6
    assert s.contracts()['TSE:etn']['qualified_dates']==days


@pytest.mark.anyio
async def test_failed_second_request_stops_batch_and_does_not_repeat_today(tmp_path):
    s=fixture(tmp_path);p=payloads('2026-10-27')[0]
    class Limited(Exception):status_code=429
    s.provider.fetch_stock_historical_candles.side_effect=[p,Limited('private')]
    days=['2026-10-27','2026-10-28','2026-10-29']
    result=await verify_history(s,'020000.TW',days,dry_run=False)
    assert result['status']=='blocked' and result['reason']=='rate_limited' and result['requests']==2
    again=await verify_history(s,'020000.TW',days,dry_run=False)
    assert again['reason']=='request_already_attempted_today' and again['requests']==0
    assert not s.contracts() and s.provider.fetch_stock_historical_candles.await_count==2


@pytest.mark.anyio
async def test_duplicate_dates_rejected_and_ambiguous_data_not_promoted(tmp_path):
    s=fixture(tmp_path)
    with pytest.raises(ValueError,match='distinct'):await verify_history(s,'020000.TW',['2026-10-27']*3)
    async def ambiguous(symbol,**kw):
        p=payloads(kw['from_date'])[0 if kw['timeframe']=='1' else 1]
        for r,m in zip(p['data'],(5,10,15)):r['date']=f"{kw['from_date']}T09:{m:02}:00+08:00"
        return p
    s.provider.fetch_stock_historical_candles.side_effect=ambiguous
    result=await verify_history(s,'020000.TW',['2026-10-27','2026-10-28','2026-10-29'],dry_run=False)
    assert result['status']=='blocked' and result['requests']==2 and not s.contracts()
