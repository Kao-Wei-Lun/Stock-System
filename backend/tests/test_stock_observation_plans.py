from datetime import datetime,timedelta
import pytest
from stock_bar_time import TZ
from stock_observation_plans import PlanStore,setup_conditions,evaluate_plan
from stock_plan_service import daily_features


def features():
    return dict(atr14=2,liquidity_median_twd=30000000,relative_5d=.02,close=102,high=104,low=100,
                ma5=103,ma20=101,ma20_prior3=100,volume_shares=10000,volume_median20=20000,
                h20=101,activity_days=5,persistent_activity=True,sector_up_pct=70,sector_count=6,
                sector_shares=[2,3,4],sector_top1=[50,40],matched_sector_cohort=True,baseline_relative_sector_confirmed=True)


def payload():
    return {'ticker':'2330.TW','strategy_id':'trend_pullback_recovery','features':features(),
            'report_date':'2026-10-26','target_session':'2026-10-27','dataset_ids':['d'],'evidence_status':'verified'}


def now(h=8,m=30):return datetime(2026,10,27,h,m,tzinfo=TZ)


def test_revision_and_freeze_preserve_original_admission_and_cancel(tmp_path):
    s=PlanStore(tmp_path/'p.sqlite3');first=s.write_plan(payload(),now=now());frozen=s.freeze(first['plan_id'],1,now=now())
    assert s.freeze(first['plan_id'],1,now=now(9,30))==frozen
    second=s.write_plan(payload(),plan_id=first['plan_id'],expected_revision=1,now=now(9,0))
    assert s.list(active=True)[0]['revision']==1 and second['revision']==2
    with pytest.raises(ValueError,match='revision_conflict'):s.freeze(first['plan_id'],1)
    event=s.freeze(first['plan_id'],2,now=now(9,30));assert event['late_plan']
    assert s.list(active=True)[0]['available_at']==event['available_at']
    s.cancel(first['plan_id'],now=now(10,0));assert not s.list(active=True)
    assert len(s.history(first['plan_id'])['revisions'])==2
    s.freeze(first['plan_id'],2,now=now(10,10));assert not s.list(active=True)


def test_unknown_evidence_cannot_be_frozen_and_read_does_not_create(tmp_path):
    s=PlanStore(tmp_path/'p.sqlite3');assert s.list()==[] and not s.path.exists()
    p=s.write_plan({**payload(),'evidence_status':'unavailable'},now=now())
    with pytest.raises(ValueError,match='incomplete_evidence'):s.freeze(p['plan_id'],1,now=now())


@pytest.mark.parametrize('identity',['baseline_opening_retest','heat_breakout_retest','trend_pullback_recovery','sector_broadening'])
def test_setup_positive_and_missing_evidence(identity):
    assert setup_conditions(identity,features())['status']=='watch_only'
    assert setup_conditions(identity,{})['status']=='unavailable'
    assert setup_conditions(identity,{**features(),'relative_5d':-.1})['status']=='not_selected'


def rows(values):
    result=[]
    for i,(high,low,close) in enumerate(values):
        start=now(9,15)+timedelta(minutes=i);end=start+timedelta(minutes=1)
        result.append({'ticker':'2330.TW','bar_start':start.isoformat(),'bar_end':end.isoformat(),
                       'available_at':end.isoformat(),'quality':'valid_bar','open':101,'high':high,'low':low,'close':close,'volume_shares':10000})
    return result


def plan(identity='heat_breakout_retest'):
    p={**payload(),'strategy_id':identity,'available_at':now().isoformat()};p['conditions']=setup_conditions(identity,p['features']);return p


def test_breakout_and_retest_cannot_happen_in_same_bar_or_after_invalidation():
    p=plan();r=rows([(102,101,101.5)])
    assert evaluate_plan(p,r,now(9,16))['lifecycle_status']=='watching'
    r=rows([(102,101,101.5),(102,101.1,101.5)])
    assert evaluate_plan(p,r,now(9,17))['lifecycle_status']=='triggered'
    r[0]['low']=99
    assert evaluate_plan(p,r,now(9,17))['signal_status']=='invalidated'
    r[0]['low']=101;r.append(rows([(101,99,100)])[0] | {'bar_start':now(9,17).isoformat(),'bar_end':now(9,18).isoformat(),'available_at':now(9,18).isoformat()})
    assert evaluate_plan(p,r,now(9,18))['signal_status']=='failed_breakout'


def test_late_plan_and_missing_tail_do_not_get_hindsight_confirmation():
    p=plan();p['available_at']=now(9,17).isoformat();r=rows([(102,101,101.5),(102,101.1,101.5)])
    assert evaluate_plan(p,r,now(9,17))['lifecycle_status']=='watching'
    p=plan();assert evaluate_plan(p,r,now(9,20))['reason_code']=='missing_tail'
    r[0]['available_at']=now(10,0).isoformat()
    assert evaluate_plan(p,r,now(9,17))['quality']=='unavailable'


def test_daily_feature_history_and_units_are_explicit():
    dates=[str((datetime(2026,9,1)+timedelta(days=i)).date()) for i in range(23)]
    daily=[dict(date=d,open=100,high=102,low=99,close=101,volume=1000000) for d in dates]
    f,errors=daily_features(daily,daily,dates)
    assert not errors and f['atr14']==3 and f['liquidity_median_twd']==101000000
    assert daily_features(daily[:-1],daily,dates)[1]==['daily_history_incomplete']


def test_confirmed_uptrend_requires_later_complete_bars():
    r=rows([(102,101,101.5),(102,101.1,101.5),(102,101.1,101.5),(102,101.1,101.5),(102,101.1,101.5)])
    assert evaluate_plan(plan(),r,now(9,20))['signal_status']=='confirmed_uptrend'


def test_expired_plan_releases_admission_without_deleting_history(tmp_path):
    store=PlanStore(tmp_path/'p.sqlite3');p=store.write_plan(payload(),now=now())
    store.freeze(p['plan_id'],1,now=now())
    assert store.expire_before(now()+timedelta(days=1))==1
    assert store.expire_before(now()+timedelta(days=1))==0
    assert store.list(active=True)==[]
    assert len(store.history(p['plan_id'])['revisions'])==1
    assert store.history(p['plan_id'])['events'][-1]['lifecycle_status']=='expired'


def test_event_dedup_and_daily_export(tmp_path):
    s=PlanStore(tmp_path/'p.sqlite3');p=s.write_plan(payload(),now=now())
    result={'lifecycle_status':'triggered','signal_status':'new_breakout','bar_end':now(9,17).isoformat()}
    a=s.event(p,result,now=now(9,17));b=s.event(p,result,now=now(9,18))
    assert a['event_id']==b['event_id'] and len(s.history(p['plan_id'])['events'])==1
    s.export_signals(tmp_path,'2026-10-27')
    assert (tmp_path/'stock_observation_plans'/'signals_2026-10-27.json').exists()


def test_plan_api_rejects_client_computed_features(client,monkeypatch,tmp_path):
    from routers import stock_plans
    from types import SimpleNamespace
    store=PlanStore(tmp_path/'plans.sqlite3')
    monkeypatch.setattr(stock_plans,'service',SimpleNamespace(store=store,folder=tmp_path))
    assert client.get('/api/opportunities/plans').json()['items']==[]
    body={'ticker':'2330.TW','strategy_id':'trend_pullback_recovery','report_date':'2026-10-26','target_session':'2026-10-27','dataset_ids':['d'],'features':features()}
    assert client.post('/api/opportunities/plans',json=body).status_code==422
    p=store.write_plan({**payload(),'evidence_status':'unavailable'},now=now())
    assert client.post('/api/opportunities/plans/'+p['plan_id']+'/freeze',json={'expected_revision':1}).status_code==409
