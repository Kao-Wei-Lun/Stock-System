from datetime import datetime, date
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from stock_minute_history import backfill_minutes, TZ, MinuteDataError, minute_failure


def source(day, at='09:00'):
    return {'symbol':'2330','market':'TSE','timeframe':'1','data':[
        {'date':f'{day}T{at}:00+08:00','open':100,'high':101,'low':99,'close':100,'volume':3}]}


def setup():
    return (SimpleNamespace(fetch_stock_historical_candles=AsyncMock(return_value=source('2026-10-26'))),
            SimpleNamespace(fetch_stock_intraday_candles=AsyncMock(return_value=source('2026-10-27'))),
            SimpleNamespace(get_ohlcv_range=AsyncMock(return_value=[]),upsert_ohlcv_batch=AsyncMock(return_value=2)))


@pytest.mark.anyio
async def test_cross_today_routes_separately_and_does_not_claim_complete():
    h,i,db=setup()
    r=await backfill_minutes(h,db,'2330.TW','2026-10-26','2026-10-27',
        now=datetime(2026,10,27,12,tzinfo=TZ),intraday_manager=i,sessions=lambda d:{'status':'open'})
    assert [q['route'] for q in r['requests']]==['historical','intraday']
    assert h.fetch_stock_historical_candles.call_args.kwargs['to_date']=='2026-10-26'
    assert r['status']=='partial' and r['received']==2


@pytest.mark.anyio
async def test_today_finalization_has_clock_guard_and_filters_open_bar():
    h,i,db=setup();i.fetch_stock_intraday_candles.return_value=source('2026-10-27','12:00')
    r=await backfill_minutes(h,db,'2330.TW','2026-10-27','2026-10-27',
        now=datetime(2026,10,27,12,0,30,tzinfo=TZ),intraday_manager=i,finalize=True,sessions=lambda d:{'status':'open'})
    assert r['received']==0
    h.fetch_stock_historical_candles.assert_not_awaited()
    h.fetch_stock_historical_candles.return_value=source('2026-10-27')
    r=await backfill_minutes(h,db,'2330.TW','2026-10-27','2026-10-27',
        now=datetime(2026,10,27,16,35,tzinfo=TZ),finalize=True,sessions=lambda d:{'status':'open'})
    assert r['requests'][0]['route']=='historical' and r['status']=='partial'


@pytest.mark.anyio
async def test_closed_dates_do_not_request_and_unknown_calendar_blocks():
    h,i,db=setup()
    r=await backfill_minutes(h,db,'2330.TW','2026-10-26','2026-10-26',
        today=date(2026,10,27),sessions=lambda d:{'status':'closed'})
    assert r['reason_code']=='non_trading_date'
    h.fetch_stock_historical_candles.assert_not_awaited()
    with pytest.raises(MinuteDataError,match='calendar_unavailable'):
        await backfill_minutes(h,db,'2330.TW','2026-10-26','2026-10-26',today=date(2026,10,27),sessions=lambda d:{'status':'unknown'})


def test_safe_errors_do_not_store_secret_and_404_remains_unknown():
    class Error(Exception): status_code=404
    assert minute_failure(Error('private API key'))=={'reason_code':'not_found_unknown','error_type':'Error','http_status':404}
    assert minute_failure(MinuteDataError('invalid_request_range'))['reason_code']=='invalid_request_range'
