import asyncio,json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from stock_minute_repair import repair
from stock_minute_source_cache import fetch
from stock_minute_dataset import observations,select_observations
from test_minute_evidence import CONTRACT
from pathlib import Path


def fixture(tmp_path):
    day='2026-10-29'
    def row(m,v=1):return {'date':f'{day}T09:{m:02}:00+08:00','open':100,'high':101,'low':99,'close':100,'volume':v}
    payload={'symbol':'2330','market':'TSE','timeframe':'1','data':[row(0),row(1)]}
    stored=observations({**payload,'data':[row(0)]},'2330.TW',received_at=day+'T17:00:00+08:00',contract=CONTRACT)
    for r in stored:r.update(availability_status='known',available_at=day+'T17:01:00+08:00')
    async def save(rows):
        for r in rows:
            if not any(s['observation_id']==r['observation_id'] for s in stored):
                stored.append({**r,'availability_status':'known','available_at':datetime.now().astimezone().isoformat()})
    db=SimpleNamespace(read_minute_observations=AsyncMock(side_effect=lambda *a,**k:list(stored)),
        list_minute_manifests=AsyncMock(return_value=[]),save_minute_observations=AsyncMock(side_effect=save),save_minute_manifest=AsyncMock())
    provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock(return_value=payload))
    s=SimpleNamespace(folder=tmp_path,db=db,provider=provider,lock=asyncio.Lock(),budget=None,
        contract_for=lambda _:CONTRACT,storage_status=AsyncMock(return_value={'allowed':True}))
    return s,stored,payload


@pytest.mark.anyio
async def test_preview_no_fetch_repair_real_rows_and_old_cutoff_unchanged(tmp_path):
    s,stored,p=fixture(tmp_path)
    before=await repair(s,'2330.TW','2026-10-29')
    assert before['dry_run'] and before['estimated_requests']==1
    s.provider.fetch_stock_historical_candles.assert_not_awaited()
    result=await repair(s,'2330.TW','2026-10-29',dry_run=False)
    assert result['counts']=={'repaired':1,'source_not_returned':263,'conflict':0,'unverified':0}
    assert result['after']['status']=='partial'
    assert len(select_observations(stored,cutoff='2026-10-29T18:00:00+08:00',mode='as_observed'))==1
    again=await repair(s,'2330.TW','2026-10-29',dry_run=False)
    assert again['counts']['repaired']==0
    s.provider.fetch_stock_historical_candles.assert_awaited_once()


@pytest.mark.anyio
async def test_conflicting_source_is_quarantined_not_overwritten(tmp_path):
    s,stored,p=fixture(tmp_path);p['data'][0]['volume']=99
    result=await repair(s,'2330.TW','2026-10-29',dry_run=False)
    assert result['counts']['conflict']==1 and stored[0]['volume']==1
    assert result['after']['counts']['conflict']==1


@pytest.mark.anyio
async def test_reconcile_sparse_archived_repair_does_not_refetch_or_mark_complete(tmp_path):
    from stock_minute_repair import reconcile_repair

    s,_,_=fixture(tmp_path)
    s.db.reconcile_repaired_minute_job=AsyncMock(return_value=1)
    repair_result=await repair(s,'2330.TW','2026-10-29',dry_run=False)
    receipt=Path(repair_result['evidence_ref'])
    status=await reconcile_repair(s,receipt.parent.name,receipt.stem)
    assert status['state']=='partial' and status['counts']=={'valid_bar':2,'missing':263}
    assert status['jobs_changed']==1 and status['requests']==0
    s.provider.fetch_stock_historical_candles.assert_awaited_once()


@pytest.mark.anyio
async def test_failed_request_not_repeated_or_leaking_secrets(tmp_path):
    s,_,_=fixture(tmp_path)
    class Limited(Exception):status_code=429
    s.provider.fetch_stock_historical_candles.side_effect=Limited('secret credential')
    with pytest.raises(Limited):await fetch(s,'2330.TW','2026-10-29','1')
    with pytest.raises(ValueError,match='already_attempted'):await fetch(s,'2330.TW','2026-10-29','1')
    assert 'secret' not in ''.join(p.read_text() for p in tmp_path.rglob('*.json'))
    s.provider.fetch_stock_historical_candles.assert_awaited_once()


@pytest.mark.anyio
async def test_storage_failure_can_reuse_received_payload_without_refetch(tmp_path):
    s,_,_=fixture(tmp_path);s.db.save_minute_observations.side_effect=OSError('full')
    with pytest.raises(OSError):await repair(s,'2330.TW','2026-10-29',dry_run=False)
    s.db.save_minute_observations.side_effect=None
    result=await repair(s,'2330.TW','2026-10-29',dry_run=False)
    assert result['state']=='completed' and result['source']['requests']==0
    s.provider.fetch_stock_historical_candles.assert_awaited_once()


@pytest.mark.anyio
async def test_unknown_contract_and_quota_guard_do_not_dispatch(tmp_path):
    s,_,_=fixture(tmp_path);s.contract_for=lambda _:{}
    assert not (await repair(s,'2330.TW','2026-10-29'))['contract_verified']
    with pytest.raises(ValueError,match='source_contract'):await repair(s,'2330.TW','2026-10-29',dry_run=False)
    s.contract_for=lambda _:CONTRACT;s.budget=SimpleNamespace(factor=2,cooldown_seconds=0)
    with pytest.raises(ValueError,match='quota_guard'):await repair(s,'2330.TW','2026-10-29',dry_run=False)
    s.provider.fetch_stock_historical_candles.assert_not_awaited()


@pytest.mark.anyio
async def test_resume_filters_failure_reason_and_preserves_ownership_guard(tmp_path):
    from stock_minute_repair import resume_verified
    s,_,_=fixture(tmp_path)
    jobs=[{'ticker':'2330.TW','job_key':str(i),'attempts':3,'last_result':{'reason_code':reason}} for i,reason in enumerate(['source_contract_unverified','request_lifecycle_unknown','source_contract_unverified'])]
    s.db.list_minute_jobs=AsyncMock(return_value=jobs)
    s.db.resume_minute_job=AsyncMock(side_effect=[True,ValueError('request_ownership_unresolved')])
    preview=await resume_verified(s,'2026-10-29')
    assert preview['eligible_count']==2 and all(j['attempts']==3 for j in preview['items'])
    s.db.resume_minute_job.assert_not_awaited()
    result=await resume_verified(s,'2026-10-29',dry_run=False)
    assert result['resumed']==1 and len(result['blocked'])==1
    assert [c.args[0] for c in s.db.resume_minute_job.call_args_list]==['0','2']
    s.provider.fetch_stock_historical_candles.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize('purpose,reason,error_type,status',[
    ('archive','provider_error','RuntimeError',None), ('history','not_found_unknown','FugleAPIError',404),
])
async def test_one_source_retry_requires_explicit_reason_and_matching_frozen_roster(tmp_path,purpose,reason,error_type,status):
    from stock_minute_dataset import digest
    from stock_minute_ingestion import jobs_for
    from stock_minute_repair import resume_verified

    service,_,_=fixture(tmp_path)
    now=datetime.fromisoformat('2026-12-21T12:00:00+08:00')
    day='2026-12-01'
    roster={'date':day,'members':[{'ticker':'2330.TW'}]}
    item=jobs_for(['2330.TW'],day,day,purpose=purpose,universe_id=digest(roster))[0]
    item.update(attempts=4,last_result=dict(state='blocked',reason_code=reason,error_type=error_type,http_status=status))
    service.db.list_minute_jobs=AsyncMock(return_value=[
        {**item,'source_retry':{'prior_result':item['last_result']}},
        {**item,'last_result':{**item['last_result'],'http_status':401}},
        {**item,'job_key':'damaged'},
        {**item,'request_days':{'2026-12-21':1}},
        item,
    ])
    service.db.get_minute_manifest=AsyncMock(return_value=roster)
    service.db.resume_minute_job=AsyncMock(return_value=True)
    assert (await resume_verified(service,day,now=now))['eligible_count']==0
    preview=await resume_verified(service,day,now=now,reason_code=reason)
    assert preview['eligible_count']==1 and preview['items'][0]['job_key']==item['job_key']
    service.db.resume_minute_job.assert_not_awaited()
    result=await resume_verified(service,day,now=now,reason_code=reason,dry_run=False)
    service.db.resume_minute_job.assert_awaited_once_with(item['job_key'],now.isoformat(),expected_reason=reason)
    assert result['resumed']==1
    service.provider.fetch_stock_historical_candles.assert_not_awaited()
    service.db.get_minute_manifest.return_value={**roster,'date':'2026-12-02'}
    assert (await resume_verified(service,day,now=now,reason_code=reason))['eligible_count']==0


@pytest.mark.anyio
@pytest.mark.parametrize('purpose,priority',[('archive',2),('history',3)])
async def test_resume_checks_reason_and_lease_under_database_lock(purpose,priority):
    from contextlib import asynccontextmanager
    from repositories.stock_minutes import StockMinutesMixin
    from stock_minute_ingestion import jobs_for
    now='2026-12-22T02:00:00+08:00'
    job=jobs_for(['2330.TW'],'2026-12-01','2026-12-01',purpose=purpose,universe_id='dated')[0]
    job['last_result']={'state':'blocked','reason_code':'provider_error','error_type':'RuntimeError'}
    row={'state':'blocked','lease_owner':'live','priority':job['priority'],'payload_json':json.dumps(job)}
    @asynccontextmanager
    async def transaction():
        yield
    db=StockMinutesMixin()
    db.transaction=transaction
    db._fetchone=AsyncMock(return_value=row)
    db._execute=AsyncMock()
    with pytest.raises(ValueError,match='ownership'):
        await db.resume_minute_job(job['job_key'],now,expected_reason='provider_error')
    row['lease_owner']=None
    with pytest.raises(ValueError,match='ownership'):
        await db.resume_minute_job(job['job_key'],now,expected_reason='not_found_unknown')
    db._execute.assert_not_awaited()
    assert await db.resume_minute_job(job['job_key'],now,expected_reason='provider_error')
    assert 'FOR UPDATE' in db._fetchone.await_args.args[0]
    assigned,_,payload,key=db._execute.await_args.args[1]
    assert assigned==priority and key==job['job_key']
    assert json.loads(payload)['source_retry']['prior_result']==job['last_result']
    row['payload_json']=payload
    with pytest.raises(ValueError,match='retry_unavailable'):
        await db.resume_minute_job(key,now,expected_reason='provider_error')
    db._execute.assert_awaited_once()
