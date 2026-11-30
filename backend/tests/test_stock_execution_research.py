from datetime import datetime,timedelta
from copy import deepcopy
import pytest
from stock_execution_research import execute,metrics,portfolio,chronological_splits,compare,wilson
from stock_research_runs import RunStore,summarize


def cost():
    return {'version':'fixture-v1','verified':True,'instrument_type':'stock','evidence_refs':['isolated_fixture_not_production_rate'],
            'effective_from':'2026-01-01','effective_through':'2026-12-31','commission_rate':.001,'minimum_commission':20,
            'buy_tax_rate':0,'sell_tax_rate':.003,'slippage_bps':0,'spread_bps':0,'lot_shares':1000,'tick_bands':[{'below':1000000,'tick':.01}]}


def signal():
    return dict(ticker='2330.TW',strategy_id='trend_pullback_recovery',event_id='e',available_at='2026-10-27T09:16:00+08:00',stop_price=98,max_entry_price=103,atr14=2)


def bars():
    start=datetime.fromisoformat('2026-10-27T09:16:00+08:00')
    return [{'bar_start':(start+timedelta(minutes=i)).isoformat(),'quality':'valid_bar','volume_shares':200000,
             'open':100,'high':105 if i==1 else 101,'low':99,'close':100,'tradability':'verified','limit_up':110,'limit_down':90} for i in range(2)]


def test_manual_cost_math_and_no_double_subtraction():
    r=execute(signal(),bars(),cost())
    assert r['status']=='closed' and r['entry_price']==100 and r['exit_price']==104 and r['qty']==1000
    assert r['gross_pnl']==4000 and r['commission']==204 and r['taxes']==312
    assert r['net_pnl']==3484 and metrics([r])['mean_net_pnl']==3484
    stress=execute(signal(),bars(),cost(),friction=2)
    assert stress['taxes']==312 and stress['commission']==408


def test_same_bar_dual_touch_uses_stop_first_and_gap_is_worse():
    rows=bars();rows[1]['low']=97
    r=execute(signal(),rows,cost());assert r['exit_price']==98 and r['ambiguous_bar_count']==1 and r['reason']=='stop_first'
    rows[1]['open']=95;r=execute(signal(),rows,cost());assert r['exit_price']==95


@pytest.mark.parametrize('change,reason',[
    ({'tradability':'unknown'},'tradability_unknown'),({'volume_shares':1000},'lot_or_participation_limit'),
    ({'open':104},'gap_or_risk_limit'),({'high':110,'low':110,'close':110},'locked_limit')])
def test_entry_constraints(change,reason):
    rows=bars();rows[0].update(change);assert execute(signal(),rows,cost())['reason']==reason


def test_gaps_and_unknown_costs_are_not_losses_or_zero_returns():
    assert execute(signal(),bars()[1:],cost())['status']=='inconclusive'
    r=execute(signal(),bars()[:1],cost());assert r['status']=='unresolved'
    assert execute(signal(),bars(),{**cost(),'verified':False})['reason']=='cost_unverified'
    result=metrics([r]);assert result['closed_trades']==0 and result['net_win_rate'] is None


def test_date_splits_and_purge_never_mix_boundaries():
    dates=[str((datetime(2025,1,1)+timedelta(days=i)).date()) for i in range(180)]
    assert chronological_splits(dates[:159])['status']=='insufficient_history'
    splits=chronological_splits(dates)['folds'];assert len(splits)==2
    a=splits[0];assert len(a['train'])==110 and len(a['purged_train'])==10 and len(a['validation'])==10 and len(a['test'])==20
    assert set(a['train']).isdisjoint(a['test']) and a['train'][-1]<a['validation'][0]<a['test'][0]


def test_zero_is_not_win_pf_no_losses_undefined_and_wilson():
    r=execute(signal(),bars(),cost());zero={**r,'net_pnl':0,'signal_id':'z'}
    m=metrics([r,zero]);assert m['net_win_rate']==.5 and m['breakeven_count']==1 and m['profit_factor'] is None
    assert m['status']=='insufficient_evidence' and wilson(0,0) is None
    assert .09<wilson(1,2)[0]<.1 and .9<wilson(1,2)[1]<.91


def test_portfolio_overlap_and_frozen_score_order():
    r=execute(signal(),bars(),cost());out=[{**r,'ticker':str(i),'signal_id':str(i),'frozen_score':i} for i in range(7)]
    p=portfolio(out);assert p['accepted']==5 and len(p['skipped'])==2
    assert p['skipped'][0]['signal_id']=='1' and p['max_drawdown']>0
    dup=portfolio([r,{**r,'signal_id':'second'}]);assert dup['skipped'][0]['reason']=='same_stock_overlap'


def test_store_idempotency_immutability_and_cancel_checkpoint(tmp_path):
    s=RunStore(tmp_path/'r.db');assert s.list()==[] and not s.path.exists()
    r=s.submit({'version':1},{},'key');assert s.submit({'version':1},{'changed':True},'key')['run_id']==r['run_id']
    with pytest.raises(ValueError,match='idempotency_conflict'):s.submit({'version':2},{},'key')
    s.cancel(r['run_id']);r['checkpoint']=1;s.save(r);assert s.get(r['run_id'])['state']=='cancelled' and not s.pending()


def test_no_data_cannot_claim_a_winning_strategy():
    r=execute(signal(),bars(),cost());assert compare([r],[r],same_cohort=True)['status']=='not_comparable'
    result=summarize({'outcomes':[],'parameters':{'strategy_ids':['trend_pullback_recovery']},'material':{'session_dates':[],'plans':[]},'attempt_number':1})
    assert result['status']=='insufficient_history' and result['strategies']['trend_pullback_recovery']['1']['net_win_rate'] is None


@pytest.mark.anyio
async def test_worker_checkpoint_resumes_without_redoing_completed_plan(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from stock_research_runs import StockResearchService
    service=StockResearchService(SimpleNamespace(read_minute_observations=AsyncMock(return_value=[])),None,tmp_path)
    p={'ticker':'2330.TW','target_session':'2026-10-27','strategy_id':'trend_pullback_recovery'}
    r=service.store.submit({'strategy_ids':['trend_pullback_recovery']},{'plans':[p,p],'datasets':[{'selected':[],'mode':'as_observed'}],'cost':cost(),'session_dates':[]},'key')
    r.update(checkpoint=1,outcomes=[{'ticker':p['ticker'],'strategy_id':p['strategy_id'],'status':'unavailable','reason':'prior_checkpoint'}]);service.store.save(r)
    service.start()
    try:
        for _ in range(100):
            if service.store.get(r['run_id'])['state']=='completed':break
            await asyncio.sleep(.01)
        result=service.store.get(r['run_id']);assert result['state']=='completed' and result['checkpoint']==2
        assert len(result['outcomes'])==2 and result['outcomes'][0]['reason']=='prior_checkpoint'
        service.db.read_minute_observations.assert_not_awaited()  # No durable trigger needs no fills.
    finally:await service.stop()


@pytest.mark.anyio
async def test_replay_uses_exact_manifest_and_its_later_cutoff(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from stock_minute_dataset import dataset_manifest
    from stock_research_runs import StockResearchService
    from test_minute_evidence import evidence,published

    original=published(evidence(),at='2026-10-28T08:00:00+08:00')
    cutoff='2026-10-28T08:01:00+08:00'
    manifest=dataset_manifest([original],cutoff=cutoff,mode='as_observed',universe_id='fixture',quality_version='fixture')
    revision={**original,'close':900,'observation_id':'another-revision'}
    db=SimpleNamespace(read_minute_observations=AsyncMock(return_value=[original,revision]))
    service=StockResearchService(db,None,tmp_path)
    plan={'ticker':original['ticker'],'target_session':'2026-10-27','execution_dataset_id':manifest['dataset_id']}
    rows=await service.execution_rows(plan,[manifest])
    assert len(rows)==1 and rows[0]['close']==original['close'] and rows[0]['quality']=='valid_bar'
    with pytest.raises(ValueError,match='plan_execution_dataset_missing'):
        await service.execution_rows({**plan,'target_session':'2026-10-29'},[manifest])
    with pytest.raises(ValueError,match='ambiguous_plan_execution_dataset'):
        await service.execution_rows(plan,[manifest,{**manifest,'dataset_id':'other'}])
    db.read_minute_observations.return_value=[revision]
    with pytest.raises(ValueError,match='dataset_evidence_missing'):
        await service.execution_rows(plan,[manifest])


def test_research_api_get_never_runs_work(client,monkeypatch,tmp_path):
    from routers import stock_research as api
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    store=RunStore(tmp_path/'runs.db');submit=AsyncMock(side_effect=ValueError('cost_version_unavailable'))
    monkeypatch.setattr(api,'service',SimpleNamespace(store=store,costs=lambda:{},submit=submit))
    assert client.get('/api/research/runs').json()['items']==[]
    assert client.get('/api/research/strategies').json()['cost_versions']==[]
    submit.assert_not_awaited();assert not store.path.exists()
    body={'strategy_ids':['trend_pullback_recovery'],'dataset_ids':['d'],'plan_refs':[{'plan_id':'a'*32,'revision':1}],'cost_version':'missing','idempotency_key':'fixture-key'}
    assert client.post('/api/research/runs',json=body).status_code==422
