from datetime import datetime,timedelta
import json
from capital_flow import CapitalFlowService
from opportunity_tracking import TZ
from opportunity_queue import save_json
from flow_daily_review import session_summary,activity_summary
from flow_activity import VERSION
from flow_validation import audit


def test_top_ten_exit_keeps_prices_and_cutoff_restart(tmp_path):
    service=CapitalFlowService(tmp_path);start=datetime(2026,10,21,9,tzinfo=TZ)
    def ingest(service,minute):
        at=start+timedelta(minutes=minute)
        rows=[{'ticker':f'{1000+i}.TW','symbol':str(1000+i),'sector':'電子','name':'股票',
            'price':100+max(0,minute-5)*10 if i==0 else 100,
            'trade_value':100+minute*(1000 if i==0 else 100)+(20000 if minute>=6 and i>0 else 0)} for i in range(11)]
        service.ingest({'TSE':{'market':'TSE','date':'2026-10-21','time':at.strftime('%H%M%S'),'data':rows},
            'OTC':{'market':'OTC','date':'2026-10-21','time':at.strftime('%H%M%S'),'data':[
                {'ticker':'6488.TWO','symbol':'6488','sector':'電子','name':'股票','price':100,'trade_value':minute*100}]}},at)
    for minute in range(7):ingest(service,minute)
    before=service.daily_review('2026-10-21',start+timedelta(minutes=5))
    after=service.daily_review('2026-10-21',start+timedelta(minutes=6))
    a=next(r for r in before['leaders'] if r['ticker']=='1000.TW')
    b=next(r for r in after['leaders'] if r['ticker']=='1000.TW')
    assert a['latest_leader'] and a['observed_price_change_pct']==0
    assert not b['latest_leader'] and round(b['observed_price_change_pct'],4)==10
    assert b['latest_price_at'].endswith('09:06:00+08:00')
    assert after['session_summary']['observed_minutes']==1
    restored=CapitalFlowService(tmp_path);ingest(restored,7)
    c=next(r for r in restored.daily_review('2026-10-21',start+timedelta(minutes=7))['leaders'] if r['ticker']=='1000.TW')
    assert round(c['observed_price_change_pct'],4)==20


def test_session_does_not_bridge_gaps_count_repeated_sources_or_sum_turnover():
    start=datetime(2026,10,21,9,tzinfo=TZ)
    def frame(minute,source=None):
        at=start+timedelta(minutes=minute);source=start+timedelta(minutes=source if source is not None else minute)
        return {'as_of':at.isoformat(),'source_cutoffs':{'TSE':source.isoformat(),'OTC':source.isoformat()},
            'windows':{'5':{'cross_market_aligned':True,'sectors':[{'sector':'電子','instrument_type':'stock','share_pct':40,'amount':100000,'top1_pct':80}]}}}
    frames=[frame(5),frame(6),frame(7,6),frame(12),frame(13)]
    r=session_summary(frames,'2026-10-21',start+timedelta(minutes=13))
    assert r['observed_minutes']==2 and r['expected_minutes']==13
    assert r['sectors'][0]['weighted_share_pct']==40
    assert 'amount' not in r['sectors'][0]


def test_activity_review_and_validation_use_confirmed_time_and_cutoff(tmp_path):
    day='2026-10-01';start=datetime(2026,10,1,10,tzinfo=TZ)
    confirmed=(start+timedelta(minutes=2)).isoformat()
    event={'version':VERSION,'ticker':'2330.TW','name':'股票','event_id':'one','price':100,
        'first_seen_at':start.isoformat(),'confirmed_at':confirmed,'source_end':confirmed,'label':'異常活躍，方向未確認'}
    save_json(tmp_path/'flow_activity'/f'signals_{day}.json',{'signals':[event,{**event,'event_id':'future','confirmed_at':'2026-10-03T10:00:00+08:00'}]})
    for minute in range(5):
        at=start+timedelta(minutes=minute)
        save_json(tmp_path/'flow_activity'/day/f'{at:%H%M}.json',{'as_of':at.isoformat(),'source_cutoffs':{'TSE':at.isoformat()},
            'items':[{'ticker':'2330.TW','source_end':at.isoformat(),'hot':minute<4}]})
    r=activity_summary(tmp_path,day,start+timedelta(minutes=3),{'2330.TW':{'price':102,'source_at':'2026-10-01T10:03:00+08:00'}})
    assert len(r['events'])==1 and r['events'][0]['observed_hot_minutes']==3
    assert round(r['events'][0]['observed_price_change_pct'],5)==2
    prices={'rows':[{'ticker':'2330.TW','date':'2026-10-02','close':101,'price_basis':'unadjusted','source':'fixture','available_at':'2026-10-02T14:00:00+08:00',
        'evidence_ref':'test','corporate_actions_checked':True,'corporate_actions_checked_from':day,'no_corporate_actions_in_interval':True}]}
    validated=audit(tmp_path,'2026-10-02T15:00:00+08:00',prices,experiment='flow_activity')
    assert list(validated['cohorts'])==['abnormal_activity']
    assert validated['cohorts']['abnormal_activity']['horizons']['1']['count']==1
    assert validated['cohorts']['abnormal_activity']['horizons']['10']['statuses']=={'immature':1}
    assert not validated['gate']['strategy_promoted']
