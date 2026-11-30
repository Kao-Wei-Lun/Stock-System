"""Durable, checkpointed research queue, separate from quote executors and ledgers."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
import uuid
from stock_bar_time import TZ
from stock_minute_dataset import digest,encoded,select_observations,aware
from stock_observation_plans import evaluate_plan
from stock_strategy_registry import registry,VERSION
from stock_execution_research import execute,metrics,portfolio,chronological_splits,VERSION as EXECUTION_VERSION


class RunStore:
    def __init__(self,path):self.path=Path(path)
    def connect(self,write=False):
        if not write and not self.path.exists():return None
        if write:self.path.parent.mkdir(parents=True,exist_ok=True)
        c=sqlite3.connect(str(self.path) if write else self.path.resolve().as_uri()+'?mode=ro',uri=not write,timeout=5)
        c.row_factory=sqlite3.Row
        if write:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute('CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY,idempotency_key TEXT UNIQUE,parameter_hash TEXT,state TEXT,created_at TEXT,payload TEXT)')
        return c
    def get(self,identity):
        c=self.connect()
        if c is None:return None
        try:
            row=c.execute('SELECT payload FROM runs WHERE run_id=?',(identity,)).fetchone()
            return json.loads(row[0]) if row else None
        finally:c.close()
    def list(self,limit=50):
        c=self.connect()
        if c is None:return []
        try:return [json.loads(r[0]) for r in c.execute('SELECT payload FROM runs ORDER BY rowid DESC LIMIT ?',(min(limit,100),))]
        finally:c.close()
    def pending(self):
        c=self.connect()
        if c is None:return []
        try:return [json.loads(r[0]) for r in c.execute("SELECT payload FROM runs WHERE state IN ('queued','running') ORDER BY rowid LIMIT 1")]
        finally:c.close()
    def by_key(self,key):
        c=self.connect()
        if c is None:return None
        try:
            row=c.execute('SELECT payload FROM runs WHERE idempotency_key=?',(key,)).fetchone()
            return json.loads(row[0]) if row else None
        finally:c.close()
    def submit(self,parameters,material,key):
        fingerprint=digest(parameters);c=self.connect(True)
        try:
            c.execute('BEGIN IMMEDIATE');old=c.execute('SELECT * FROM runs WHERE idempotency_key=?',(key,)).fetchone()
            if old:
                if old['parameter_hash']!=fingerprint:raise ValueError('idempotency_conflict')
                c.rollback();return json.loads(old['payload'])
            run={'schema_version':'stock-research-run-v1','run_id':uuid.uuid4().hex,'parameters':parameters,'material':material,
                 'state':'queued','created_at':datetime.now(TZ).isoformat(),'checkpoint':0,'outcomes':[],
                 'strategy_version':VERSION,'execution_version':EXECUTION_VERSION,'random_seed':271027,
                 'attempt_number':c.execute('SELECT count(*) FROM runs').fetchone()[0]+1,'cancel_requested':False,
                 'rules':registry(),'elapsed_seconds':0,'progress':0,'research_only':True}
            c.execute('INSERT INTO runs VALUES (?,?,?,?,?,?)',(run['run_id'],key,fingerprint,run['state'],run['created_at'],encoded(run)));c.commit();return run
        except BaseException:c.rollback();raise
        finally:c.close()
    def save(self,run):
        c=self.connect(True)
        try:
            c.execute('BEGIN IMMEDIATE')
            old=json.loads(c.execute('SELECT payload FROM runs WHERE run_id=?',(run['run_id'],)).fetchone()[0])
            run['cancel_requested']=old.get('cancel_requested',False) or run.get('cancel_requested',False)
            if run['cancel_requested']:run['state']='cancelled'
            c.execute('UPDATE runs SET payload=?,state=? WHERE run_id=?',(encoded(run),run['state'],run['run_id']));c.commit()
        finally:c.close()
    def cancel(self,identity):
        run=self.get(identity)
        if not run:raise ValueError('run_not_found')
        if run['state'] not in ('completed','failed','cancelled'):run['cancel_requested']=True;self.save(run)
        return run


def evaluate_one(plan,rows,cost):
    # A stored first trigger is the admission event. Later repaired paths cannot
    # create a fresh, earlier entry for an already observed plan.
    event=plan.get('trigger_event')
    unavailable = {'ticker':plan['ticker'],'strategy_id':plan['strategy_id'],'date':plan['target_session'],
                   'status':'unavailable'}
    if not event:
        return [{**unavailable,'reason':'no_durable_trigger'}]
    signal={**event,'ticker':plan['ticker'],'strategy_id':plan['strategy_id'],'atr14':plan['features']['atr14'],
            'plan_created_at':plan['created_at'],'frozen_score':plan.get('total_score'),'market_regime':plan['features'].get('market_regime','unknown')}
    if aware(signal['available_at'])<aware(plan['available_at']):return [{**unavailable,'reason':'trigger_precedes_freeze'}]
    if str(aware(signal['available_at']).date()) != plan['target_session']:
        return [{**unavailable,'reason':'trigger_outside_target_session'}]
    return [execute(signal,rows,cost,friction=factor) for factor in (1,1.5,2)]


def execution_dataset(plan, datasets):
    day, ticker = plan['target_session'], plan['ticker']
    matches = [d for d in datasets if any(
        row['ticker'] == ticker and row['bar_start'][:10] == day for row in d['selected']
    )]
    if not matches:
        raise ValueError('plan_execution_dataset_missing')
    if len(matches) != 1:
        raise ValueError('ambiguous_plan_execution_dataset')
    return matches[0]


def summarize(run):
    from stock_execution_research import compare
    outcomes=run['outcomes'];groups={};splits=chronological_splits(run['material']['session_dates'])
    if run['material'].get('missing_sessions'):
        splits.update(status='incomplete_session_history',folds=[],missing_sessions=run['material']['missing_sessions'])
    test_days={d for f in splits['folds'] for d in f['test']}
    for rule in run['parameters']['strategy_ids']:
        group={str(f):metrics([r for r in outcomes if r['strategy_id']==rule and r.get('friction_multiplier',1)==f],run['material']['session_dates']) for f in (1,1.5,2)}
        base=[r for r in outcomes if r['strategy_id']==rule and r.get('friction_multiplier',1)==1]
        group['portfolio']=portfolio(base)
        test=[r for r in base if r.get('date') in test_days]
        group['out_of_sample']=metrics(test,sorted(test_days));group['out_of_sample_portfolio']=portfolio(test);groups[rule]=group
    comparisons={};baseline='baseline_opening_retest';plans=run['material']['plans']
    cohort=lambda s:{(p['ticker'],p['target_session'],tuple(sorted(p['dataset_ids'])),p.get('execution_dataset_id'))
                     for p in plans if p['strategy_id']==s and p['target_session'] in test_days}
    for rule in groups:
        if rule==baseline:continue
        candidate=[r for r in outcomes if r['strategy_id']==rule and r.get('date') in test_days and r.get('friction_multiplier',1)==1]
        control=[r for r in outcomes if r['strategy_id']==baseline and r.get('date') in test_days and r.get('friction_multiplier',1)==1]
        stress=metrics([r for r in outcomes if r['strategy_id']==rule and r.get('date') in test_days and r.get('friction_multiplier')==1.5])['mean_net_pnl']
        pa,pb=portfolio(candidate),portfolio(control)
        missing_evidence = any(r['status'] in ('unresolved','inconclusive') or
                               r['status']=='unavailable' and r.get('reason')!='no_durable_trigger'
                               for r in candidate+control)
        comparisons[rule]=compare(candidate,control,same_cohort=bool(cohort(rule)) and cohort(rule)==cohort(baseline) and not missing_evidence,
                                  candidate_dd=pa['max_drawdown'],baseline_dd=pb['max_drawdown'],stress_mean=stress)
    return {'status':'research_completed' if splits['status']=='available' else 'insufficient_history','strategies':groups,'candidate_count':len(plans),
            'trigger_count':sum(bool(p.get('trigger_event')) for p in run['material']['plans']),
            'splits':splits,'comparisons':comparisons,
            'attempt_number':run['attempt_number'],'notice':'離線執行假設研究，未證實提高勝率或兼顧回撤與機會。缺資料與未解交易不得當成打平。'}


class StockResearchService:
    def __init__(self,db,plans,folder):
        self.db,self.plans,self.folder=db,plans,Path(folder)
        self.store=RunStore(self.folder/'stock_research'/'runs.sqlite3');self.task=None;self.executor=None
        self.cost_path=self.folder.parent/'.runtime'/'stock-research-costs.json'

    def costs(self):
        path=self.cost_path if self.cost_path.exists() else Path(__file__).parent/'research_costs'/'stock_standard_2026.json'
        value=json.loads(path.read_text(encoding='utf-8'))
        return value.get('versions',{})

    async def submit(self,parameters,key):
        from stock_research_settings import enabled
        if not enabled('execution_research'):raise ValueError('feature_disabled')
        if parameters['strategy_version']!=VERSION:raise ValueError('strategy_version_mismatch')
        valid={r['strategy_id'] for r in registry()}
        if not set(parameters['strategy_ids'])<=valid:raise ValueError('unknown_strategy')
        datasets=[];dates=set();incomplete_dates=set();plans=[];used_datasets=set();seen_refs=set()
        for identity in dict.fromkeys(parameters['dataset_ids']):
            d=await self.db.get_minute_manifest('minute_dataset_manifests',identity)
            if not d:raise ValueError('dataset_not_found')
            if aware(d['cutoff'])>datetime.now(TZ):raise ValueError('future_dataset')
            datasets.append(d)
        for ref in parameters['plan_refs']:
            key_ref=(ref['plan_id'],ref['revision'])
            if key_ref in seen_refs:raise ValueError('duplicate_plan_reference')
            seen_refs.add(key_ref)
            history=await asyncio.to_thread(self.plans.store.history,ref['plan_id'])
            p=next((r for r in history['revisions'] if r['revision']==ref['revision']),None)
            freeze=next((r for r in history['events'] if r['revision']==ref['revision'] and r['lifecycle_status']=='frozen'),None)
            if not p or not freeze:raise ValueError('plan_revision_not_frozen')
            if p['strategy_id'] not in parameters['strategy_ids']:raise ValueError('plan_strategy_mismatch')
            target_dataset=execution_dataset(p,datasets)
            used_datasets.add(target_dataset['dataset_id'])
            dates.add(p['target_session'])
            if not any(q['ticker']==p['ticker'] and q['date']==p['target_session'] and q['status']=='complete'
                       for q in target_dataset.get('quality',[])):
                incomplete_dates.add(p['target_session'])
            trigger=next((r for r in history['events'] if r['revision']==ref['revision'] and r['lifecycle_status']=='triggered'),None)
            reference=getattr(getattr(self.plans,'ingestion',None),'reference',None)
            limits=await asyncio.to_thread(reference.limits,p['ticker'],p['target_session'],trigger['available_at']) if reference and trigger else {}
            plans.append({**p,'available_at':freeze['available_at'],'trigger_event':trigger,'session_reference':limits,
                          'execution_dataset_id':target_dataset['dataset_id']})
        datasets=[d for d in datasets if d['dataset_id'] in used_datasets]
        if len({r['mode'] for r in datasets})!=1:raise ValueError('mixed_dataset_modes')
        costs=self.costs();cost=costs.get(parameters['cost_version'])
        if not cost:raise ValueError('cost_version_unavailable')
        if cost.get('version')!=parameters['cost_version']:raise ValueError('cost_version_mismatch')
        from stock_execution_research import checked_cost
        for p in plans:checked_cost(cost,p['target_session'])
        try:git=await asyncio.to_thread(subprocess.check_output,['git','rev-parse','HEAD'],cwd=self.folder.parent,text=True,timeout=5)
        except (OSError,subprocess.SubprocessError):git='unknown'
        from tw_trading_calendar import calendar
        missing=set(incomplete_dates)
        if dates:
            low=datetime.fromisoformat(min(dates)).date();high=datetime.fromisoformat(max(dates)).date()
            while low<=high:
                session=calendar.session(low)['status']
                if session=='unknown' or session=='open' and str(low) not in dates:missing.add(str(low))
                low+=timedelta(days=1)
        material={'plans':plans,'datasets':datasets,'cost':cost,'session_dates':sorted(dates-incomplete_dates),
                  'missing_sessions':sorted(missing),'git_revision':git.strip(),
                  'dataset_hash':digest(datasets),'plan_hash':digest(plans),'cost_hash':digest(cost)}
        result=await asyncio.to_thread(self.store.submit,parameters,material,key);self.start();return public(result)

    def start(self):
        if self.task is None or self.task.done():self.task=asyncio.create_task(self.work())

    async def stop(self):
        if self.task and not self.task.done():self.task.cancel()
        if self.task:
            try:await self.task
            except asyncio.CancelledError:pass
        if self.executor:self.executor.shutdown(wait=False,cancel_futures=True);self.executor=None

    async def work(self):
        if self.executor is None:self.executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='stock-research')
        while True:
            from stock_research_settings import enabled
            if not enabled('execution_research'):
                await asyncio.sleep(2);continue
            pending=await asyncio.to_thread(self.store.pending)
            if not pending:
                await asyncio.sleep(2);continue
            run=pending[0]
            started=datetime.now(TZ);run['state']='running';await asyncio.to_thread(self.store.save,run)
            try:
                for index in range(run['checkpoint'],len(run['material']['plans'])):
                    if not enabled('execution_research'):run['state']='queued';break
                    if (await asyncio.to_thread(self.store.get,run['run_id']))['cancel_requested']:run['state']='cancelled';break
                    if run['elapsed_seconds']+(datetime.now(TZ)-started).total_seconds()>1800:raise ValueError('research_deadline')
                    p=run['material']['plans'][index];day=p['target_session']
                    selected=await self.execution_rows(p,run['material']['datasets']) if p.get('trigger_event') else []
                    admission=(p.get('trigger_event') or {}).get('available_at',p.get('available_at',day+'T00:00:00+08:00'))
                    session_limits=p.get('session_reference')
                    for row in selected:
                        limits=session_limits if session_limits is not None else row.get('source_contract',{}).get('session_limits',{}).get(day,{})
                        if limits.get('verified') and limits.get('evidence_ref') and limits.get('available_at') and aware(limits['available_at'])<=aware(admission):
                            row.update(limit_up=limits.get('upper'),limit_down=limits.get('lower'),tradability='verified')
                    loop=asyncio.get_running_loop()
                    results=await loop.run_in_executor(self.executor,evaluate_one,p,selected,run['material']['cost'])
                    run['outcomes']+=results;run['checkpoint']=index+1;run['progress']=(index+1)/max(1,len(run['material']['plans']))
                    await asyncio.to_thread(self.store.save,run)
                if run['state']=='running':
                    run['result']=await asyncio.get_running_loop().run_in_executor(self.executor,summarize,run)
                    run['result_hash']=digest(run['result']);run['state']='completed'
            except asyncio.CancelledError:raise
            except Exception as exc:run.update(state='failed',error_code=str(exc) if isinstance(exc,ValueError) else type(exc).__name__)
            finally:
                run['elapsed_seconds']+=(datetime.now(TZ)-started).total_seconds()
                await asyncio.to_thread(self.store.save,run)

    async def execution_rows(self, plan, datasets):
        day, ticker = plan['target_session'], plan['ticker']
        dataset = execution_dataset(plan, datasets)
        if plan.get('execution_dataset_id', dataset['dataset_id']) != dataset['dataset_id']:
            raise ValueError('plan_execution_dataset_mismatch')
        expected = {r['bar_start']:r for r in dataset['selected']
                    if r['ticker'] == ticker and r['bar_start'][:10] == day}
        ids = {key for row in expected.values() for key in row['observation_ids']}
        raw = await self.db.read_minute_observations(ticker,day+'T09:00:00+08:00',day+'T13:25:00+08:00',limit=10000)
        if len(raw) >= 10000:
            raise ValueError('revision_limit')
        raw = [r for r in raw if r['observation_id'] in ids]
        if {r['observation_id'] for r in raw} != ids:
            raise ValueError('dataset_evidence_missing')
        # The trigger is validated from its own earlier durable event. The
        # outcomes use only the exact later evidence selected by the manifest.
        selected=select_observations(raw,cutoff=dataset['cutoff'],mode=dataset['mode'])
        actual={r['bar_start']:(r['revision_ids'],r['quality']) for r in selected}
        if actual != {stamp:(r['observation_ids'],r['quality']) for stamp,r in expected.items()}:
            raise ValueError('dataset_selection_changed')
        return selected


def public(run):
    if not run:return None
    return {k:run[k] for k in ('run_id','state','created_at','parameters','checkpoint','progress','result','result_hash','error_code','attempt_number','elapsed_seconds') if k in run}
