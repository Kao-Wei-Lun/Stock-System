from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from capital_flow import window_delta
from market_coverage import build_coverage, read_coverage, save_coverage, present_coverage

NOW=datetime.fromisoformat('2026-10-21T10:00:00+08:00')


def frames():
    rows={str(i):{'ticker':str(i),'instrument_type':'stock','sector':'電子','price':10,'trade_value':100} for i in range(7)}
    rows['etf']={**rows['0'],'ticker':'etf','instrument_type':'etf'}
    before={'event_time':(NOW-timedelta(minutes=1)).isoformat(),'rows':deepcopy(rows)}
    after={'event_time':NOW.isoformat(),'rows':deepcopy(rows)}
    for row in after['rows'].values():row['trade_value']=200
    after['rows']['1']['trade_value']=50
    after['rows']['2']['trade_value']=None
    before['rows']['3']['is_trial']=True
    after['rows']['4']['sector']='新分類'
    before['rows'].pop('5')
    return [before,after]


def payloads():
    window=window_delta(frames(),1)
    flow={'source_cutoffs':{m:NOW.isoformat() for m in ('TSE','OTC')},
          'windows':{n:{'market_windows':{m:window for m in ('TSE','OTC')}} for n in ('1','5','15')}}
    breadth={'as_of':NOW.isoformat(),'markets':[
        {'market':m,'snapshot_date':str(NOW.date()),'snapshot_time':'100000','universe_count':10,
         'received_count':9,'valid_count':8,'unregistered_stock_count':1,'exclusions':[{'code':'missing_quote','reason':'缺少報價','count':1}]}
        for m in ('TSE','OTC')], 'dated_eligibility':{'exclusions':[{'ticker':'9999.TW','reason':'suspended'}]}}
    return flow,breadth


def test_rejections_reconcile_and_stock_denominator_excludes_etf():
    result=window_delta(frames(),1)
    assert result['coverage_by_type']['stock']=={'expected':7,'valid':2,'unavailable':5}
    assert result['coverage_by_type']['etf']['valid']==1
    assert result['reason_counts']=={'missing_member':1,'amount_decreased':1,'invalid_amount':1,'trial':1,'classification_changed':1}
    assert sum(result['reason_counts'].values())+result['valid']==result['expected']


def test_warming_and_gaps_preserve_observed_denominator():
    assert window_delta(frames()[-1:],5)['reason_counts']=={'missing_start':8}
    data=frames();data[0]['event_time']=(NOW-timedelta(minutes=5)).isoformat()
    result=window_delta(data,5)
    assert result['status']=='gap' and result['coverage_by_type']['stock']['valid']==0
    assert result['reason_counts']=={'snapshot_gap':8}


def test_roster_quote_and_source_window_denominators_are_separate():
    flow,breadth=payloads()
    result=build_coverage(flow,breadth,{},NOW)
    market=result['markets'][0]
    assert (market['expected_stocks'],market['received_stocks'],market['valid_quotes'])==(10,9,8)
    assert market['dated_excluded_count']==1
    assert market['quote_coverage_pct']==80
    assert market['windows']['5']['coverage_pct']==28.57
    assert result['status']=='partial'
    assert result['stream']['desired'] is None


def test_missing_legacy_fields_stay_unknown_and_never_claim_complete():
    flow,breadth=payloads();flow['windows']={}
    breadth['markets'][0].pop('received_count')
    breadth['markets'][1]['universe_count']=0
    result=build_coverage(flow,breadth,{},NOW)
    assert result['markets'][0]['received_stocks'] is None
    assert result['markets'][0]['windows']['5']['coverage_pct'] is None
    assert result['markets'][1]['expected_stocks'] is None
    assert result['status']!='available'


def test_delivery_counts_survive_presentation_and_archive_aging(tmp_path):
    flow,breadth=payloads()
    stream={'as_of':NOW.isoformat(),'health':{'subscriptions':{
        'received_tickers':['A','B','C'],'fresh_tickers':['A','B'],
        'freshness_seconds':30}}}
    result=build_coverage(flow,breadth,stream,NOW)
    assert result['stream']['received']==3
    assert result['stream']['fresh_count']==2
    assert result['stream']['fresh'] is True
    save_coverage(tmp_path,result)
    later=read_coverage(tmp_path,NOW+timedelta(minutes=4))
    assert later['stream']['fresh'] is False
    assert later['stream']['fresh_count']==2  # Sampling count, never a boolean.


def test_archive_clock_is_not_refreshed_on_read_and_closed_session_is_historical(tmp_path):
    flow,breadth=payloads();result=build_coverage(flow,breadth,{},NOW)
    save_coverage(tmp_path,result)
    later=read_coverage(tmp_path,NOW+timedelta(minutes=4))
    assert later['as_of']==NOW.isoformat() and later['stale'] and later['status']=='stale'
    assert not later['markets'][0]['windows']['5']['fresh']
    assert read_coverage(tmp_path,NOW.replace(hour=14))['status']=='historical'
    assert read_coverage(tmp_path/'empty',NOW)['status']=='waiting'


def test_future_source_is_not_fresh_and_zero_volume_is_valid_observation():
    flow,breadth=payloads();flow['source_cutoffs']['TSE']=(NOW+timedelta(seconds=1)).isoformat()
    result=build_coverage(flow,breadth,{},NOW)
    assert result['status']=='stale'
    data=frames();data[-1]['rows']['0']['trade_value']=100
    result=window_delta(data,1)
    assert next(r for r in result['items'] if r['ticker']=='0')['amount']==0


@pytest.mark.anyio
async def test_market_collection_archives_coverage_without_extra_provider_requests(tmp_path):
    from opportunity_service import OpportunityService
    from capital_flow import CapitalFlowService
    universe=[{'ticker':'2330.TW','symbol':'2330','market':'TSE','security_type':'EQUITY',
               'is_active':True,'is_etf':False,'latest_snapshot_date':str(NOW.date())}]
    db=SimpleNamespace(list_tw_equity_universe=AsyncMock(return_value=universe))
    provider=SimpleNamespace(fetch_snapshot=AsyncMock(side_effect=lambda m:{'market':m,'date':str(NOW.date()),'time':'100000',
        'data':[{'ticker':'2330.TW','symbol':'2330','market':'TSE','type':'EQUITY','price':10,'trade_value':100,'volume':1,'change_pct':1,'quote_timestamp':NOW.isoformat()}] if m=='TSE' else []}))
    service=OpportunityService(db,None,tmp_path,snapshot_provider=provider,capital_flow=CapitalFlowService(tmp_path))
    await service.collect_market_breadth(NOW)
    saved=read_coverage(tmp_path,NOW)
    assert saved['markets'][0]['received_stocks']==1
    assert saved['markets'][1]['expected_stocks'] is None
    assert provider.fetch_snapshot.await_count==2
    assert (tmp_path/'market_coverage'/'2026-10-21'/'1000.json').exists()
