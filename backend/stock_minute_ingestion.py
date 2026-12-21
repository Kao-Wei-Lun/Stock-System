"""Resumable single-request stock-minute worker using the existing shared quota."""
import asyncio
from datetime import datetime, date, time, timedelta
import json
import os
from pathlib import Path
import shutil
import uuid
from time import monotonic
from stock_bar_time import TZ
from stock_minute_dataset import observations, digest, select_observations
from stock_minute_history import history_pool_available, minute_failure, MinuteDataError
from stock_minute_coverage import VERSION as QUALITY_VERSION
from tw_trading_calendar import calendar
from archive_inventory import archive_files
from opportunity_queue import save_json

VERSION='stock-minute-ingestion-v1'
SUPPORTED={'stock','etf','etn','fund','reit'}


def dispatch_allowed(now, priority):
    t=now.time().replace(tzinfo=None)
    if time(8,30)<=t<time(16,35):return False
    if priority==3 and time(8,30)<=t<time(17):return False
    return True


def jobs_for(tickers, start, end, *, purpose='history', universe_id=None):
    start,end=date.fromisoformat(str(start)),date.fromisoformat(str(end))
    if start>end or (end-start).days>31 or start<date(2023,5,23):raise MinuteDataError('invalid_request_range')
    if purpose not in ('archive','repair','history'):raise MinuteDataError('invalid_purpose')
    import re
    if not tickers or len(tickers)>5000 or any(not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',t) for t in tickers):raise MinuteDataError('invalid_ticker')
    result=[];day=start
    while day<=end:
        state=calendar.session(day)['status']
        if state not in ('open','closed'):raise MinuteDataError('calendar_unavailable')
        if state=='open':
            for ticker in sorted(set(tickers)):
                value={'ticker':ticker,'date':str(day),'interval':'1m','purpose':purpose,
                       'universe_id':universe_id,'contract_version':VERSION,'priority':{'archive':1,'repair':2,'history':3}[purpose]}
                value['job_key']=digest({k:v for k,v in value.items() if k!='universe_id'});result.append(value)
        day+=timedelta(days=1)
    return result


class MinuteIngestion:
    def __init__(self, db, provider, folder, *, contract_path=None, budget=None):
        self.db,self.provider,self.folder=db,provider,Path(folder)
        self.contract_path=Path(contract_path) if contract_path else self.folder.parent/'.runtime'/'stock-minute-contracts.json'
        self.owner=f'{os.getpid()}:{uuid.uuid4().hex}'
        self.lock=asyncio.Lock();self.budget=budget;self.last_status={'version':VERSION,'state':'not_started'}
        self._seeded_dates=set()
        self._storage_cache=None
        self._storage_task=None
        from minute_archive import MinuteArchive
        self.archive=MinuteArchive(self.folder/'minute_evidence')
        self.db.minute_archive=self.archive
        from stock_reference_evidence import StockReferenceEvidence
        self.reference=StockReferenceEvidence(self.folder,self.provider)

    def contracts(self):
        if not self.contract_path.exists():return {}
        data=json.loads(self.contract_path.read_text(encoding='utf-8'))
        return data.get('contracts',{})

    def capacity(self):
        from stock_research_settings import settings
        config=settings()
        archive=self.folder/'minute_evidence'
        evidence_folders=[archive]+[self.folder/name for name in ('minute_source_requests','minute_ingestion_sources','minute_repairs','minute_source_contracts','minute_source_batches')]
        used=sum(size for folder in evidence_folders for _, size in archive_files(folder))
        free=shutil.disk_usage(self.folder).free
        budget=config['minute_budget_bytes'];minimum=max(2*1024**3,config['minimum_free_bytes'])
        return {'used_bytes':used,'free_bytes':free,'budget_bytes':budget,'minimum_free_bytes':minimum,
                'allowed':used<budget and free>=minimum,'archive_hot_days':config['archive_hot_days'],'automatic_evidence_deletion':False}

    def contract_for(self, ticker):
        from capital_flow import instrument
        contracts=self.contracts();market='OTC' if ticker.endswith('.TWO') else 'TSE'
        return contracts.get(ticker) or contracts.get(f'{market}:{instrument({"ticker":ticker})}',{})

    async def storage_status(self):
        now=monotonic()
        if self._storage_cache and now-self._storage_cache[0]<60:return self._storage_cache[1]
        if self._storage_task is None or self._storage_task.done():
            self._storage_task=asyncio.create_task(self._refresh_storage())
            self._storage_task.add_done_callback(lambda t:t.exception() if not t.cancelled() else None)
        return await asyncio.shield(self._storage_task)

    async def _refresh_storage(self):
        from isolated_io import run_io
        value=await run_io('minute-storage',self.capacity)
        value['database_bytes']=await self.db.minute_storage_bytes()
        value['allowed']=value['allowed'] and value['database_bytes']+value['used_bytes']<value['budget_bytes']
        value['used_pct']=100*(value['database_bytes']+value['used_bytes'])/value['budget_bytes']
        value['warning']=value['used_pct']>=80
        self._storage_cache=(monotonic(),value)
        return value

    async def capture(self, payload, ticker, *, contract=None):
        from stock_research_settings import enabled
        if not enabled('minute_capture'):return None
        # Unknown contracts are still preserved as unknown evidence; they cannot
        # silently become usable research through a UI setting.
        if not (await self.storage_status())['allowed']:raise MinuteDataError('capacity_reached')
        contract=contract or self.contract_for(ticker)
        rows=observations(payload,ticker,received_at=datetime.now(TZ).isoformat(),contract=contract)
        count=await self.db.save_minute_observations(rows)
        # Until a source contract is verified keep the existing legacy writer,
        # but never classify those legacy rows as research-ready evidence.
        return count if contract.get('verified') and contract.get('evidence_ref') and contract.get('timestamp_label') in ('start','end') else None

    async def enqueue(self, tickers, start, end, *, purpose='history', universe_id=None, dry_run=True, now=None,
                      priority_tickers=()):
        now=now or datetime.now(TZ)
        if date.fromisoformat(str(end))>now.date():raise MinuteDataError('invalid_request_range')
        jobs=jobs_for(tickers,start,end,purpose=purpose,universe_id=universe_id)
        if not dry_run:
            for value in jobs:
                # Dispatch order is not part of the immutable job identity. A
                # restart must reuse the same archive jobs even if ranks change.
                if purpose=='archive' and value['ticker'] in priority_tickers:
                    value['priority']=0
                await self.db.enqueue_minute_job(value,now.isoformat())
        return {'dry_run':dry_run,'estimated_requests':len(jobs),'minimum_spacing_seconds':1.1,
                'minimum_spacing_duration_seconds':round(len(jobs)*1.1,1),'jobs':[j['job_key'] for j in jobs]}

    async def _seed_archive(self, manifest, now):
        from stock_research_pipeline import discovery_candidates, read_discovery

        day=manifest['date']
        tickers=[r['ticker'] for r in manifest['members'] if r['instrument_type'] in SUPPORTED]
        # The predeclared first 20 are also needed by the next-session report.
        # Only reorder the frozen roster. No second requests or late additions.
        try:
            signals=await asyncio.to_thread(read_discovery,self.folder,day,now)
            candidates=discovery_candidates(signals)
        except ValueError:
            candidates=[]
        await self.enqueue(tickers,day,day,purpose='archive',universe_id=digest(manifest),
                           dry_run=False,now=now,priority_tickers=set(candidates))
        self._seeded_dates.add(day)

    async def archive_today(self, now):
        if now.time().replace(tzinfo=None)<time(16,35) or calendar.session(now.date())['status']!='open':return
        day=str(now.date())
        if day in self._seeded_dates:return
        existing=await self.db.list_minute_manifests('minute_universe_manifests',day,limit=1)
        if existing:
            await self._seed_archive(existing[0],now)
            return
        from capital_flow import instrument
        rows=await self.db.list_tw_equity_universe(active_only=True,include_etf=True,markets=['TSE','OTC'])
        if not rows:return
        members=[{'ticker':r['ticker'],'market':r.get('market'),'instrument_type':instrument(r),
                  'sector':r.get('sector'),'universe_source_date':r.get('latest_snapshot_date'),'eligibility':'unknown'} for r in rows]
        # Keep unknown statuses in the denominator. Dated exclusions are attached
        # as evidence, never inferred from a failed candle request.
        exclusions=await self.db.get_tw_day_exclusions([r['ticker'] for r in members],day,set())
        value={'version':VERSION,'date':day,'available_at':now.isoformat(),'members':members,'dated_eligibility':exclusions,
               'universe_basis':'current_database_registry','historical_universe_verified':False}
        # MySQL DATE/DATETIME values are evidence metadata, not raw candle
        # numbers. Normalize before hashing so persistence and queue references
        # share the exact same JSON representation on the real database.
        from fastapi.encoders import jsonable_encoder
        value=jsonable_encoder(value)
        # Freeze roster before seeding children. A crash resumes this SAME roster
        # and stable per-symbol/day job keys, not a freshly selected winner set.
        await self.db.save_minute_manifest('minute_universe_manifests',value,day=day,version=VERSION)
        await self._seed_archive(value,now)

    async def _assess_job(self, job, manifest):
        from minute_eligibility import assess_session

        ticker, day = job['ticker'], job['date']
        cutoff = datetime.now(TZ).isoformat()
        rows = await self.db.read_minute_observations(
            ticker, day + 'T09:00:00+08:00', day + 'T13:25:00+08:00',
        )
        if len(rows) >= 10000:
            raise MinuteDataError('revision_limit')
        selected = select_observations(rows, cutoff=cutoff, mode='as_observed')
        return assess_session(ticker, day, selected, cutoff=cutoff,
                              session_status=calendar.session(day)['status'], universe=manifest)

    async def tick(self, now=None):
        from stock_research_settings import enabled
        if not enabled('minute_collection'):
            self.last_status={'version':VERSION,'state':'disabled'};return 0
        if self.lock.locked():return 0
        now=now or datetime.now(TZ)
        if not dispatch_allowed(now,1):
            self.last_status={'version':VERSION,'state':'waiting','at':now.isoformat(),'reason_code':'outside_dispatch_window'};return 0
        async with self.lock:
            await self.archive_today(now)
            if self.budget and (self.budget.factor!=1 or self.budget.cooldown_seconds>0):
                self.last_status={'version':VERSION,'state':'blocked','reason_code':'quota_guard'};return 0
            # Claiming while every manager is cooling down burns attempts on
            # the next ticker without sending that ticker's request.
            if not history_pool_available(self.provider):
                self.last_status={'version':VERSION,'state':'waiting','at':now.isoformat(),
                                  'reason_code':'history_pool_unavailable'}
                return 0
            if self.budget and hasattr(self.budget,'activity'):
                activity=self.budget.activity()
                if activity['queued_requests'] or activity['inflight_requests']:
                    self.last_status={'version':VERSION,'state':'waiting','at':now.isoformat(),'reason_code':'yield_to_existing_candle_work'};return 0
            if hasattr(self.provider,'fetch_stock_research_reference') and calendar.session(now.date())['status']=='open' and now.hour>=16:
                await self.reference.corporate(now)
            allow_history=dispatch_allowed(now,3) and await self.db.minute_history_requests(str(now.date()))<300
            job=await self.db.claim_minute_job(self.owner,now.isoformat(),allow_history=allow_history)
            if not job:
                self.last_status={'version':VERSION,'state':'idle','at':now.isoformat(),'reason_code':'no_dispatchable_jobs'};return 0
            async def heartbeat():
                while True:
                    await asyncio.sleep(30)
                    await self.db.heartbeat_minute_job(job['job_key'],self.owner,datetime.now(TZ).isoformat())
            pulse=asyncio.create_task(heartbeat())
            source_ref=None
            archived=False
            try:
                contract=self.contract_for(job['ticker'])
                if job['date']>=str(now.date()) and now.time().replace(tzinfo=None)<time(16,35):raise MinuteDataError('source_not_final')
                manifest=await self.db.get_minute_manifest('minute_universe_manifests',job['universe_id']) if job.get('universe_id') else None
                received=[];source_hash=None
                contract_ready = (contract.get('verified') and contract.get('evidence_ref')
                                  and contract.get('timestamp_label') in ('start', 'end')
                                  and contract.get('volume_unit') in ('shares', 'lots'))
                if not contract_ready:
                    from minute_eligibility import evidence
                    exclusions, no_trade, _ = evidence(manifest, job['ticker'], job['date'])
                    if not (exclusions or no_trade):
                        raise MinuteDataError('source_contract_unverified')
                quality = await self._assess_job(job, manifest)
                reused = quality['status'] in ('complete', 'not_applicable')
                if not reused:
                    if not contract_ready:
                        raise MinuteDataError('source_contract_unverified')
                    if not (await self.storage_status())['allowed']:raise MinuteDataError('capacity_reached')
                    from stock_minute_source_cache import check_payload
                    previous=job.get('last_result') or {}
                    if previous.get('reason_code')=='source_response_unpublished':
                        attempt=previous['source_attempt']
                        source_ref=f"minute_ingestion_sources/{job['date']}/{job['job_key']}-{attempt}.json"
                        record=await asyncio.to_thread(lambda: json.loads((self.folder/source_ref).read_text(encoding='utf-8')))
                        payload=check_payload(record['payload'],job['ticker'],job['date'],'1')
                        if record['payload_hash']!=digest(payload) or record.get('contract_hash')!=digest(contract):
                            raise MinuteDataError('source_hash_mismatch')
                        archived=True
                    else:
                        attempt=job['attempts']
                        payload=await self.provider.fetch_stock_historical_candles(job['ticker'].split('.')[0],
                            from_date=job['date'],to_date=job['date'],timeframe='1',adjusted=False,sort='asc')
                        check_payload(payload,job['ticker'],job['date'],'1')
                        source_ref=f"minute_ingestion_sources/{job['date']}/{job['job_key']}-{attempt}.json"
                        record={'state':'received','ticker':job['ticker'],'date':job['date'],'timeframe':'1',
                                'received_at':datetime.now(TZ).isoformat(),'payload':payload,'payload_hash':digest(payload),
                                'contract_hash':digest(contract),'evidence_ref':source_ref}
                    received=observations(payload,job['ticker'],received_at=record['received_at'],contract=contract)
                    if any(r['bar_start'][:10]!=job['date'] for r in received):raise MinuteDataError('source_not_final')
                    source_hash=digest(payload['data'])
                    if not archived:
                        await asyncio.to_thread(save_json,self.folder/source_ref,record)
                        archived=True
                        await asyncio.to_thread(save_json,self.folder/'minute_source_requests'/(digest([job['ticker'],job['date'],'1'])+'.json'),record)
                    await self.db.save_minute_observations(received)
                    quality = await self._assess_job(job, manifest)
                await self.db.save_minute_manifest('minute_quality_daily',quality,day=job['date'],ticker=job['ticker'],version=QUALITY_VERSION)
                result={'state':'succeeded' if quality['status'] in ('complete','not_applicable') else 'partial','reason_code':quality['status'] if quality['status'] in ('complete','not_applicable') else 'pending_coverage_check','quality':quality['status'],'received':len(received)}
                result.update(source_hash=source_hash,source_evidence_ref=source_ref,counts=quality['counts'],
                              reused_local_evidence=reused)
                unchanged=bool(source_hash and source_hash==(job.get('last_result') or {}).get('source_hash'))
                if result['state']=='partial' and job.get('source_retry'):
                    result['reason_code']='source_retry_unresolved'
                elif result['state']=='partial' and unchanged:
                    # Repeating the same response cannot repair absent source bars.
                    # This stops downloads, NOT the unresolved quality assessment.
                    result['reason_code']='source_unchanged_unresolved'
                elif result['state']=='partial' and job['attempts']<=3:
                    result.update(state='retry_wait',next_retry_at=(datetime.now(TZ)+timedelta(minutes=(10,30,60)[job['attempts']-1])).isoformat())
            except asyncio.CancelledError:
                await self.db.finish_minute_job(job['job_key'],self.owner,{'state':'blocked','reason_code':'request_lifecycle_unknown'},datetime.now(TZ).isoformat())
                raise
            except Exception as exc:
                error=minute_failure(exc)
                if archived and not isinstance(exc, MinuteDataError):
                    # A durable response remains valid after a publication
                    # failure. Retry the local copy, keeping its receipt time.
                    error={'reason_code':'source_response_unpublished','source_attempt':attempt,
                           'source_evidence_ref':source_ref,'publication_error':error['reason_code']}
                retry=error['reason_code'] in ('source_not_final','not_found_unknown','provider_timeout','connection_failed',
                                              'rate_limited','history_pool_unavailable','source_response_unpublished') and job['attempts']<=3
                if job.get('source_retry') and not archived:
                    retry=False
                result={'state':'retry_wait' if retry else 'blocked',**error}
                if retry:result['next_retry_at']=(datetime.now(TZ)+timedelta(minutes=(10,30,60)[job['attempts']-1])).isoformat()
            finally:
                pulse.cancel()
                await asyncio.gather(pulse,return_exceptions=True)
            await self.db.finish_minute_job(job['job_key'],self.owner,result,datetime.now(TZ).isoformat())
            self.last_status={'version':VERSION,'at':datetime.now(TZ).isoformat(),**result}
            return 1
