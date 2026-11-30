"""One-ticker/day remediation with explicit source-absent and conflict evidence."""
import asyncio
from datetime import datetime,date
import json
import re
from stock_bar_time import TZ
from stock_minute_dataset import observations,select_observations,digest
from stock_minute_coverage import VERSION
from stock_minute_history import MinuteDataError,minute_failure,historical_availability
from stock_minute_source_cache import cached,fetch
from minute_eligibility import assess_session,universe_as_of
from opportunity_queue import save_json
from tw_trading_calendar import calendar


def validate(ticker,day,now):
    if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',ticker):raise MinuteDataError('invalid_ticker')
    if date.fromisoformat(day)>=now.date() or calendar.session(day)['status']!='open':raise MinuteDataError('completed_prior_session_required')


async def quality(ingestion,ticker,day,now):
    raw=await ingestion.db.read_minute_observations(ticker,day+'T09:00:00+08:00',day+'T13:25:00+08:00',limit=10000)
    if len(raw)>=10000:raise MinuteDataError('revision_limit')
    selected=select_observations(raw,cutoff=now,mode='as_observed')
    universe=await universe_as_of(ingestion.db,day,now)
    return assess_session(ticker,day,selected,cutoff=now,session_status='open',universe=universe)


def classify(before,after,source):
    old={r['start']:r['status'] for r in before['minutes']}
    present={r['bar_start'] for r in source}
    counts={'repaired':0,'source_not_returned':0,'conflict':0,'unverified':0}
    issues=[]
    for row in after['minutes']:
        stamp,state=row['start'],row['status']
        if state=='valid_bar' and old.get(stamp) not in ('valid_bar','verified_no_trade','not_applicable'):counts['repaired']+=1
        elif state=='conflict':counts['conflict']+=1;issues.append({'start':stamp,'reason':'conflict'})
        elif state not in ('valid_bar','verified_no_trade','not_applicable'):
            reason='source_not_returned' if stamp not in present else 'unverified'
            counts[reason]+=1;issues.append({'start':stamp,'reason':reason})
    return {'counts':counts,'issues':issues,'notice':'來源未提供不等於已驗證無成交；保留缺口與衝突，不補造價格。'}


async def repair(ingestion,ticker,day,*,dry_run=True,refresh_source=False,now=None):
    now=now or datetime.now(TZ)
    if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',ticker):raise MinuteDataError('invalid_ticker')
    availability=historical_availability(day,now=now)
    contract=ingestion.contract_for(ticker)
    ready=contract.get('verified') and contract.get('evidence_ref') and contract.get('timestamp_label') in ('start','end') and contract.get('volume_unit') in ('shares','lots')
    if not availability['ready']:
        if not dry_run:raise MinuteDataError(availability['reason_code'])
        return {'ticker':ticker,'date':day,'dry_run':True,'contract_verified':bool(ready),
                'can_execute':False,'availability':availability,'estimated_requests':0,
                'reason':availability['reason_code'],'notice':'尚不符合歷史修復條件；當日須等16:35後，時間到仍需驗證資料完整性。'}
    before=await quality(ingestion,ticker,day,now)
    old=await asyncio.to_thread(cached,ingestion,ticker,day,'1')
    preview={'ticker':ticker,'date':day,'dry_run':dry_run,'contract_verified':bool(ready),
             'can_execute':bool(ready),'availability':availability,
             'estimated_requests':0 if old and not refresh_source else 1,'before':{k:v for k,v in before.items() if k!='minutes'},
             'reason':'source_contract_unverified' if not ready else 'ready',
             'notice':'只修復這個標的／日期；新資料依本次保存時間發布，不能冒充盤中已知。'}
    if dry_run:return preview
    if not ready:raise MinuteDataError('source_contract_unverified')
    if ingestion.lock.locked():raise MinuteDataError('collector_busy')
    async with ingestion.lock:
        # Immutable audit per source/contract, but re-audit reads current durable DB.
        payload,source=await fetch(ingestion,ticker,day,'1',now=now,refresh=refresh_source)
        before=await quality(ingestion,ticker,day,datetime.now(TZ))
        rows=observations(payload,ticker,received_at=datetime.now(TZ).isoformat(),contract=contract)
        if not (await ingestion.storage_status())['allowed']:raise MinuteDataError('capacity_reached')
        audit={'ticker':ticker,'date':day,'at':datetime.now(TZ).isoformat(),'source':source,
               'payload_hash':digest(payload),'contract_hash':digest(contract),'state':'saving',
               'before':{k:v for k,v in before.items() if k!='minutes'}}
        path=ingestion.folder/'minute_repairs'/str(now.date())/(digest([ticker,day,audit['at']])+'.json')
        await asyncio.to_thread(save_json,path,audit)
        try:
            await ingestion.db.save_minute_observations(rows)
            after=await quality(ingestion,ticker,day,datetime.now(TZ))
            after['repair_evidence_ref']=str(path.relative_to(ingestion.folder))
            await ingestion.db.save_minute_manifest('minute_quality_daily',after,day=day,ticker=ticker,version=VERSION)
            audit.update(state='completed',after={k:v for k,v in after.items() if k!='minutes'},**classify(before,after,rows))
        except Exception as exc:
            audit.update(state='failed',failure=minute_failure(exc));await asyncio.to_thread(save_json,path,audit);raise
        await asyncio.to_thread(save_json,path,audit)
        return {**audit,'evidence_ref':str(path.relative_to(ingestion.folder))}


async def resume_verified(ingestion,day,*,dry_run=True,limit=20,now=None):
    """Resume only known contract failures; never reclaim uncertain live ownership."""
    now=now or datetime.now(TZ)
    if date.fromisoformat(day)>=now.date() or calendar.session(day)['status']!='open':raise MinuteDataError('completed_prior_session_required')
    if not 1<=limit<=20:raise MinuteDataError('repair_batch_limit')
    candidates=[]
    for offset in range(0,5000,100):
        jobs=await ingestion.db.list_minute_jobs(state='blocked',day=day,limit=100,offset=offset)
        for job in jobs:
            if (job.get('last_result') or {}).get('reason_code')!='source_contract_unverified':continue
            c=ingestion.contract_for(job['ticker'])
            if c.get('verified') and c.get('evidence_ref') and c.get('timestamp_label') in ('start','end') and c.get('volume_unit') in ('lots','shares'):
                candidates.append({'ticker':job['ticker'],'job_key':job['job_key'],'attempts':job['attempts']})
            if len(candidates)==limit:break
        if len(candidates)==limit or len(jobs)<100:break
    result={'date':day,'dry_run':dry_run,'items':candidates,'eligible_count':len(candidates),'resumed':0,'blocked':[],
            'notice':'每批最多20個既有來源契約阻擋工作；保留嘗試次數，交由原排程在盤後派送。'}
    if dry_run:return result
    if ingestion.lock.locked():raise MinuteDataError('collector_busy')
    async with ingestion.lock:
        for job in candidates:
            try:
                changed=await ingestion.db.resume_minute_job(job['job_key'],now.isoformat())
                result['resumed']+=bool(changed)
            except ValueError:
                result['blocked'].append({'ticker':job['ticker'],'reason':'request_ownership_unresolved'})
        path=ingestion.folder/'minute_repairs'/'resume_batches'/(digest([day,now.isoformat(),candidates])+'.json')
        result['evidence_ref']=str(path.relative_to(ingestion.folder))
        await asyncio.to_thread(save_json,path,result)
    return result


async def reconcile_repair(ingestion, repair_day, identity, *, now=None):
    """Reconcile an already published repair, without sending a provider request."""
    now=now or datetime.now(TZ)
    if not re.fullmatch(r'[a-f0-9]{64}',identity):
        raise MinuteDataError('invalid_repair_identity')
    repair_day=date.fromisoformat(repair_day).isoformat()
    path=ingestion.folder/'minute_repairs'/repair_day/(identity+'.json')
    if not path.is_file():
        raise MinuteDataError('repair_evidence_missing')
    audit=await asyncio.to_thread(lambda:json.loads(path.read_text(encoding='utf-8')))
    ticker,day=audit['ticker'],audit['date']
    validate(ticker,day,now)
    if audit['state']!='completed' or digest([ticker,day,audit['at']])!=identity:
        raise MinuteDataError('repair_evidence_invalid')
    if ingestion.lock.locked():
        raise MinuteDataError('collector_busy')
    async with ingestion.lock:
        evidence=await asyncio.to_thread(cached,ingestion,ticker,day,'1')
        if (not evidence or digest(evidence[0])!=audit['payload_hash']
                or digest(ingestion.contract_for(ticker))!=audit['contract_hash']):
            raise MinuteDataError('repair_evidence_invalid')
        current=await quality(ingestion,ticker,day,now)
        completed=current['status'] in ('complete','not_applicable')
        if not completed and not current['counts'].get('valid_bar'):
            raise MinuteDataError('repair_evidence_not_published')
        result={'state':'succeeded' if completed else 'partial',
                'reason_code':current['status'] if completed else 'source_unchanged_unresolved',
                'quality':current['status'],'counts':current['counts'],'requests':0,
                'repair_evidence_ref':str(path.relative_to(ingestion.folder))}
        changed=await ingestion.db.reconcile_repaired_minute_job(ticker,day,result,now.isoformat())
        return {'ticker':ticker,'date':day,'jobs_changed':changed,**result}
