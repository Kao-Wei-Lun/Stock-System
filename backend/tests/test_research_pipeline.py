import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json
from stock_research_pipeline import ResearchPipeline
from stock_observation_plans import PlanStore
from test_stock_observation_plans import features


def fixture(tmp_path, monkeypatch, *, verified=True):
    import stock_research_pipeline as module
    monkeypatch.setattr('stock_research_settings.enabled',lambda _:True)
    monkeypatch.setattr(module,'freeze_day',AsyncMock(return_value={'dataset_id':'dataset'}))
    store=PlanStore(tmp_path/'plans.sqlite3')
    async def draft(ticker,identity,source,target,datasets,*,now,origin='manual',**kwargs):
        return store.write_plan(dict(ticker=ticker,strategy_id=identity,report_date=source,target_session=target,
            dataset_ids=datasets,origin=origin,features=features(),evidence_status='verified' if verified else 'unavailable',
            evidence_reasons=[] if verified else ['minute_dataset_incomplete']),now=now,**kwargs)
    plans=SimpleNamespace(store=store,draft=AsyncMock(side_effect=draft))
    research=SimpleNamespace(store=SimpleNamespace(pending=lambda:[],by_key=lambda _:None),submit=AsyncMock(),costs=lambda:{})
    pipeline=ResearchPipeline(None,plans,research,tmp_path)
    folder=tmp_path/'market_discovery';folder.mkdir()
    (folder/'signals_2026-10-29.json').write_text(json.dumps(dict(date='2026-10-29',as_of='2026-10-29T13:25:00+08:00',
        status='available',items=[{'ticker':t} for t in ('2330.TW','2317.TW','5483.TWO') ])))
    return pipeline


def test_bounded_admission_restart_idempotence_and_next_batch(tmp_path,monkeypatch):
    async def scenario():
        p=fixture(tmp_path,monkeypatch);now=datetime.fromisoformat('2026-10-29T17:00:00+08:00')
        state=await p.tick(now)
        assert state['counts']=={'frozen':8} and len(p.plans.store.list())==8
        # New service object uses persisted state and frozen plans, never duplicates.
        restarted=ResearchPipeline(None,p.plans,p.research,tmp_path)
        await restarted.tick(now+timedelta(minutes=15))
        assert len(p.plans.store.list())==12
        await restarted.tick(now+timedelta(minutes=30))
        assert p.plans.draft.await_count==12
        assert all(v['freeze_event']['late_plan'] is False for v in p.plans.store.list())
        assert (tmp_path/'stock_observation_plans'/'signals_2026-10-29.json').exists()
    asyncio.run(scenario())


def test_incomplete_evidence_stays_draft_and_intraday_never_freezes(tmp_path,monkeypatch):
    async def scenario():
        p=fixture(tmp_path,monkeypatch,verified=False)
        result=await p.tick(datetime.fromisoformat('2026-10-29T17:00:00+08:00'))
        assert result['counts']=={'blocked':8} and not p.plans.store.list(active=True)
        assert all('minute_dataset_incomplete' in r['reasons'] for r in result['items'])
        await p.tick(datetime.fromisoformat('2026-10-30T09:01:00+08:00'))
        assert p.plans.draft.await_count==8
    asyncio.run(scenario())


def test_cancel_is_not_undone_and_submission_recovers_after_crash(tmp_path,monkeypatch):
    async def scenario():
        p=fixture(tmp_path,monkeypatch);now=datetime.fromisoformat('2026-10-29T17:00:00+08:00')
        await p.tick(now);plan=p.plans.store.list()[0];p.plans.store.cancel(plan['plan_id'],now=now)
        # Simulate a lost pipeline checkpoint; durable plan events remain authoritative.
        p.path.unlink()
        result=await p.tick(now+timedelta(hours=1))
        assert any(r['status']=='cancelled' for r in result['items'])
        p.research.store.by_key=lambda _: {'run_id':'existing'}
        state={};await p.research_completed(state,'2026-10-29',now)
        assert state['research_run_id']=='existing'
        p.research.submit.assert_not_awaited()
    asyncio.run(scenario())


def test_completed_cohort_is_fixed_before_outcomes_and_submitted_once(tmp_path,monkeypatch):
    async def scenario():
        p=fixture(tmp_path,monkeypatch)
        await p.tick(datetime.fromisoformat('2026-10-29T17:00:00+08:00'))
        p.research.costs=lambda:{'fixed':{'verified':True,'effective_from':'2026-10-27','effective_through':'2026-12-31'}}
        p.research.submit.return_value={'run_id':'run'}
        state={};now=datetime.fromisoformat('2026-10-30T20:00:00+08:00')
        await p.research_completed(state,'2026-10-30',now)
        await p.research_completed(state,'2026-10-30',now)
        assert p.research.submit.await_count==1
        args=p.research.submit.call_args.args[0]
        assert len(args['plan_refs'])==4 and len(args['strategy_ids'])==4
        for ref in args['plan_refs']:
            assert p.plans.store.history(ref['plan_id'])['revisions'][0]['ticker']=='2317.TW'
    asyncio.run(scenario())


def test_dataset_preserves_missing_and_rejects_future_roster():
    from stock_dataset_service import freeze_day
    from test_minute_evidence import evidence,published
    import pytest
    async def scenario():
        roster={'available_at':'2026-10-27T16:00:00+08:00','members':[{'ticker':'2330.TW','instrument_type':'stock'}]}
        db=SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[roster]),
            read_minute_observations=AsyncMock(return_value=[published(evidence())]),save_minute_manifest=AsyncMock())
        with pytest.raises(ValueError,match='universe_not_available'):
            await freeze_day(db,'2330.TW','2026-10-27','2026-10-27T15:00:00+08:00')
        value=await freeze_day(db,'2330.TW','2026-10-27','2026-10-27T17:00:00+08:00')
        assert value['quality'][0]['counts']=={'valid_bar':1,'missing':264}
        assert value['mode']=='as_observed' and len(value['selected'])==1
    asyncio.run(scenario())


def test_repeated_failures_do_not_starve_last_candidates(tmp_path,monkeypatch):
    async def scenario():
        p=fixture(tmp_path,monkeypatch,verified=False)
        path=tmp_path/'market_discovery'/'signals_2026-10-29.json'
        signals=json.loads(path.read_text());signals['items']=[{'ticker':f'{2000+i}.TW'} for i in range(20)]
        path.write_text(json.dumps(signals));now=datetime.fromisoformat('2026-10-29T16:35:00+08:00')
        for i in range(10):state=await p.tick(now+timedelta(minutes=15*i))
        assert len({r['ticker'] for r in state['items']})==20
        assert p.plans.draft.await_count==80
    asyncio.run(scenario())


def test_next_morning_plan_uses_finished_source_day_and_reuses_review(tmp_path,monkeypatch):
    from stock_plan_service import StockPlanService
    from unittest.mock import Mock
    async def scenario():
        monkeypatch.setattr('stock_research_settings.enabled',lambda _:True)
        dataset={'selected':[{'ticker':'2330.TW','bar_start':'2026-10-28T09:00:00+08:00'}],
            'cutoff':'2026-10-28T17:00:00+08:00','quality':[{'status':'complete'}],'mode':'as_observed','universe_id':'u'}
        universe={'members':[{'ticker':'2330.TW','instrument_type':'stock'}]}
        db=SimpleNamespace(get_minute_manifest=AsyncMock(side_effect=lambda table,key:dataset if key=='d' else universe),get_recent_ohlcv_rows=AsyncMock(return_value=[]))
        review=Mock(return_value={'comparison':[],'data_revision':'fixture'})
        monkeypatch.setattr('afterhours_review.daily_review',review)
        service=StockPlanService(db,tmp_path,SimpleNamespace(contract_for=lambda _:{}))
        now=datetime.fromisoformat('2026-10-29T08:00:00+08:00')
        for _ in range(2):await service.draft('2330.TW','trend_pullback_recovery','2026-10-28','2026-10-29',['d'],now=now)
        assert review.call_count==1
        assert review.call_args.args[2].isoformat()=='2026-10-28T23:59:59.999999+08:00'
    asyncio.run(scenario())
