"""Read-only acceptance of a fixed, bounded set of resumed minute jobs."""
import argparse
from collections import Counter
from datetime import date,datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo


def receipts(folder):
    paths=sorted(folder.glob('resume-*-batch-*.json'))
    if not paths or len(paths)>50:raise ValueError('invalid_receipt_count')
    jobs={};sources=[]
    for path in paths:
        raw=path.read_bytes();value=json.loads(raw.decode('utf-8-sig'))
        if value.get('dry_run') is not False:raise ValueError('not_execution_receipt')
        day=str(date.fromisoformat(value['date']))
        sources.append({'file':path.name,'sha256':hashlib.sha256(raw).hexdigest()})
        for row in value['items']:
            key=row['job_key'];ticker=row['ticker']
            if not re.fullmatch(r'[a-f0-9]{64}',key) or not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',ticker):raise ValueError('invalid_job_identity')
            item={'job_key':key,'ticker':ticker,'date':day}
            if key in jobs and jobs[key]!=item:raise ValueError('conflicting_job_identity')
            jobs[key]=item
    if not 1<=len(jobs)<=100:raise ValueError('maximum_100_jobs')
    return list(jobs.values()),sources


def classify(job):
    state=job.get('state');quality=job.get('last_result',{}).get('quality')
    if state=='succeeded' and quality in ('complete','not_applicable'):return 'passed'
    if state in ('queued','running','retry_wait','cancel_requested'):return 'waiting'
    if state=='partial':return 'data_incomplete'
    return 'needs_attention'


def audit(items,get,samples=()):
    if not 1<=len(items)<=100 or len(samples)>10:raise ValueError('audit_limit')
    ready=get('/api/ready');health=get('/api/scheduler/health');ops=get('/api/system/operations')
    runtime_ok=(ready.get('ready') is True and ready.get('degraded') is False and health.get('status')=='running'
                and health.get('task_count',0)>0 and health.get('active_count')==health.get('task_count')
                and all(health.get(k)==0 for k in ('failed_count','unexpected_stopped_count','business_failed_count')))
    result={'schema_version':'minute-recovery-acceptance-v1','checked_at':datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
            'runtime_ready':runtime_ok,'code_revision':ops.get('code_revision'),'process_started_at':ops.get('process_started_at'),
            'mutations':False,'broker_requests':0,'items':[],'source_gap_samples':[],
            'notice':'僅驗收指定復原工作；排隊、下載完成但仍有缺口都不是完整通過。分鐘範圍09:00–13:25，排除收盤集合競價；不代表自然盤中完整或策略成熟。'}
    # Do not query expensive diagnostics while the existing backend is degraded.
    if not runtime_ok:return {**result,'status':'service_unavailable'}
    for item in items:
        try:
            job=get('/api/market-data/minutes/jobs/'+item['job_key'])
            if any(job.get(k)!=item[k] for k in ('job_key','ticker','date')):raise ValueError('job_identity_mismatch')
            last=job.get('last_result') or {};reason=last.get('reason_code')
            result['items'].append({**item,'state':job.get('state'),'attempts':job.get('attempts'),
                'quality':last.get('quality'),'reason_code':reason if isinstance(reason,str) and re.fullmatch('[a-z_]+',reason) else None,
                'grade':classify(job)})
        except Exception as exc:
            result['items'].append({**item,'grade':'needs_attention','error_type':type(exc).__name__})
    for ticker,day in samples:
        try:result['source_gap_samples'].append(get('/api/market-data/minutes/source-gaps?'+urlencode({'ticker':ticker,'date':day})))
        except Exception as exc:result['source_gap_samples'].append({'ticker':ticker,'date':day,'status':'failed','error_type':type(exc).__name__})
    result['counts']=dict(Counter(r['grade'] for r in result['items']))
    sample_pending=any(r.get('status')!='checked' or r.get('issues') for r in result['source_gap_samples'])
    result['status']='passed' if result['counts']=={'passed':len(items)} and not sample_pending else 'pending'
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt-dir',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--sample',action='append',default=[],help='Ticker:YYYY-MM-DD (at most ten)')
    args=p.parse_args()
    def get(path):
        with urlopen('http://127.0.0.1:8001'+path,timeout=20) as response:return json.load(response)
    try:
        items,sources=receipts(args.receipt_dir);samples=[]
        for value in args.sample:
            ticker,day=value.split(':');date.fromisoformat(day)
            if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',ticker):raise ValueError('invalid_ticker')
            samples.append((ticker,day))
        value=audit(items,get,samples);value['receipts']=sources
    except Exception as exc:value={'status':'failed','error_type':type(exc).__name__,'mutations':False}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:value.get(k) for k in ('status','runtime_ready','counts','error_type')},ensure_ascii=False))
    return 0 if value['status']=='passed' else 2


if __name__=='__main__':sys.exit(main())
