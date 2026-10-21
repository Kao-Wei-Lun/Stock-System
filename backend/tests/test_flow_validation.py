from flow_validation import audit
from flow_research import VERSION
from opportunity_queue import save_json


def control(at,ticker='2330.TW',combined=True):
    return {'ticker':ticker,'setup_id':ticker,'observed_at':at,'price':100,'quality':'current','execution_status':'triggered',
            'result':{'baseline':True,'combined':combined,'heat_available':True}}


def test_legacy_research_does_not_count_toward_new_baseline_version(tmp_path):
    at='2026-10-01T10:00:00+08:00'
    save_json(tmp_path/'flow_research/2026-10-01/1000.json',{'version':'stock-flow-observation-v1','as_of':at,'items':[control(at)]})
    assert audit(tmp_path,'2026-10-02T15:00:00+08:00')['coverage']['observations']==0


def test_maturity_prices_costs_and_independent_setup(tmp_path):
    for minute in (0,1):
        at=f'2026-10-01T10:0{minute}:00+08:00'
        save_json(tmp_path/'flow_research/2026-10-01'/f'100{minute}.json',{'version':VERSION,'as_of':at,
                  'items':[control(at),control(at,'2345.TW',False)]})
    prices={'rows':[{'ticker':'2330.TW','date':'2026-10-02','close':101,'price_basis':'unadjusted','source':'fixture',
                    'available_at':'2026-10-02T14:00:00+08:00','evidence_ref':'fixture-hash','corporate_actions_checked':True,
                    'corporate_actions_checked_from':'2026-10-01','no_corporate_actions_in_interval':True}]}
    r=audit(tmp_path,'2026-10-02T15:00:00+08:00',prices,costs=[10,200],holdout_from='2026-10-01')
    assert r['cohorts']['baseline']['independent_events']==2
    h=r['cohorts']['heat_retest']['horizons']
    assert h['1']['count']==1 and h['3']['statuses']=={'immature':1}
    assert h['1']['cost_scenarios'][0]['positive_proportion']==1
    assert h['1']['cost_scenarios'][1]['positive_proportion']==0
    assert not r['gate']['sample_ready'] and not r['gate']['strategy_promoted']
    assert r['same_clock_baseline']['independent_events']==2


def test_unknown_adjustment_future_prices_and_future_source_do_not_validate(tmp_path):
    at='2026-10-01T10:00:00+08:00';row=control(at)
    save_json(tmp_path/'flow_research/2026-10-01/1000.json',{'version':VERSION,'as_of':at,'items':[row]})
    r=audit(tmp_path,'2026-10-02T15:00:00+08:00',{'rows':[{'ticker':'2330.TW','date':'2026-10-02','close':200,'source':'legacy'}]})
    assert r['cohorts']['heat_retest']['horizons']['1']['count']==0
    assert r['price_errors']['unverified_basis_or_corporate_actions']==1
    row['source_cutoffs']={'TSE':'2026-10-01T10:01:00+08:00'}
    save_json(tmp_path/'flow_research/2026-10-01/1000.json',{'version':VERSION,'as_of':at,'items':[row]})
    assert audit(tmp_path,'2026-10-02T15:00:00+08:00')['coverage']['observations']==0
