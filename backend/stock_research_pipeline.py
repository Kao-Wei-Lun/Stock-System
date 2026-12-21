"""Bounded local, prospective research workflow. No broker or order operations."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta, time
import json
from pathlib import Path
import re
from stock_bar_time import TZ
from stock_minute_dataset import aware, digest
from stock_strategy_registry import registry, VERSION
from stock_dataset_service import freeze_day
from opportunity_queue import save_json
from tw_trading_calendar import calendar


def read_discovery(folder,source,now):
    path=Path(folder)/'market_discovery'/f'signals_{source}.json'
    try:
        signals=json.loads(path.read_text(encoding='utf-8'))
    except (ValueError,OSError) as exc:
        raise ValueError('candidate_source_missing') from exc
    try:
        if (signals.get('date')!=source or signals.get('status')!='available' or aware(signals['as_of'])>now
                or not isinstance(signals.get('items'),list)
                or any(not isinstance(row,dict) or not isinstance(row.get('ticker',''),str) for row in signals['items'])):
            raise ValueError
    except (KeyError,TypeError,ValueError,AttributeError) as exc:
        raise ValueError('candidate_source_unavailable') from exc
    return signals


def discovery_candidates(signals):
    # Deduplicate in original discovery order. Admission and archive scheduling
    # must agree on the same fixed cap, independent of any subsequent returns.
    return list(dict.fromkeys(row['ticker'] for row in signals['items'] if row.get('ticker')))[:20]


class ResearchPipeline:
    def __init__(self,db,plans,research,folder):
        self.db,self.plans,self.research,self.folder=db,plans,research,Path(folder)
        self.path=self.folder/'stock_research'/'pipeline.json';self.lock=asyncio.Lock()

    def status(self):
        try:return json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError,ValueError):return {'status':'waiting','items':[],'reason':'not_run'}

    async def save(self,value):
        await asyncio.to_thread(save_json,self.path,value)
        return value

    async def tick(self,now=None):
        from stock_research_settings import enabled
        if not enabled('research_pipeline'):return {'status':'disabled'}
        if self.lock.locked():return {'status':'busy'}
        now=now or datetime.now(TZ)
        async with self.lock:
            state=self.status();state.update(checked_at=now.isoformat(),version='local-research-pipeline-v1',
                notice='固定候選、固定策略與成本門檻；草稿不代表交易機會或已證實勝率。')
            # Never backdate a freeze or admit a plan during its target session.
            if time(8,45)<=now.time().replace(tzinfo=None)<time(16,35):
                state.update(status='waiting',reason='outside_preparation_window');return await self.save(state)
            source=calendar.previous_or_same(now.date() if now.hour>=16 else now.date()-timedelta(days=1))
            source=str(source);target=None
            for offset in range(1,15):
                candidate=datetime.fromisoformat(source).date()+timedelta(days=offset)
                if calendar.session(candidate)['status']=='unknown':break
                if calendar.session(candidate)['status']=='open':target=str(candidate);break
            if not target or target<str(now.date()):
                state.update(status='blocked',reason='calendar_or_target_unavailable');return await self.save(state)
            if state.get('source_date')!=source:state.update(source_date=source,target_session=target,items=[])
            try:
                async with asyncio.timeout(90):
                    await self.prepare(state,source,target,now)
                    if now.hour>=20:await self.research_completed(state,source,now)
                state.update(status='ready' if any(r.get('status')=='frozen' for r in state['items']) else 'blocked')
            except TimeoutError:state.update(status='partial',reason='local_work_time_budget')
            except Exception as exc:
                state.update(status='error',reason=type(exc).__name__)
                await self.save(state)
                raise
            state['counts']=dict(Counter(r.get('status','unknown') for r in state['items']))
            return await self.save(state)

    async def prepare(self,state,source,target,now):
        try:
            signals=await asyncio.to_thread(read_discovery,self.folder,source,now)
        except ValueError as exc:
            state['reason']=str(exc)
            return
        candidates=discovery_candidates(signals)
        names={r['ticker']:r.get('name') or r['ticker'] for r in signals.get('items',[]) if r.get('ticker')}
        state.update(candidate_count=len(candidates),candidate_source_hash=digest(signals),reason='evidence_pending' if candidates else 'no_candidates')
        existing=await asyncio.to_thread(self.plans.store.list,target_session=target,limit=200)
        # Unvisited candidates go first; repeated failures must not starve later rows.
        checked={r['ticker']:r['checked_at'] for r in state['items']}
        candidates.sort(key=lambda ticker:checked.get(ticker,''))
        from stock_plan_service import daily_plan_sessions, benchmark_ticker
        from stock_minute_ingestion import dispatch_allowed
        dates=daily_plan_sessions(datetime.fromisoformat(source).date())
        reference=getattr(getattr(self.plans,'ingestion',None),'reference',None)
        work=0
        reference_budget=2
        for ticker in candidates:
            previous=[r for r in state['items'] if r['ticker']==ticker]
            if len(previous)==len(registry()) and all(r.get('status') in ('frozen','cancelled') for r in previous):continue
            if previous and (now-aware(previous[-1]['checked_at'])).total_seconds()<3600:continue
            if work>=2:break  # At most eight drafts and two raw daily references per tick.
            work+=1
            state['items']=[r for r in state['items'] if r['ticker']!=ticker]
            draft_at=now
            # Independent daily references must not wait for a complete minute
            # session. The plan still requires all original admission checks.
            if (reference and len(dates)==23 and dispatch_allowed(now,1)
                    and re.fullmatch(r'[0-9]{4}\.TW(?:O)?',ticker)):
                for symbol in (benchmark_ticker(ticker),ticker):
                    if not reference_budget:
                        break
                    if await asyncio.to_thread(reference.daily_record_exists,symbol,dates):
                        continue
                    reference_budget-=1
                    available_at=await reference.collect_daily(symbol,dates,now)
                    if available_at:
                        draft_at=max(draft_at,available_at)
            try:dataset=await freeze_day(self.db,ticker,source,now)
            except ValueError as exc:
                state['items'].append(dict(ticker=ticker,name=names[ticker],status='blocked',reason=str(exc),checked_at=now.isoformat()));continue
            for rule in registry():
                identity=rule['strategy_id'];old=next((p for p in existing if p['ticker']==ticker and p['strategy_id']==identity
                    and (p.get('origin')=='pipeline_v1' or p.get('freeze_event') or p.get('latest_event',{}).get('lifecycle_status')=='cancelled')),None)
                item=dict(ticker=ticker,name=names[ticker],strategy_id=identity,checked_at=now.isoformat())
                try:
                    # A manual cancellation or existing freeze is never undone.
                    if old and (old.get('freeze_event') or old.get('latest_event',{}).get('lifecycle_status')=='cancelled'):
                        item.update(status='frozen' if old.get('active_revision') else 'cancelled',plan_id=old['plan_id'],revision=old['revision'])
                    else:
                        plan=await self.plans.draft(ticker,identity,source,target,[dataset['dataset_id']],now=draft_at,origin='pipeline_v1',
                            **({'plan_id':old['plan_id'],'expected_revision':old['revision']} if old else {}))
                        item.update(plan_id=plan['plan_id'],revision=plan['revision'],status='blocked',
                            reasons=plan.get('evidence_reasons',[])+plan.get('conditions',{}).get('reasons',[]))
                        # Admission uses existing quality/strategy gates, before 08:45 only.
                        if target>str(draft_at.date()) or draft_at.time().replace(tzinfo=None)<time(8,45):
                            await asyncio.to_thread(self.plans.store.freeze,plan['plan_id'],plan['revision'],now=draft_at)
                            await asyncio.to_thread(self.plans.store.export_signals,self.folder,str(draft_at.date()))
                            item.update(status='frozen',reasons=[])
                except ValueError as exc:item.update(status='blocked',reason=str(exc))
                state['items'].append(item)
                await self.save(state)  # Durable progress; store itself prevents frozen revision mutation.

    async def research_completed(self,state,day,now):
        # Once daily, stable cohort: alphabetically first observed candidate per date,
        # all its predeclared strategies. Bounded at 250 dates / 1,000 plans.
        if state.get('research_date')==day:return
        prior=await asyncio.to_thread(self.research.store.by_key,'pipeline-'+day)
        if prior:
            state.update(research_date=day,research_run_id=prior['run_id'],research_reason='already_submitted');return
        if await asyncio.to_thread(self.research.store.pending):
            state['research_reason']='research_worker_busy';return
        cohort={};truncated=False
        for offset in range(0,20000,200):
            rows=await asyncio.to_thread(self.plans.store.list,limit=200,offset=offset)
            for p in rows:
                if p.get('freeze_event') and p['target_session']<=day:
                    cohort.setdefault(p['target_session'],[]).append(p)
            if len(rows)<200:break
        else:truncated=True
        if not cohort:state['research_reason']='no_frozen_completed_plans';return
        refs=[];datasets=[];rules=set()
        for session in sorted(cohort)[:250]:
            ticker=min(p['ticker'] for p in cohort[session]);plans=[p for p in cohort[session] if p['ticker']==ticker]
            try:d=await freeze_day(self.db,ticker,session,now)
            except ValueError:continue  # Missing session remains a gap in research, never a zero return.
            datasets.append(d['dataset_id'])
            for p in plans:refs.append({'plan_id':p['plan_id'],'revision':p['revision']});rules.add(p['strategy_id'])
        if not refs:state['research_reason']='execution_datasets_missing';return
        costs=[k for k,v in self.research.costs().items() if v.get('verified') and v.get('effective_from','9999')<=min(cohort) and v.get('effective_through','')>=max(cohort)]
        if not costs:state['research_reason']='cost_version_unavailable';return
        parameters=dict(strategy_version=VERSION,strategy_ids=sorted(rules),dataset_ids=sorted(set(datasets)),plan_refs=refs,
                        cost_version=sorted(costs)[-1],split_version='120-20-20-purge10-v1')
        result=await self.research.submit(parameters,'pipeline-'+day)
        state.update(research_date=day,research_run_id=result['run_id'],research_reason='submitted',
                     research_cohort='first_ticker_per_session_all_frozen_strategies',research_cohort_truncated=truncated or len(cohort)>250)
