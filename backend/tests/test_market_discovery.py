from datetime import datetime
from zoneinfo import ZoneInfo
from market_discovery import discover,save_discovery


def test_candidates_are_observation_only_and_stale_wrong_market_excluded(tmp_path):
    now=datetime(2026,10,12,10,tzinfo=ZoneInfo('Asia/Taipei'))
    u=[dict(ticker='2330.TW',symbol='2330',market='TSE',security_type='EQUITY',is_active=1,latest_snapshot_date='2026-10-08',sector='半導體')]
    q=dict(ticker='2330.TW',symbol='2330',market='TSE',type='EQUITY',price=100,change_pct=2,volume=5000,quote_timestamp=now.isoformat())
    snapshots={'TSE':{'market':'TSE','date':'2026-10-12','data':[q]}}
    r=save_discovery(tmp_path,discover(u,snapshots,now))
    assert r['items'][0]['signal_status']=='watch_only' and r['items'][0]['actionable_observation'] is False
    assert (tmp_path/'market_discovery'/'signals_2026-10-12.json').exists()
    snapshots['TSE']['data']=[{**q,'quote_timestamp':'2026-10-12T09:00:00+08:00'}]
    assert discover(u,snapshots,now)['items']==[]
    snapshots['TSE']['data']=[q,q]
    assert discover(u,snapshots,now)['items']==[]
