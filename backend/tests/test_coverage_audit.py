from datetime import datetime, timedelta
import json

from coverage_audit import audit_coverage
from market_coverage import VERSION, LEGACY_VERSION

START=datetime.fromisoformat('2026-10-21T09:15:00+08:00')


def write_day(folder, count=251, mutate=None):
    path=folder/'market_coverage'/'2026-10-21';path.mkdir(parents=True,exist_ok=True)
    for i in range(count):
        stamp=START+timedelta(minutes=i)
        value={'version':LEGACY_VERSION,'as_of':stamp.isoformat(),'markets':[
            {'market':m,'source_at':stamp.isoformat(),'quote_source_at':stamp.isoformat(),
             'breadth_as_of':stamp.isoformat(),'expected_stocks':100,'quote_coverage_pct':99,
             'windows':{'5':{'expected_stocks':100,'coverage_pct':98,'end':stamp.isoformat(),'diagnostics_available':True}}}
            for m in ('TSE','OTC')]}
        if mutate:mutate(value,i)
        (path/f'{stamp:%H%M}.json').write_text(json.dumps(value),encoding='utf-8')


def test_full_day_pass_and_partial_day_never_passes(tmp_path):
    write_day(tmp_path)
    result=audit_coverage(tmp_path,'2026-10-21',START.replace(hour=14))
    assert result['status']=='passed' and result['valid_samples']==250
    result=audit_coverage(tmp_path,'2026-10-21',START+timedelta(minutes=20))
    assert result['status']=='collecting' and result['collected_samples']==21


def test_closing_auction_neither_counts_as_data_nor_as_corruption(tmp_path):
    write_day(tmp_path)
    path=tmp_path/'market_coverage'/'2026-10-21'/'1325.json'
    path.write_text('not valid JSON',encoding='utf-8')
    closing=START.replace(hour=13,minute=25)
    result=audit_coverage(tmp_path,'2026-10-21',closing)
    assert result['status']=='passed'
    assert result['expected_samples']==result['collected_samples']==250
    assert result['corrupt_files']==0


def test_repeated_source_and_missing_market_fail(tmp_path):
    def mutate(value,i):
        for m in value['markets']:m['source_at']=START.isoformat()
        if i==5:value['markets'].pop()
    write_day(tmp_path,mutate=mutate)
    result=audit_coverage(tmp_path,'2026-10-21',START.replace(hour=14))
    assert result['status']=='failed' and result['distinct_source_samples']==1
    assert result['failure_sample_counts']['來源快照重複']>200
    assert result['failure_sample_counts']['OTC 名冊報價不足九成']==1


def test_gaps_and_insufficient_coverage_fail_even_when_api_is_alive(tmp_path):
    write_day(tmp_path,mutate=lambda v,i:v['markets'][0].update(quote_coverage_pct=80))
    (tmp_path/'market_coverage'/'2026-10-21'/'1000.json').unlink()
    result=audit_coverage(tmp_path,'2026-10-21',START.replace(hour=14))
    assert result['status']=='failed' and result['max_gap_seconds']==120
    assert result['valid_samples']==0


def test_empty_future_and_non_session_do_not_claim_full_day(tmp_path):
    assert audit_coverage(tmp_path,'2026-10-21',START-timedelta(minutes=1))['status']=='not_started'
    assert audit_coverage(tmp_path,'2026-10-21',START.replace(hour=14))['status']=='failed'
    assert audit_coverage(tmp_path,'2026-10-24',START.replace(day=24,hour=14))['status']=='not_applicable'


def test_api_confirms_executing_version_without_creating_market_samples(client,monkeypatch,tmp_path):
    import routers.alerts as alerts
    monkeypatch.setattr(alerts.opportunity_service,'log_dir',tmp_path)
    response=client.get('/api/market-coverage')
    assert response.status_code==200
    assert response.json()['runtime_version']==VERSION
    assert response.json()['status']=='waiting'
    assert not (tmp_path/'market_coverage').exists()
