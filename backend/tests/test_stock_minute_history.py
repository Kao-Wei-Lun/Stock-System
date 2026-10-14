from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from stock_minute_history import validated_minutes, backfill_minutes


def payload():
    return {'symbol':'2330','market':'TSE','timeframe':'1','data':[
        {'date':'2026-10-12T09:00:00+08:00','open':100,'high':102,'low':99,'close':101,'volume':12}]}


def test_history_strict_identity_price_time_and_conflict():
    p=payload();args=('2330.TW',date(2026,10,12),date(2026,10,12))
    assert validated_minutes(p,*args)[0]['source']=='fubon_neo'
    for patch in ({'market':'OTC'},{'timeframe':'D'},{'symbol':'2317'}):
        with pytest.raises(ValueError):validated_minutes({**p,**patch},*args)
    for patch in ({'date':'2026-10-12T09:00:00'},{'high':50},{'volume':float('nan')},{'date':'2026-10-13T09:00:00+08:00'}):
        with pytest.raises(ValueError):validated_minutes({**p,'data':[{**p['data'][0],**patch}]},*args)
    with pytest.raises(ValueError):validated_minutes({**p,'data':p['data']+[{**p['data'][0],'close':100}]},*args)
    assert validated_minutes({**p,'symbol':'00683L'},'00683L.TW',args[1],args[2])


@pytest.mark.anyio
async def test_backfill_is_missing_only_and_bounded():
    manager=SimpleNamespace(fetch_stock_historical_candles=AsyncMock(return_value=payload()))
    db=SimpleNamespace(get_ohlcv_range=AsyncMock(return_value=[{'date':'2026-10-12 09:00:00','source':'other'}]),upsert_ohlcv_batch=AsyncMock(return_value=1))
    result=await backfill_minutes(manager,db,'2330.TW','2026-10-12','2026-10-12',today=date(2026,10,15))
    assert result['preserved']==1 and result['inserted']==0
    db.upsert_ohlcv_batch.assert_not_awaited()
    db.get_ohlcv_range.return_value=[]
    assert (await backfill_minutes(manager,db,'2330.TW','2026-10-12','2026-10-12',today=date(2026,10,15)))['inserted']==1
    with pytest.raises(ValueError):await backfill_minutes(manager,db,'2330.TW','2026-10-01','2026-10-15',today=date(2026,10,15))


def test_manual_backfill_api_validates_ticker_and_records_audit(client,monkeypatch,tmp_path):
    import providers
    monkeypatch.setattr(providers.opportunity_service,'log_dir',tmp_path)
    method=AsyncMock(return_value={'inserted':2,'preserved':1})
    monkeypatch.setattr(providers.fetcher,'backfill_stock_minutes',method)
    assert client.post('/api/strategy-tools/minute-backfill',json={'ticker':'../x','start':'2026-10-12','end':'2026-10-13'}).status_code==422
    r=client.post('/api/strategy-tools/minute-backfill',json={'ticker':'2330.TW','start':'2026-10-12','end':'2026-10-13'})
    assert r.status_code==200 and r.json()['inserted']==2
    assert list((tmp_path/'minute_backfill').rglob('2330.TW-*.json'))
