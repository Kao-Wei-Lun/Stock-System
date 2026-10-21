from datetime import datetime,timedelta
import json
from flow_research import observe
from opportunity_tracking import TZ


def test_research_requires_persistence_archives_controls_and_deduplicates(tmp_path):
    start=datetime(2026,10,16,10,tzinfo=TZ)
    item={'ticker':'2330.TW','plan_id':'a','quality':'current','research_labels':['relative_sector_strength'],
          'opening_retest':{'status':'confirmed_observation'},'execution_status':'triggered'}
    for minute in range(4):
        now=start+timedelta(minutes=minute)
        flow={'as_of':now.isoformat(),'windows':{'5':{'items':[{'ticker':'2330.TW','instrument_type':'stock','price':100,'amount':2000000,
              'same_time_history':{'status':'available','sample_count':5,'ratio':2,'median_amount':1000000}}]}}}
        result=observe(tmp_path,[item,{'ticker':'2345.TW','plan_id':'b','quality':'gap'}],flow,{},now)
        assert result['items'][0]['result']['combined']==(minute>=2)
        observe(tmp_path,[item],flow,{},now)
    saved=json.loads((tmp_path/'flow_research/signals_2026-10-16.json').read_text(encoding='utf8'))
    assert [r['strategy_id'] for r in saved['signals']]==['baseline','heat_retest']
    assert saved['signals'][0]['observed_at']<saved['signals'][1]['observed_at']
    assert len(list((tmp_path/'flow_research/2026-10-16').glob('*.json')))==4
    assert len(result['items'])==2 and result['items'][1]['quality']=='gap'


def test_future_heat_does_not_pass_and_gap_breaks_persistence(tmp_path):
    start=datetime(2026,10,16,10,tzinfo=TZ)
    item={'ticker':'2330.TW','quality':'current','research_labels':['relative_sector_strength'],'opening_retest':{'status':'confirmed_observation'}}
    flow={'as_of':(start+timedelta(minutes=1)).isoformat(),'windows':{'5':{'items':[{'ticker':'2330.TW','instrument_type':'stock','same_time_history':{'status':'available','sample_count':5,'ratio':10}}]}}}
    assert not observe(tmp_path,[item],flow,{},start)['items'][0]['result']['combined']
