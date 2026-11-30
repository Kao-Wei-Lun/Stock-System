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
