from datetime import datetime,timedelta
import json
from opportunity_tracking import TZ
from opportunity_queue import save_json
from flow_activity import observe_activity,side_pressure
from capital_flow import sector_summary


def activity(at,ratio=3):
    return {'as_of':at.isoformat(),'source_cutoffs':{'TSE':at.isoformat()},'windows':{'5':{
        'market_windows':{'TSE':{'status':'available','start':(at-timedelta(minutes=5)).isoformat(),'end':at.isoformat()}},
        'items':[{'ticker':'2330.TW','instrument_type':'stock','market':'TSE','sector':'電子','price':100,'amount':2000000,
                  'price_change_pct':1,'same_time_history':{'status':'available','sample_count':5,'ratio':ratio,'median_amount':600000}}]}}}


def test_distinct_source_persistence_cooldown_gap_and_immutable_event(tmp_path):
    at=datetime(2026,10,21,10,tzinfo=TZ)
    for minute in range(3):
        now=at+timedelta(minutes=minute)
        observe_activity(tmp_path,activity(at if minute<2 else now),{},now)
    path=tmp_path/'flow_activity/signals_2026-10-21.json'
    assert not json.loads(path.read_text(encoding='utf-8'))['signals']
    for minute in range(3,7):
        now=at+timedelta(minutes=minute);observe_activity(tmp_path,activity(now),{},now)
    saved=json.loads(path.read_text(encoding='utf-8'));assert len(saved['signals'])==1
    event=saved['signals'][0];assert event['confirmed_at'].endswith('10:04:00+08:00')
    assert event['first_seen_at'].endswith('10:02:00+08:00')
    observe_activity(tmp_path,{}, {},at+timedelta(minutes=7))
    for minute in (8,9,10):
        now=at+timedelta(minutes=minute);observe_activity(tmp_path,activity(now),{},now)
    assert json.loads(path.read_text(encoding='utf-8'))['signals']==[event]
    assert event['signal_status']=='watch_only'


def test_liquidity_future_and_insufficient_days_never_trigger(tmp_path):
    at=datetime(2026,10,21,10,tzinfo=TZ)
    for minute in range(6):
        now=at+timedelta(minutes=minute);a=activity(now)
        row=a['windows']['5']['items'][0]
        if minute<3:row['same_time_history']['median_amount']=1
        else:row['same_time_history']['sample_count']=4
        observe_activity(tmp_path,a,{},now)
    assert not json.loads((tmp_path/'flow_activity/signals_2026-10-21.json').read_text(encoding='utf-8'))['signals']


def test_side_pressure_uses_volume_or_verified_amount_and_never_unknown_as_neutral():
    at=datetime(2026,10,21,10,tzinfo=TZ)
    normal={'status':'available','end':at.isoformat(),'method':'provider_cumulative_volume','at_ask':75,'at_bid':15,'volume':100,'classified_pct':90}
    assert side_pressure(normal,at)['imbalance_pct']==60
    assert side_pressure(normal,at+timedelta(seconds=11))['status']=='unknown'
    assert side_pressure({**normal,'classified_pct':50},at)['status']=='unknown'
    speed={**normal,'method':'quote_rule_estimate','unit_verified':True,'amounts':{'buy_estimate':100,'sell_estimate':800,'unknown':100}}
    assert side_pressure(speed,at)['imbalance_pct']==-70
    assert side_pressure({**speed,'unit_verified':False},at)['status']=='unknown'
    assert side_pressure({**speed,'amounts':{'buy_estimate':100,'sell_estimate':800,'unknown':10000}},at)['status']=='unknown'


def test_sector_intersection_preserves_legacy_but_requires_coverage():
    old=[{'ticker':str(i),'instrument_type':'stock','sector':'電子' if i<5 else '金融','amount':100} for i in range(20)]
    new=[{**r,'amount':200 if r['sector']=='電子' else 100} for r in old[:-1]]
    result=sector_summary(new,old)
    assert result[0]['share_change_pp'] is None
    assert next(r for r in result if r['sector']=='電子')['matched_share_change_pp']>0
    assert result[0]['matched_coverage_pct']==95
    assert sector_summary(new[:2],old)[0]['matched_share_change_pp'] is None
