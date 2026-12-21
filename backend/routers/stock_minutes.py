"""Bounded local research reads; GET never repairs missing data."""
from collections import Counter
import asyncio
from datetime import date, datetime, timedelta
from typing import Literal
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from database import db
from providers import minute_ingestion
from stock_bar_time import TZ
from stock_minute_dataset import aware, select_observations, dataset_manifest, digest
from stock_minute_coverage import aggregate, VERSION
from tw_trading_calendar import calendar
from stock_minute_ingestion import SUPPORTED
from minute_eligibility import assess_session, universe_as_of

router=APIRouter(prefix='/api/market-data/minutes',tags=['stock-minute-research'])
TICKER=r'^[0-9]{4,6}[A-Z]?\.TW(?:O)?$'


class VerifySource(BaseModel):
    ticker:str=Field(pattern=TICKER)
    date:date
    method:Literal['dense','sparse_v1']='dense'


@router.post('/verify-source')
async def verify_source(payload:VerifySource):
    from stock_minute_capability import verify
    try:return await verify(minute_ingestion,payload.ticker,str(payload.date),method=payload.method)
    except ValueError as exc:raise HTTPException(409,getattr(exc,'reason_code','source_verification_failed')) from exc


@router.get('/health')
async def health():
    from stock_research_settings import settings
    try:
        storage = await asyncio.wait_for(minute_ingestion.storage_status(), timeout=4)
    except TimeoutError:
        storage = {'status': 'unavailable', 'allowed': None, 'reason': 'storage_check_pending'}
    return {'schema_version':VERSION,'runtime':minute_ingestion.last_status,'storage':storage,
            'jobs':await db.minute_job_summary(),'settings':settings(),
            'source_contracts':{k:{f:v.get(f) for f in ('verified','instrument_type','volume_unit','timestamp_label','evidence_ref','verification_method','qualified_dates')} for k,v in minute_ingestion.contracts().items()},
            'quota':{'factor':getattr(minute_ingestion.budget,'factor',1),'minimum_spacing_seconds':1.1}}


class VerifyHistory(BaseModel):
    ticker:str=Field(pattern=TICKER)
    dates:list[date]=Field(min_length=3,max_length=3)
    dry_run:bool=True


@router.post('/verify-source-history')
async def verify_source_history(payload:VerifyHistory):
    from stock_minute_capability import verify_history
    try:return await verify_history(minute_ingestion,payload.ticker,[str(d) for d in payload.dates],dry_run=payload.dry_run)
    except ValueError as exc:raise HTTPException(409,getattr(exc,'reason_code','source_verification_failed')) from exc


@router.get('/coverage')
async def coverage(date:date, market:str|None=None, type:str|None=None, status:str|None=None,
                   page:int=Query(1,ge=1),page_size:int=Query(100,ge=1,le=200)):
    manifests=await db.list_minute_manifests('minute_universe_manifests',str(date),limit=1)
    quality={r['ticker']:r for r in await db.minute_quality_summary(str(date))}
    members=manifests[0]['members'] if manifests else []
    items=[{**r,**quality.get(r['ticker'],{'status':'unknown','coverage_pct':None,'reason_codes':['not_collected']})} for r in members
           if (market is None or r.get('market')==market) and (type is None or r.get('instrument_type')==type)]
    counts=Counter(r['status'] for r in items);total=len(items)
    # Preserve the frozen roster and legacy denominator. Unsupported instruments
    # are a collection boundary, never evidence of complete/no-trade minutes.
    for row in items:
        row['collection_supported']=row.get('instrument_type') in SUPPORTED
    supported=[r for r in items if r['collection_supported']]
    scope={'supported_count':len(supported),'unsupported_count':total-len(supported),
           'supported_counts':dict(Counter(r['status'] for r in supported)),
           'unsupported_by_type':dict(Counter(r.get('instrument_type') or 'unclassified' for r in items if not r['collection_supported']))}
    applicable=sum(r.get('applicable_minutes',0) for r in items);resolved=sum(r.get('resolved_minutes',0) for r in items)
    filtered=[r for r in items if status is None or r['status']==status]
    return {'schema_version':VERSION,'date':str(date),'status':'available' if manifests else 'universe_unavailable',
            'universe_id':digest(manifests[0]) if manifests else None,
            'universe_count':total,'counts':dict(counts),'complete_instrument_pct':100*counts['complete']/total if total else None,
            'collection_scope':scope,
            'assessed_minute_coverage_pct':100*resolved/applicable if applicable else None,
            'notice':'分鐘比例僅含已稽核區間；未收集標的仍列未知，不能視為全市場完整。',
            'items':filtered[(page-1)*page_size:page*page_size],'total':len(filtered),'page':page,
            'runtime':minute_ingestion.last_status}


@router.get('/jobs')
async def jobs(state:str|None=None,date:date|None=None,cursor:int=Query(0,ge=0),limit:int=Query(100,ge=1,le=100)):
    values=await db.list_minute_jobs(state=state,limit=limit,offset=cursor,day=str(date) if date else None)
    return {'items':values,'next_cursor':cursor+len(values) if len(values)==limit else None}


@router.get('/jobs/{identity}')
async def job(identity:str):
    values=await db.list_minute_jobs(key=identity,limit=1)
    if not values:raise HTTPException(404,'工作不存在')
    return values[0]


@router.post('/jobs/{identity}/cancel')
async def cancel(identity:str):
    await job(identity)
    changed=await db.cancel_minute_job(identity)
    return {'changed':bool(changed),'notice':'只停止後續派送；已送出的來源請求待完成後結束。'}


@router.post('/jobs/{identity}/resume')
async def resume(identity:str):
    await job(identity)
    try:return {'changed':await db.resume_minute_job(identity,datetime.now(TZ).isoformat())}
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


class Backfill(BaseModel):
    tickers:list[str]=Field(default_factory=list,max_length=5000)
    universe_id:str|None=None
    start:date
    end:date
    purpose:Literal['archive','repair','history']='history'
    dry_run:bool=True


class RepairCheck(BaseModel):
    ticker:str=Field(pattern=TICKER)
    date:date
    dry_run:bool=True
    refresh_source:bool=False


@router.post('/repair-check')
async def repair_check(payload:RepairCheck):
    from stock_minute_repair import repair
    try:return await repair(minute_ingestion,payload.ticker,str(payload.date),dry_run=payload.dry_run,refresh_source=payload.refresh_source)
    except ValueError as exc:raise HTTPException(409,getattr(exc,'reason_code','repair_failed')) from exc
    except Exception as exc:
        from stock_minute_history import minute_failure
        raise HTTPException(503,minute_failure(exc)['reason_code']) from exc


class ResumeVerified(BaseModel):
    date:date
    dry_run:bool=True
    limit:int=Field(default=20,ge=1,le=20)
    reason_code:Literal['source_contract_unverified','provider_error','not_found_unknown']='source_contract_unverified'


class ReconcileRepair(BaseModel):
    repair_date:date
    identity:str=Field(pattern=r'^[a-f0-9]{64}$')


@router.post('/reconcile-repair')
async def reconcile_repair_job(payload:ReconcileRepair):
    from stock_minute_repair import reconcile_repair
    try:return await reconcile_repair(minute_ingestion,str(payload.repair_date),payload.identity)
    except (ValueError,KeyError,TypeError,OSError) as exc:
        raise HTTPException(409,getattr(exc,'reason_code','repair_evidence_invalid')) from exc


@router.post('/resume-verified')
async def resume_verified_jobs(payload:ResumeVerified):
    from stock_minute_repair import resume_verified
    try:return await resume_verified(minute_ingestion,str(payload.date),dry_run=payload.dry_run,
                                     limit=payload.limit,reason_code=payload.reason_code)
    except ValueError as exc:raise HTTPException(409,getattr(exc,'reason_code','resume_failed')) from exc


@router.post('/backfills')
async def backfill(payload:Backfill):
    tickers=payload.tickers
    if payload.universe_id:
        manifest=await db.get_minute_manifest('minute_universe_manifests',payload.universe_id)
        if not manifest:raise HTTPException(404,'母體不存在')
        tickers=[r['ticker'] for r in manifest['members'] if r.get('instrument_type') in ('stock','etf','etn','fund','reit')]
    try:
        result=await minute_ingestion.enqueue(tickers,payload.start,payload.end,purpose=payload.purpose,
            universe_id=payload.universe_id,dry_run=payload.dry_run)
    except ValueError as exc:raise HTTPException(422,getattr(exc,'reason_code','invalid_request')) from exc
    from fastapi.responses import JSONResponse
    return JSONResponse(result,status_code=200 if payload.dry_run else 202)


async def bounded_rows(ticker,start,end,cutoff,mode,*,full_sessions=False):
    low,high,at=aware(start),aware(end),aware(cutoff)
    if low>=high or (high-low)>timedelta(days=7) or at>datetime.now(TZ):raise ValueError('invalid_range_or_cutoff')
    days=[];day=low.date()
    while day<=high.date():
        if calendar.session(day)['status']=='open':days.append(day)
        day+=timedelta(days=1)
    if len(days)>5:raise ValueError('maximum_five_sessions')
    read_start,read_end=low,high
    if full_sessions and days:
        read_start=aware(f'{days[0]}T09:00:00+08:00');read_end=aware(f'{days[-1]}T13:25:00+08:00')
    rows=await db.read_minute_observations(ticker,read_start.isoformat(),read_end.isoformat(),limit=10000)
    if len(rows)>=10000:raise ValueError('revision_limit_reduce_range')
    return select_observations(rows,cutoff=cutoff,mode=mode),days,rows


@router.get('/bars')
async def bars(ticker:str=Query(pattern=TICKER),start:datetime=Query(),end:datetime=Query(),cutoff:datetime=Query(),
               interval:Literal['1m','5m','15m']='1m',mode:Literal['as_observed','research_reconstructed']='as_observed',
               cursor:int=Query(0,ge=0),limit:int=Query(2000,ge=1,le=2000)):
    try:selected,days,_=await bounded_rows(ticker,start,end,cutoff,mode,full_sessions=True)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    items=[];quality=[]
    for day in days:
        universe=await universe_as_of(db,str(day),cutoff)
        q=assess_session(ticker,str(day),selected,cutoff=cutoff,session_status='open',universe=universe)
        quality.append({k:v for k,v in q.items() if k!='minutes'})
        items.extend(aggregate(selected,q,int(interval[:-1])))
    items=[r for r in items if aware(start)<=aware(r['bar_start'])<aware(end)]
    return {'mode':mode,'interval':interval,'price_basis':'unadjusted','volume_unit':'shares','quality':quality,
            'data_revision':digest([[r.get('revision_ids',[]) for r in selected],[(q['date'],q['counts'],q['eligibility_reasons']) for q in quality]]),
            'items':items[cursor:cursor+limit],'next_cursor':cursor+limit if len(items)>cursor+limit else None,
            'notice':'事後重建不代表當時已知；缺棒不可當成無成交。'}


@router.get('/diagnostics')
async def diagnostics(ticker:str=Query(pattern=TICKER), date:date=Query(), cutoff:datetime=Query()):
    """One ticker/day, local evidence only; repairs require an explicit POST."""
    low=datetime.combine(date,datetime.min.time(),TZ).replace(hour=9)
    high=low.replace(hour=13,minute=25)
    try:
        selected,_,_=await bounded_rows(ticker,low,high,cutoff,'as_observed')
        universe=await universe_as_of(db,str(date),cutoff)
        value=assess_session(ticker,str(date),selected,cutoff=cutoff,session_status=calendar.session(date)['status'],universe=universe)
        value['issues']=[r for r in selected if r.get('quality') in ('conflict','unknown')]
        value['repair_preview']={'tickers':[ticker],'start':str(date),'end':str(date),'purpose':'repair','dry_run':True}
        value['notice']='先預覽指定標的及日期的回補；來源仍無資料或衝突時不自動判定完整。'
        return value
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc


@router.get('/source-gaps')
async def source_gaps(ticker:str=Query(pattern=TICKER),date:date=Query(),include_stream:bool=False):
    from stock_minute_gap_audit import audit, stream_evidence
    try:
        result = await audit(minute_ingestion,ticker,str(date))
        if include_stream and result['status']=='checked':
            from isolated_io import run_io
            try:
                result['stream_evidence'] = await run_io('flow-read', stream_evidence, minute_ingestion.folder,
                                                         ticker, str(date), result['issues'])
            except (ValueError, KeyError, TypeError, OSError, EOFError):
                result['stream_evidence'] = {'status':'archive_unavailable','counts':{},'items':[]}
        return result
    except (ValueError,KeyError,TypeError,OSError) as exc:
        raise HTTPException(409,getattr(exc,'reason_code','source_evidence_invalid')) from exc


class Dataset(BaseModel):
    ticker:str=Field(pattern=TICKER)
    start:datetime
    end:datetime
    cutoff:datetime
    mode:Literal['as_observed','research_reconstructed']='as_observed'
    universe_id:str


@router.post('/datasets',status_code=201)
async def dataset(payload:Dataset):
    universe=await db.get_minute_manifest('minute_universe_manifests',payload.universe_id)
    if not universe:raise HTTPException(404,'母體不存在')
    if payload.ticker not in {m['ticker'] for m in universe['members']}:raise HTTPException(422,'標的不在指定母體')
    try:
        selected,days,raw=await bounded_rows(payload.ticker,payload.start,payload.end,payload.cutoff,payload.mode)
        value=dataset_manifest(raw,cutoff=payload.cutoff,mode=payload.mode,universe_id=payload.universe_id,quality_version=VERSION)
        value['range']={'start':payload.start.isoformat(),'end':payload.end.isoformat()}
        if not universe.get('available_at') or aware(universe['available_at'])>aware(payload.cutoff):
            raise ValueError('universe_not_available_at_cutoff')
        value['quality']=[]
        for d in days:
            dated=universe if universe.get('date')==str(d) else await universe_as_of(db,str(d),payload.cutoff)
            value['quality'].append(assess_session(payload.ticker,str(d),selected,cutoff=payload.cutoff,
                                                   session_status='open',universe=dated))
        # Include range and quality in identity; different requests cannot collide.
        from stock_minute_dataset import digest
        value['dataset_id']=digest({k:v for k,v in value.items() if k not in ('created_at','dataset_id')})
        await db.save_minute_manifest('minute_dataset_manifests',value,day=str(payload.start.date()),version=value['schema_version'])
        return value
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
