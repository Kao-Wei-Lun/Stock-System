from datetime import datetime,timedelta
import asyncio
import pytest
from capital_flow import CapitalFlowService
from flow_reconstruction import reconstruct
from stock_bar_time import TZ


def capture(service,stamp,amount):
    service.capture({m:{'market':m,'date':str(stamp.date()),'time':stamp.strftime('%H%M%S'),
        'data':[{'ticker':t,'symbol':t.split('.')[0],'price':10,'trade_value':amount,'sector':'電子'}]}
        for m,t in [('TSE','2330.TW'),('OTC','6488.TWO')]},stamp)


def test_reconstruction_uses_actual_raw_history_and_never_writes_observed(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,5,9,tzinfo=TZ)
    for day in range(6):
        for minute in range(16):capture(service,start+timedelta(days=day,minutes=minute),100+minute*(200 if day==5 else 100))
    result=reconstruct(tmp_path,'2026-10-10','2026-10-10T09:15:40+08:00',save=True)
    assert result['as_of']=='2026-10-10T09:15:00+08:00'
    assert result['windows']['15']['valid']==2
    history=result['windows']['15']['items'][0]['same_time_history']
    assert history['sample_count']==5 and history['ratio']==2
    assert history['basis']=='research_reconstructed'
    assert not (tmp_path/'capital_flow').exists()
    assert (tmp_path/'flow_research/2026-10-10/reconstructed/0915.json').exists()


def test_missing_raw_middle_or_wrong_duration_never_interpolated(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,5,9,tzinfo=TZ)
    for minute in range(16):
        if minute!=8:capture(service,start+timedelta(minutes=minute),100+minute*100)
    result=reconstruct(tmp_path,'2026-10-05','2026-10-05T09:15:00+08:00')
    assert result['windows']['15']['valid']==0
    assert result['windows']['5']['valid']==2
    other=tmp_path/'phase';service=CapitalFlowService(other)
    for minute in range(16):capture(service,start+timedelta(minutes=minute,seconds=20 if minute<10 else 0),100+minute*100)
    result=reconstruct(other,'2026-10-05','2026-10-05T09:15:00+08:00')
    assert result['windows']['15']['valid']==0


def test_historical_source_time_can_be_after_reference_minute_label(tmp_path):
    service=CapitalFlowService(tmp_path)
    start=datetime(2026,10,5,9,tzinfo=TZ)
    for day in range(6):
        for minute in range(16):
            seconds=15 if day<5 else 0
            capture(service,start+timedelta(days=day,minutes=minute,seconds=seconds),100+minute*100)
    # The earlier dates have authentic observations 15 seconds later on the
    # clock. Their availability precedes the actual review date by days.
    result=reconstruct(tmp_path,'2026-10-10','2026-10-10T09:15:00+08:00')
    items=result['windows']['15']['items']
    assert len(items)==2
    assert all(row['same_time_history']['sample_count']==5 for row in items)
    assert result['windows']['15']['market_windows']['TSE']['end']=='2026-10-10T09:15:00+08:00'


@pytest.mark.anyio
async def test_background_reconstruction_is_single_flight(monkeypatch,tmp_path):
    from flow_reconstruction_jobs import request
    from flow_review import FlowReview
    import threading
    gate=threading.Event();calls=[]
    def slow(*args):
        calls.append(1);gate.wait(2)
        return {'status':'available','windows':{}}
    monkeypatch.setattr(FlowReview,'snapshot',slow)
    at=datetime(2026,10,5,9,15,tzinfo=TZ)
    try:
        first=await request(tmp_path,'2026-10-05',at)
        second=await request(tmp_path,'2026-10-05',at)
        assert first['status']==second['status']=='preparing'
        other=await request(tmp_path,'2026-10-05',at+timedelta(minutes=1))
        assert other['reason']=='reconstruction_busy'
        assert len(calls)==1
    finally:gate.set()
    await asyncio.sleep(.05)
    assert (await request(tmp_path,'2026-10-05',at))['status']=='available'
    assert (await request(tmp_path,'2026-10-05',at+timedelta(minutes=1)))['status']=='available'
    assert len(calls)==2
