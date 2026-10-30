"""One-ticker/day remediation with explicit source-absent and conflict evidence."""
import asyncio
from datetime import datetime,date
import json
import re
from stock_bar_time import TZ
from stock_minute_dataset import observations,select_observations,digest
from stock_minute_coverage import assess,VERSION
from stock_minute_history import MinuteDataError,minute_failure
from stock_minute_source_cache import cached,fetch
from minute_eligibility import evidence
from opportunity_queue import save_json
from tw_trading_calendar import calendar


def validate(ticker,day,now):
    if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',ticker):raise MinuteDataError('invalid_ticker')
    if date.fromisoformat(day)>=now.date() or calendar.session(day)['status']!='open':raise MinuteDataError('completed_prior_session_required')


async def quality(ingestion,ticker,day,now):
    raw=await ingestion.db.read_minute_observations(ticker,day+'T09:00:00+08:00',day+'T13:25:00+08:00',limit=10000)
    if len(raw)>=10000:raise MinuteDataError('revision_limit')
    selected=select_observations(raw,cutoff=now,mode='as_observed')
    manifests=await ingestion.db.list_minute_manifests('minute_universe_manifests',day,limit=1)
    excluded,no_trade,conflicts=evidence(manifests[0] if manifests else {},ticker,day,selected)
    result=assess(ticker,day,selected,cutoff=now,session_status='open',exclusions=excluded,no_trade=no_trade)
    result['eligibility_reasons']=conflicts
    return result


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
    now=now or datetime.now(TZ);validate(ticker,day,now)
    contract=ingestion.contract_for(ticker)
    ready=contract.get('verified') and contract.get('evidence_ref') and contract.get('timestamp_label') in ('start','end') and contract.get('volume_unit') in ('shares','lots')
    before=await quality(ingestion,ticker,day,now)
    old=await asyncio.to_thread(cached,ingestion,ticker,day,'1')
    preview={'ticker':ticker,'date':day,'dry_run':dry_run,'contract_verified':bool(ready),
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
