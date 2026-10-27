from datetime import datetime
from stock_bar_time import TZ
from scripts.audit_minute_rollout import grade,audit


def test_unassessed_stays_in_denominator_and_closed_day_never_passes():
    now=datetime(2026,10,27,18,tzinfo=TZ)
    complete={'status':'complete','applicable_minutes':265,'resolved_minutes':265}
    rows=[complete]*99+[{'status':'unknown'}]
    assert grade(rows,'open',now,'2026-10-27')['status']=='passed'
    assert grade(rows+[{'status':'unknown'}],'open',now,'2026-10-27')['status']=='partial'
    assert grade([complete],'closed',now,'2026-10-27')['status']=='partial'
    assert grade([{'status':'not_applicable'}],'open',now,'2026-10-27')['coverage_including_unassessed_pct'] is None
    assert grade([complete],'open',now.replace(hour=10),'2026-10-27')['status']=='pending'


def test_runtime_missing_capability_or_empty_universe_is_not_acceptance():
    paths=[]
    def get(path):
        paths.append(path)
        if path=='/api/ready':return {'ready':True,'degraded':False}
        if path=='/api/scheduler/health':return {'status':'running'}
        if path.endswith('/health'):return {}
        return {'items':[],'total':0}
    v=audit('2026-10-20',get)
    assert not v['runtime_ready'] and v['production_data_status']=='partial'
    assert len(paths)==13 and all('backfills' not in p for p in paths)
