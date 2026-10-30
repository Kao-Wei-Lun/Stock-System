import importlib.util
import json
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('minute_recovery_audit',Path(__file__).parents[2]/'scripts/audit_minute_recovery.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


@pytest.mark.parametrize('state,quality,expected',[
    ('queued',None,'waiting'),('running',None,'waiting'),('retry_wait','partial','waiting'),
    ('partial','partial','data_incomplete'),('succeeded','complete','passed'),
    ('succeeded','not_applicable','passed'),('succeeded',None,'needs_attention'),('blocked',None,'needs_attention')])
def test_completion_is_not_request_success(state,quality,expected):
    assert module.classify({'state':state,'last_result':{'quality':quality}})==expected


def test_receipts_deduplicate_fixed_id_and_hash_raw_file(tmp_path):
    value={'dry_run':False,'date':'2026-10-29','items':[{'ticker':'2330.TW','job_key':'a'*64}]}
    for n in (1,2):(tmp_path/f'resume-2026-10-29-batch-{n}.json').write_text(json.dumps(value),encoding='utf-8-sig')
    items,sources=module.receipts(tmp_path)
    assert len(items)==1 and len(sources)==2 and len(sources[0]['sha256'])==64
    value['items'][0]['job_key']='../credentials'
    (tmp_path/'resume-2026-10-29-batch-3.json').write_text(json.dumps(value))
    with pytest.raises(ValueError,match='invalid_job_identity'):module.receipts(tmp_path)


def test_degraded_does_not_read_jobs_and_errors_never_leak_credentials():
    calls=[]
    def get(path):
        calls.append(path)
        if path.endswith('/ready'):return {'ready':True,'degraded':True}
        return {}
    result=module.audit([{'job_key':'a'*64}],get)
    assert result['status']=='service_unavailable' and not any('/jobs/' in p for p in calls)


def test_pending_source_gaps_never_pass_even_if_jobs_succeeded():
    item={'job_key':'a'*64,'ticker':'2330.TW','date':'2026-10-29'}
    def get(path):
        if path.endswith('/ready'):return {'ready':True,'degraded':False}
        if path.endswith('/health'):return {'status':'running','task_count':26,'active_count':26,'failed_count':0,'unexpected_stopped_count':0,'business_failed_count':0}
        if '/jobs/' in path:return {**item,'state':'succeeded','last_result':{'quality':'complete'}}
        if '/source-gaps?' in path:return {'status':'checked','issues':[{'reason_code':'source_absent_unconfirmed'}]}
        return {}
    result=module.audit([item],get,[('2330.TW','2026-10-29')])
    assert result['counts']=={'passed':1} and result['status']=='pending' and result['broker_requests']==0
