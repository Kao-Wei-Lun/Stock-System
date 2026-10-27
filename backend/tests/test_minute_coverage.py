from datetime import timedelta
from stock_minute_coverage import assess,aggregate
from stock_minute_dataset import aware


def rows(n=5):
    start=aware('2026-10-27T09:00:00+08:00')
    return [{'ticker':'2330.TW','bar_start':(start+timedelta(minutes=i)).isoformat(),'quality':'valid_bar','open':100+i,'high':102+i,'low':99+i,'close':101+i,'volume_shares':2000,'observation_id':str(i)} for i in range(n)]


def test_gaps_do_not_turn_into_no_trade_or_complete_aggregate():
    r=rows();q=assess('2330.TW','2026-10-27',r,cutoff='2026-10-27T14:00:00+08:00',session_status='open',end='09:05')
    assert q['status']=='complete' and q['coverage_pct']==100
    a=aggregate(r,q,5)[0];assert (a['open'],a['high'],a['low'],a['close'],a['volume_shares'])==(100,106,99,105,10000)
    r.pop(2);q=assess('2330.TW','2026-10-27',r,cutoff='2026-10-27T14:00:00+08:00',session_status='open',end='09:05')
    assert q['coverage_pct']==80 and aggregate(r,q,5)[0]['quality']=='partial'


def test_closed_and_unknown_calendar_are_not_false_full_coverage():
    for status,expected in [('closed','not_applicable'),('unknown','unknown')]:
        q=assess('2330.TW','2026-10-27',[],cutoff='2026-10-27T14:00:00+08:00',session_status=status)
        assert q['status']==expected and q['coverage_pct'] is None


def test_exclusion_requires_available_verified_evidence():
    e={'verified':True,'source':'fixture','start':'2026-10-27T09:00:00+08:00','end':'2026-10-27T09:05:00+08:00','available_at':'2026-10-28T00:00:00+08:00'}
    q=assess('2330.TW','2026-10-27',[],cutoff='2026-10-27T14:00:00+08:00',session_status='open',end='09:05',exclusions=[e])
    assert q['counts']=={'missing':5}
