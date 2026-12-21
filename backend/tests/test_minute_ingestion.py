from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from stock_minute_ingestion import MinuteIngestion, dispatch_allowed, jobs_for
from stock_bar_time import TZ


def test_windows_and_stable_jobs(monkeypatch):
    import stock_minute_ingestion as m
    monkeypatch.setattr(m.calendar,'session',lambda d:{'status':'open'})
    assert not dispatch_allowed(datetime(2026,10,27,10,tzinfo=TZ),1)
    assert dispatch_allowed(datetime(2026,10,27,16,35,tzinfo=TZ),1)
    assert not dispatch_allowed(datetime(2026,10,27,16,35,tzinfo=TZ),3)
    assert dispatch_allowed(datetime(2026,10,28,8,29,tzinfo=TZ),3)
    a=jobs_for(['2330.TW','2330.TW'],'2026-10-20','2026-10-21')
    assert len(a)==2 and a==jobs_for(['2330.TW'],'2026-10-20','2026-10-21')


@pytest.mark.anyio
async def test_unavailable_history_sessions_do_not_consume_next_job(tmp_path):
    from stock_minute_history import minute_failure
    db=SimpleNamespace(minute_history_requests=AsyncMock(return_value=0),
                       claim_minute_job=AsyncMock(return_value=None))
    accounts=[]
    provider=SimpleNamespace(status=lambda: {'accounts':accounts})
    worker=MinuteIngestion(db,provider,tmp_path)
    worker.archive_today=AsyncMock()
    now=datetime(2026,12,21,16,54,tzinfo=TZ)
    await worker.tick(now)
    accounts.append({'cooldown_seconds':60.0})
    await worker.tick(now)
    assert worker.last_status['reason_code']=='history_pool_unavailable'
    db.claim_minute_job.assert_not_awaited()
    accounts.append({'cooldown_seconds':0})
    await worker.tick(now)
    db.claim_minute_job.assert_awaited_once()
    assert minute_failure(RuntimeError('Fubon history accounts unavailable or cooling down'))['reason_code']=='history_pool_unavailable'
    assert minute_failure(RuntimeError('unknown'))['reason_code']=='provider_error'


@pytest.mark.anyio
async def test_dry_run_and_market_hours_never_download(tmp_path):
    db=SimpleNamespace(enqueue_minute_job=AsyncMock())
    provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock())
    s=MinuteIngestion(db,provider,tmp_path)
    result=await s.enqueue(['2330.TW'],'2026-10-20','2026-10-21')
    assert result['dry_run'] and result['estimated_requests']==2
    db.enqueue_minute_job.assert_not_awaited()
    assert await s.tick(datetime(2026,10,27,12,tzinfo=TZ))==0
    assert s.last_status['reason_code']=='outside_dispatch_window'
    provider.fetch_stock_historical_candles.assert_not_awaited()


@pytest.mark.anyio
async def test_archive_roster_normalizes_real_mysql_dates_before_hashing(tmp_path):
    from datetime import date
    from stock_minute_dataset import digest,encoded
    stamp=datetime(2026,10,27,17,tzinfo=TZ)
    db=SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[]),
        list_tw_equity_universe=AsyncMock(return_value=[{'ticker':'2330.TW','market':'TSE','latest_snapshot_date':date(2026,10,27)}]),
        get_tw_day_exclusions=AsyncMock(return_value={'checked_at':stamp,'exclusions':[]}),
        save_minute_manifest=AsyncMock(),enqueue_minute_job=AsyncMock())
    service=MinuteIngestion(db,None,tmp_path)
    await service.archive_today(stamp)
    manifest=db.save_minute_manifest.call_args.args[1]
    assert manifest['members'][0]['universe_source_date']=='2026-10-27'
    assert manifest['dated_eligibility']['checked_at']==stamp.isoformat()
    assert db.enqueue_minute_job.call_args.args[0]['universe_id']==digest(manifest)
    encoded(manifest)
    await service.archive_today(stamp)
    db.enqueue_minute_job.assert_awaited_once()


@pytest.mark.anyio
async def test_watchlist_first_pass_preserves_roster_and_job_identity(tmp_path):
    import json
    import stock_minute_ingestion as module
    from stock_minute_dataset import digest

    day='2026-12-18'
    stamp=datetime(2026,12,18,16,35,tzinfo=TZ)
    roster={'date':day,'members':[{'ticker':t,'instrument_type':'stock'} for t in ('2330.TW','2317.TW','1402.TW')]}
    db=SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[roster]),enqueue_minute_job=AsyncMock())
    service=module.MinuteIngestion(db,None,tmp_path)
    folder=tmp_path/'market_discovery'
    folder.mkdir()
    path=folder/f'signals_{day}.json'
    discovery=dict(date=day,status='available',as_of=day+'T13:25:00+08:00',
                   items=[{'ticker':t} for t in ('2330.TW','2330.TW','0000.TW')])
    path.write_text(json.dumps(discovery))
    await service.archive_today(stamp)
    jobs=[call.args[0] for call in db.enqueue_minute_job.await_args_list]
    assert {j['ticker']:j['priority'] for j in jobs}=={'2330.TW':0,'2317.TW':1,'1402.TW':1}
    assert all(j['universe_id']==digest(roster) for j in jobs)
    db.enqueue_minute_job.reset_mock()
    path.write_text(json.dumps({**discovery,'as_of':day+'T18:00:00+08:00'}))
    await module.MinuteIngestion(db,None,tmp_path).archive_today(stamp)
    resumed=[call.args[0] for call in db.enqueue_minute_job.await_args_list]
    assert [j['job_key'] for j in jobs]==[j['job_key'] for j in resumed]
    assert all(j['priority']==1 for j in resumed)


@pytest.mark.anyio
async def test_unknown_contract_blocks_and_factor_two_does_not_dispatch(tmp_path):
    job=jobs_for(['2330.TW'],'2026-10-20','2026-10-20')[0]
    db=SimpleNamespace(minute_history_requests=AsyncMock(return_value=0),claim_minute_job=AsyncMock(return_value={**job,'attempts':1}),finish_minute_job=AsyncMock())
    provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock())
    s=MinuteIngestion(db,provider,tmp_path);s.archive_today=AsyncMock()
    await s.tick(datetime(2026,10,27,18,tzinfo=TZ))
    assert db.finish_minute_job.call_args.args[2]['reason_code']=='source_contract_unverified'
    provider.fetch_stock_historical_candles.assert_not_awaited()
    s.budget=SimpleNamespace(factor=2,cooldown_seconds=0);db.claim_minute_job.reset_mock()
    await s.tick(datetime(2026,10,27,18,tzinfo=TZ))
    db.claim_minute_job.assert_not_awaited()


@pytest.mark.anyio
async def test_sparse_success_is_retried_and_429_is_safe(tmp_path,monkeypatch):
    import json
    import stock_minute_ingestion as module
    from stock_minute_dataset import observations
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return datetime(2026,10,27,18,tzinfo=TZ)
    monkeypatch.setattr(module,'datetime',Clock)
    contract={'verified':True,'evidence_ref':'fixture','timestamp_label':'start','volume_unit':'lots','instrument_type':'stock'}
    path=tmp_path/'contracts.json';path.write_text(json.dumps({'contracts':{'TSE:stock':contract}}))
    p={'symbol':'2330','market':'TSE','timeframe':'1','data':[{'date':'2026-10-20T09:00:00+08:00','open':100,'high':101,'low':99,'close':100,'volume':2}]}
    r=observations(p,'2330.TW',received_at='2026-10-27T18:00:00+08:00',contract=contract)[0]
    r.update(available_at='2026-10-27T18:00:00+08:00',availability_status='known')
    job={**jobs_for(['2330.TW'],'2026-10-20','2026-10-20')[0],'attempts':1}
    db=SimpleNamespace(minute_history_requests=AsyncMock(return_value=0),claim_minute_job=AsyncMock(return_value=job),finish_minute_job=AsyncMock(),
                       minute_storage_bytes=AsyncMock(return_value=0),save_minute_observations=AsyncMock(),read_minute_observations=AsyncMock(return_value=[r]),save_minute_manifest=AsyncMock())
    provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock(return_value=p))
    s=MinuteIngestion(db,provider,tmp_path,contract_path=path);s.archive_today=AsyncMock()
    await s.tick(Clock.now())
    result=db.finish_minute_job.call_args.args[2]
    assert result['state']=='retry_wait' and result['quality']=='partial'
    assert (tmp_path/result['source_evidence_ref']).exists()
    job.update(attempts=2,last_result=result)
    await s.tick(Clock.now())
    repeated=db.finish_minute_job.call_args.args[2]
    assert repeated['state']=='partial' and repeated['reason_code']=='source_unchanged_unresolved'
    assert repeated['counts']['missing']==264 and 'next_retry_at' not in repeated
    # A stored provider response can be published on retry without spending
    # another request or changing when the source was observed.
    job.pop('last_result')
    db.save_minute_observations.side_effect=OSError('disk unavailable')
    await s.tick(Clock.now())
    interrupted=db.finish_minute_job.call_args.args[2]
    assert interrupted['state']=='retry_wait' and interrupted['reason_code']=='source_response_unpublished'
    job.update(attempts=3,last_result=interrupted)
    provider.fetch_stock_historical_candles.reset_mock()
    db.save_minute_observations.side_effect=None
    await s.tick(Clock.now())
    provider.fetch_stock_historical_candles.assert_not_awaited()
    assert db.finish_minute_job.call_args.args[2]['source_evidence_ref']==interrupted['source_evidence_ref']
    job.update(last_result=repeated)
    from datetime import timedelta
    start = datetime(2026, 10, 20, 9, tzinfo=TZ)
    db.read_minute_observations.return_value = [
        {**r, 'bar_start': (start + timedelta(minutes=i)).isoformat(),
         'bar_end': (start + timedelta(minutes=i + 1)).isoformat(), 'observation_id': str(i)}
        for i in range(265)
    ]
    provider.fetch_stock_historical_candles.reset_mock()
    await s.tick(Clock.now())
    local = db.finish_minute_job.call_args.args[2]
    assert local['state'] == 'succeeded' and local['reused_local_evidence']
    provider.fetch_stock_historical_candles.assert_not_awaited()
    db.read_minute_observations.return_value = [r]
    class Limited(Exception):status_code=429
    provider.fetch_stock_historical_candles.side_effect=Limited('secret credential')
    await s.tick(Clock.now())
    result=db.finish_minute_job.call_args.args[2]
    assert result['reason_code']=='rate_limited' and 'secret' not in str(result)
    # A manually authorized old source failure is a single extra request.
    job.update(attempts=2,source_retry={'queued_at':'2026-10-27T17:55:00+08:00'})
    await s.tick(Clock.now())
    manual=db.finish_minute_job.call_args.args[2]
    assert manual['state']=='blocked' and 'next_retry_at' not in manual
    provider.fetch_stock_historical_candles.side_effect=None
    await s.tick(Clock.now())
    manual=db.finish_minute_job.call_args.args[2]
    assert manual['state']=='partial' and manual['reason_code']=='source_retry_unresolved'
