from datetime import datetime,timedelta
from opportunity_research import daily_features, classify_snapshot, opening_retest


def test_relative_features_exclude_future_and_require_aligned_benchmark():
    days=[str((datetime(2026,9,1)+timedelta(days=i)).date()) for i in range(22)]
    rows=lambda rate:[{'date':d,'close':100+i*rate} for i,d in enumerate(days)]
    data={'^TWII':rows(1), **{str(i)+'.TW':rows(2) for i in range(6)}}
    f=daily_features(data,{str(i)+'.TW':'電子' for i in range(6)},days[-2])
    assert f['0.TW']['relative_5d_pp']>0 and f['0.TW']['date']==days[-2]
    assert len(f['0.TW']['sample_dates'])==21
    data['^TWII'].pop(3)
    assert 'relative_5d_pp' not in daily_features(data,{},days[-2])['0.TW']


def test_relative_sector_rule_requires_both_horizons_and_enough_peers():
    q={'change_pct':.5};s={'count':5,'up_pct':80}
    f={'relative_5d_pp':1,'relative_20d_pp':2,'sector_relative_5d_pp':1}
    assert classify_snapshot(q,s,-2,f)==['intraday_resilience','relative_sector_strength']
    assert 'relative_sector_strength' not in classify_snapshot(q,s,-2,{**f,'relative_20d_pp':None})
    assert 'relative_sector_strength' not in classify_snapshot(q,{'count':4,'up_pct':100},-2,f)


def test_opening_retest_requires_later_retest_and_no_pre_admission_break():
    start=datetime.fromisoformat('2026-10-15T09:00:00+08:00')
    rows=[{'date':(start+timedelta(minutes=i)).isoformat(),'open':100,'high':101,'low':99,'close':100,'volume':10,'source':'fubon_neo'} for i in range(18)]
    rows[15].update(open=101,high=102,low=100.8,close=101.5)
    rows[16].update(open=101.5,high=102,low=101,close=101.5)
    rows[17].update(low=100,close=100.5)
    now='2026-10-15T09:18:00+08:00'
    assert opening_retest(rows,'2026-10-15T09:15:00+08:00',now)['status']=='confirmed_observation'
    assert opening_retest(rows,'2026-10-15T09:16:00+08:00',now)['status']=='watch_only'
    rows.pop(10)
    assert opening_retest(rows,'2026-10-15T09:15:00+08:00',now)['status']=='unavailable'


def test_research_observation_is_immutable_and_deduplicated(tmp_path):
    from opportunity_research import save_observation_events
    item={'ticker':'2330.TW','created_at':'2026-10-15T09:15:00+08:00','opening_retest':{
        'status':'confirmed_observation','bar_time':'2026-10-15T09:20:00+08:00',
        'available_at':'2026-10-15T09:21:00+08:00','close':101,'opening_high':100,'invalidation_price':98}}
    first=save_observation_events(tmp_path,[item],'2026-10-15T09:21:00+08:00')
    item['opening_retest']['close']=999
    item['opening_retest']['bar_time']='2026-10-15T09:21:00+08:00'
    item['opening_retest']['available_at']='2026-10-15T09:22:00+08:00'
    again=save_observation_events(tmp_path,[item],'2026-10-15T09:22:00+08:00')
    assert first==again and again['signals'][0]['close']==101
    assert (tmp_path/'research_signals/signals_2026-10-15.json').exists()
    import json
    first['signals'][0]['event_id']='legacy-event-id'
    path=tmp_path/'research_signals/signals_2026-10-15.json'
    path.write_text(json.dumps(first),encoding='utf-8')
    assert save_observation_events(tmp_path,[item],'2026-10-15T09:23:00+08:00')==first
