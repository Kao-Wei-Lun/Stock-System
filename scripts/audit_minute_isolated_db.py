"""Run additive minute-storage acceptance in an exclusively created disposable DB.

Never calls production Database.connect or inserts fixtures in the configured DB.
Only the randomly named database created by this invocation can be dropped.
"""
import asyncio
from datetime import datetime,timedelta
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter
import uuid
import warnings

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
import aiomysql
from database import Database
from database import core
from database.minute_schema import TABLES
from database.minute_budget_schema import SQL
from models.schema import CREATE_TABLE_STATEMENTS
from minute_archive import MinuteArchive
from stock_minute_dataset import observations,digest
from stock_minute_ingestion import jobs_for
from stock_bar_time import TZ


async def run():
    warnings.filterwarnings('ignore',message=".*already exists",module='aiomysql.cursors')
    warnings.filterwarnings('ignore',message="Duplicate entry.*",module='aiomysql.cursors')
    name='qv_minute_test_'+uuid.uuid4().hex
    assert name!=core.MYSQL_DATABASE and name.startswith('qv_minute_test_') and len(name)==47
    config=dict(host=core.MYSQL_HOST,port=core.MYSQL_PORT,user=core.MYSQL_USER,password=core.MYSQL_PASSWORD,charset=core.MYSQL_CHARSET,autocommit=True)
    server=await aiomysql.connect(**config);created=False;instances=[];result={}
    try:
        async with server.cursor() as c:await c.execute(f'CREATE DATABASE `{name}`');created=True
        for _ in range(2):
            db=Database();db._pool=await aiomysql.create_pool(**config,db=name,minsize=1,maxsize=2);instances.append(db)
        db,other=instances
        for sql in [CREATE_TABLE_STATEMENTS['ohlcv'],*TABLES.values(),SQL]:await db._execute(sql)
        for sql in [*TABLES.values(),SQL]:await db._execute(sql)
        # A realistic large universe must read with the default small MySQL sort
        # buffer. Tiny mocked manifests cannot reproduce the production failure.
        large={'date':'2026-10-20','available_at':'2026-10-20T17:00:00+08:00',
               'members':[{'ticker':str(i)+'.TW','source_note':'x'*300} for i in range(3000)]}
        identity=await db.save_minute_manifest('minute_universe_manifests',large,day='2026-10-20')
        assert (await db.list_minute_manifests('minute_universe_manifests','2026-10-20',limit=1))[0]==large
        assert digest(large)==identity
        for count in (10,20):
            await db.save_minute_manifest('minute_quality_daily',{'ticker':'2330.TW','resolved_minutes':count,'minutes':[{'start':str(i),'status':'valid_bar'} for i in range(265)]},day='2026-10-20',ticker='2330.TW')
            await asyncio.sleep(.01)
        quality=await db.minute_quality_summary('2026-10-20')
        assert len(quality)==1 and quality[0]['resolved_minutes']==20 and 'minutes' not in quality[0]
        result['large_manifest_bytes']=len(json.dumps(large).encode())
        contract={'instrument_type':'stock','volume_unit':'lots','timestamp_label':'start','verified':True,'evidence_ref':'fixture:isolated-v1'}
        start=datetime(2026,10,20,9,tzinfo=TZ)
        payload={'symbol':'2330','market':'TSE','timeframe':'1','data':[{'date':(start+timedelta(minutes=i)).isoformat(),'open':100,'high':101,'low':99,'close':100,'volume':i+1} for i in range(265)]}
        rows=observations(payload,'2330.TW',received_at='2026-10-20T17:00:00+08:00',contract=contract)
        with tempfile.TemporaryDirectory(prefix='qv-minute-archive-') as folder:
            db.minute_archive=MinuteArchive(folder)
            await db.save_minute_observations(rows)
            args=('2330.TW','2026-10-20T09:00:00+08:00','2026-10-20T13:25:00+08:00')
            first=await db.read_minute_observations(*args)
            await db.save_minute_observations(rows)
            assert digest(first)==digest(await db.read_minute_observations(*args))
            assert len(first)==265 and all(r['available_at'] and r['persisted_at'] for r in first)
            old=await db._fetchall('SELECT * FROM ohlcv ORDER BY date')
            try:
                async with db.transaction():
                    await db._execute("UPDATE ohlcv SET close=999 WHERE ticker='2330.TW'")
                    raise ValueError('fixture rollback')
            except ValueError:pass
            assert old==await db._fetchall('SELECT * FROM ohlcv ORDER BY date')
            await db._execute('DELETE FROM minute_bar_observations') # Isolated DB only: simulate a hot-storage restore.
            restored=await db.read_minute_observations(*args)
            assert digest(restored)==digest(first)
            result['archive_restore_hash']=digest(first)
            result['compressed_bytes']=sum(p.stat().st_size for p in Path(folder).rglob('*.gz'))
            from stock_minute_dataset import encoded
            result['raw_payload_bytes']=len(encoded(first).encode('utf-8'))
            await db.save_minute_observations(rows)
            timings=[]
            for _ in range(25):
                t=perf_counter();await db.read_minute_observations(*args);timings.append(1000*(perf_counter()-t))
            result['bars_265_p95_ms']=sorted(timings)[23]
        now=datetime.now(TZ).isoformat()
        for ticker in ['2330.TW','2317.TW']:
            await db.enqueue_minute_job(jobs_for([ticker],'2026-10-20','2026-10-20')[0],now)
        await db._execute('INSERT INTO minute_dispatch_budget VALUES (%s,299,%s)',(now[:10],datetime.now(TZ).replace(tzinfo=None)))
        claimed=await asyncio.gather(db.claim_minute_job('fixture-a',now),other.claim_minute_job('fixture-b',now))
        assert sum(r is not None for r in claimed)==1
        assert (await db._fetchone('SELECT reserved_requests FROM minute_dispatch_budget'))['reserved_requests']==300
        job=next(r for r in claimed if r)
        owner='fixture-a' if claimed[0] else 'fixture-b'
        await db.finish_minute_job(job['job_key'],owner,{'state':'blocked','reason_code':'source_contract_unverified'},now)
        assert await db.resume_minute_job(job['job_key'],now)
        try:
            await db.resume_minute_job(job['job_key'],now)
            raise AssertionError('active job resumed')
        except ValueError:pass
        result.update(status='passed',fixture='isolated-minute-v2',rows=265,checks=['large_manifest_without_payload_sort','latest_quality_without_payload_sort','additive_schema_repeated','immutable_publication','transaction_rollback','cold_restore_hash','concurrent_budget_300','safe_resume'],production_writes=False)
    finally:
        for db in instances:await db.close()
        if created:
            async with server.cursor() as c:await c.execute(f'DROP DATABASE `{name}`')
        server.close()
    output=ROOT/'log'/'minute-data-acceptance-2026-10-27'/'isolated-mysql.json';output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(result,indent=2),encoding='utf-8');print(json.dumps(result))


if __name__=='__main__':asyncio.run(run())
