"""MySQL-backed minute evidence. Reads do not mutate or contact providers."""
from datetime import datetime, timedelta
import json
from stock_bar_time import TZ, canonical
from stock_minute_dataset import encoded, digest, aware

MANIFEST_TABLES = frozenset({'minute_universe_manifests','minute_quality_daily','minute_dataset_manifests'})


def sqltime(value):
    return aware(value).replace(tzinfo=None)


def unpack(row):
    value = row['payload_json']
    return json.loads(value) if isinstance(value, str) else dict(value)


class StockMinutesMixin:
    async def minute_storage_bytes(self):
        row=await self._fetchone('''SELECT COALESCE(SUM(DATA_LENGTH+INDEX_LENGTH),0) AS size
            FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()
            AND TABLE_NAME IN ('minute_bar_observations','minute_ingestion_jobs','minute_universe_manifests','minute_quality_daily','minute_dataset_manifests')''')
        return int(row['size'])

    async def enqueue_minute_job(self, value, now):
        return await self._execute('''INSERT IGNORE INTO minute_ingestion_jobs
            (job_key,ticker,state,priority,payload_json,created_at,updated_at)
            VALUES (%s,%s,'queued',%s,%s,%s,%s)''',
            (value['job_key'],value['ticker'],value['priority'],encoded(value),sqltime(now),sqltime(now)))

    async def claim_minute_job(self, owner, now, *, allow_history=True):
        async with self.transaction():
            if allow_history:
                # Reserve under a shared row lock, not an unlocked SUM. Two
                # workers cannot both consume the final request of the day.
                day=str(aware(now).date())
                # ON DUPLICATE KEY takes an exclusive lock directly; INSERT
                # IGNORE would take shared locks and deadlock on both upgrades.
                await self._execute('INSERT INTO minute_dispatch_budget VALUES (%s,0,%s) ON DUPLICATE KEY UPDATE reserved_requests=reserved_requests',(day,sqltime(now)))
                budget=await self._fetchone('SELECT reserved_requests FROM minute_dispatch_budget WHERE trade_date=%s FOR UPDATE',(day,))
                allow_history=budget['reserved_requests']<300
            # A lease expiring does not prove the historical request stopped.
            # Preserve ownership so a late completion can still publish its result.
            await self._execute("""UPDATE minute_ingestion_jobs
                SET payload_json=JSON_SET(payload_json,'$.last_result',
                        JSON_OBJECT('state','blocked','reason_code','request_lifecycle_unknown','detail','lease_expired')),
                    state=CASE WHEN state='cancel_requested' THEN 'cancelled' ELSE 'blocked' END,
                    updated_at=%s
                WHERE lease_expires_at<%s
                  AND (state IN ('running','cancel_requested')
                       OR (state='blocked' AND lease_owner IS NOT NULL
                           AND JSON_EXTRACT(payload_json,'$.last_result') IS NULL))""",(sqltime(now),sqltime(now)))
            # Give every member a first pass before repeating sparse responses
            # from the same priority. Preserve retry times and per-day budgets.
            job=await self._fetchone('''SELECT * FROM minute_ingestion_jobs
                WHERE state IN ('queued','retry_wait') AND (next_retry_at IS NULL OR next_retry_at<=%s)
                AND priority<=%s ORDER BY priority,attempts,created_at,job_key LIMIT 1 FOR UPDATE SKIP LOCKED''',
                (sqltime(now),3 if allow_history else 2))
            if not job:return None
            if job['priority']==3:
                await self._execute('UPDATE minute_dispatch_budget SET reserved_requests=reserved_requests+1,updated_at=%s WHERE trade_date=%s',(sqltime(now),str(aware(now).date())))
            payload=unpack(job);days=payload.setdefault('request_days',{})
            days[str(aware(now).date())]=days.get(str(aware(now).date()),0)+1
            await self._execute('''UPDATE minute_ingestion_jobs SET state='running',attempts=attempts+1,
                lease_owner=%s,lease_expires_at=%s,updated_at=%s,payload_json=%s WHERE job_key=%s''',
                (owner,sqltime(aware(now)+timedelta(seconds=120)),sqltime(now),encoded(payload),job['job_key']))
            return {**payload,'attempts':job['attempts']+1,'state':'running'}

    async def heartbeat_minute_job(self, key, owner, now):
        return await self._execute('''UPDATE minute_ingestion_jobs SET lease_expires_at=%s
            WHERE job_key=%s AND lease_owner=%s AND state IN ('running','cancel_requested')''',
            (sqltime(aware(now)+timedelta(seconds=120)),key,owner))

    async def finish_minute_job(self, key, owner, result, now):
        async with self.transaction():
            row=await self._fetchone('SELECT * FROM minute_ingestion_jobs WHERE job_key=%s FOR UPDATE',(key,))
            if not row or row['lease_owner']!=owner:return False
            value=unpack(row);value['last_result']=result
            log=value.setdefault('attempt_log',[]);log.append({'at':now,'state':result['state'],'reason_code':result.get('reason_code')})
            state='cancelled' if row['state'] in ('cancel_requested','cancelled') else result['state']
            await self._execute('''UPDATE minute_ingestion_jobs SET state=%s,payload_json=%s,next_retry_at=%s,
                updated_at=%s,lease_owner=NULL,lease_expires_at=NULL WHERE job_key=%s''',
                (state,encoded(value),sqltime(result['next_retry_at']) if result.get('next_retry_at') else None,sqltime(now),key))
            return True

    async def minute_history_requests(self, day):
        row=await self._fetchone('''SELECT COALESCE(SUM(CAST(JSON_UNQUOTE(JSON_EXTRACT(payload_json,%s)) AS UNSIGNED)),0) AS count
            FROM minute_ingestion_jobs WHERE priority=3''',(f'$.request_days."{day}"',))
        return int(row['count'])

    async def list_minute_jobs(self, *, state=None, limit=100, offset=0, key=None,day=None):
        terms=[];args=[]
        for column,value in (('state',state),('job_key',key)):
            if value is not None:terms.append(column+'=%s');args.append(value)
        if day:terms.append("JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.date'))=%s");args.append(day)
        args.extend([min(max(int(limit),1),100),max(0,int(offset))])
        rows=await self._fetchall('SELECT * FROM minute_ingestion_jobs'+(' WHERE '+' AND '.join(terms) if terms else '')+' ORDER BY created_at DESC,job_key LIMIT %s OFFSET %s',tuple(args))
        return [{**unpack(r),'state':r['state'],'attempts':r['attempts'],'next_retry_at':str(r['next_retry_at']) if r['next_retry_at'] else None} for r in rows]

    async def cancel_minute_job(self, key):
        return await self._execute('''UPDATE minute_ingestion_jobs
            SET state=CASE WHEN lease_owner IS NOT NULL THEN 'cancel_requested' ELSE 'cancelled' END
            WHERE job_key=%s AND state IN ('queued','retry_wait','partial','running','blocked')''',(key,))

    async def save_minute_observations(self, rows):
        """Evidence and missing-only legacy projection commit together.

        Publication happens only AFTER this durable commit. Pending evidence is
        invisible to as-observed readers; a crash cannot backdate availability.
        """
        if not rows: return 0
        async with self.transaction():
            for r in rows:
                await self._execute('''INSERT IGNORE INTO minute_bar_observations
                    (observation_id,ticker,bar_start,received_at,revision_hash,source,payload_json)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                    (r['observation_id'],r['ticker'],sqltime(r['bar_start']),sqltime(r['received_at']),r['revision_hash'],r['source'],encoded(r)))
                # A newer or conflicting source never silently replaces an old bar.
                if r['finality']=='closed' and r['timestamp_verified']:
                    await self._execute('''INSERT IGNORE INTO ohlcv
                        (ticker,date,`interval`,open,high,low,close,volume,source)
                        VALUES (%s,%s,'1m',%s,%s,%s,%s,%s,%s)''',
                        (r['ticker'],canonical(r['bar_start']),r['open'],r['high'],r['low'],r['close'],r['raw_volume'],r['source']))
        persisted = datetime.now(TZ)
        async with self.transaction():
            for r in rows:
                published = {**r, 'persisted_at': persisted.isoformat(),
                             'available_at': max(persisted,aware(r['received_at']),aware(r['bar_end'])).isoformat(),
                             'availability_status': 'known'}
                await self._execute('''UPDATE minute_bar_observations SET available_at=%s,payload_json=%s
                    WHERE observation_id=%s AND available_at IS NULL''',
                    (sqltime(published['available_at']),encoded(published),r['observation_id']))
        archive=getattr(self,'minute_archive',None)
        if archive and rows:
            import asyncio
            for offset in range(0,len(rows),200):
                ids=[r['observation_id'] for r in rows[offset:offset+200]]
                durable=await self._fetchall('SELECT payload_json FROM minute_bar_observations WHERE observation_id IN ('+','.join(['%s']*len(ids))+')',tuple(ids))
                await asyncio.to_thread(archive.save,[unpack(r) for r in durable])
        return len(rows)

    async def read_minute_observations(self, ticker, start, end, *, limit=10000, after=None):
        # Bound physical reads, including unpublished revisions, and paginate by
        # (bar_start,id); one hot stock cannot exhaust memory in a GET.
        params = [ticker,sqltime(start),sqltime(end)]
        clause = ''
        if after:
            clause = ' AND (bar_start>%s OR (bar_start=%s AND observation_id>%s))'
            params.extend([sqltime(after[0]),sqltime(after[0]),after[1]])
        params.append(min(max(int(limit),1),10000))
        rows = await self._fetchall('''SELECT payload_json FROM minute_bar_observations
            WHERE ticker=%s AND bar_start>=%s AND bar_start<%s'''+clause+
            ' ORDER BY bar_start,observation_id LIMIT %s',tuple(params))
        values=[unpack(r) for r in rows]
        archive=getattr(self,'minute_archive',None)
        if archive:
            import asyncio
            cursor=(aware(after[0]).isoformat(),after[1]) if after else None
            cold=await asyncio.to_thread(archive.read,ticker,aware(start).isoformat(),aware(end).isoformat(),min(max(int(limit),1),10000),cursor)
            by_id={r['observation_id']:r for r in cold}
            by_id.update({r['observation_id']:r for r in values})
            values=sorted(by_id.values(),key=lambda r:(r['bar_start'],r['observation_id']))
            if after:values=[r for r in values if (aware(r['bar_start']),r['observation_id'])>(aware(after[0]),after[1])]
        return values[:min(max(int(limit),1),10000)]

    async def save_minute_manifest(self, table, value, *, day, ticker='', version='v1'):
        if table not in MANIFEST_TABLES: raise ValueError('invalid_manifest_table')
        identity = value.get('dataset_id') or digest(value)
        await self._execute(f'''INSERT IGNORE INTO {table}
            (record_id,trade_date,ticker,version,available_at,payload_json) VALUES (%s,%s,%s,%s,%s,%s)''',
            (identity,day,ticker,version,datetime.now(TZ).replace(tzinfo=None),encoded(value)))
        return identity

    async def list_minute_manifests(self, table, day, *, ticker=None, limit=200, offset=0, cutoff=None):
        if table not in MANIFEST_TABLES: raise ValueError('invalid_manifest_table')
        params = [day];clause = ''
        if ticker is not None: clause=' AND ticker=%s';params.append(ticker)
        if cutoff is not None: clause+=' AND available_at<=%s';params.append(aware(cutoff).replace(tzinfo=None))
        params.extend([min(max(int(limit),1),200),max(0,int(offset))])
        # Sorting a full-market JSON roster can exceed MySQL's per-row sort
        # buffer even with LIMIT 1. Sort small immutable keys, then load payloads
        # without a filesort; do not enlarge the production server's buffers.
        keys=await self._fetchall(f'''SELECT record_id FROM {table}
            WHERE trade_date=%s{clause} ORDER BY available_at DESC,record_id LIMIT %s OFFSET %s''',tuple(params))
        if not keys:return []
        ids=[r['record_id'] for r in keys]
        rows=await self._fetchall(f'SELECT record_id,payload_json FROM {table} WHERE record_id IN ('+','.join(['%s']*len(ids))+')',tuple(ids))
        values={r['record_id']:unpack(r) for r in rows}
        return [values[key] for key in ids if key in values]

    async def minute_quality_summary(self, day, *, cutoff=None):
        availability = ' AND available_at<=%s' if cutoff is not None else ''
        params = (day, aware(cutoff).replace(tzinfo=None)) if cutoff is not None else (day,)
        rows=await self._fetchall(f'''SELECT JSON_REMOVE(q.payload_json,'$.minutes') AS payload_json FROM minute_quality_daily q JOIN (
            SELECT record_id,ROW_NUMBER() OVER(PARTITION BY ticker ORDER BY available_at DESC,record_id DESC) AS rn
            FROM minute_quality_daily WHERE trade_date=%s{availability}) AS ranked ON q.record_id=ranked.record_id WHERE ranked.rn=1''',params)
        return [unpack(r) for r in rows]

    async def get_minute_manifest(self, table, identity):
        if table not in MANIFEST_TABLES:raise ValueError('invalid_manifest_table')
        row=await self._fetchone(f'SELECT payload_json FROM {table} WHERE record_id=%s',(identity,))
        return unpack(row) if row else None

    async def minute_job_summary(self):
        rows=await self._fetchall('SELECT state,COUNT(*) AS count,MIN(created_at) AS oldest FROM minute_ingestion_jobs GROUP BY state')
        last=await self._fetchone("SELECT MAX(JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.date'))) AS day FROM minute_ingestion_jobs WHERE state='succeeded'")
        return {'counts':{r['state']:int(r['count']) for r in rows},'oldest_pending':min((str(r['oldest']) for r in rows if r['state'] in ('queued','retry_wait','blocked')),default=None),'last_succeeded_date':last['day'] if last else None}

    async def resume_minute_job(self,key,now,*,expected_reason=None):
        async with self.transaction():
            row=await self._fetchone('SELECT * FROM minute_ingestion_jobs WHERE job_key=%s FOR UPDATE',(key,))
            if not row:raise ValueError('job_not_found')
            value=unpack(row);reason=(value.get('last_result') or {}).get('reason_code')
            if (row['lease_owner'] or row['state'] not in ('blocked','partial','cancelled')
                    or reason=='request_lifecycle_unknown'
                    or (expected_reason and (row['state']!='blocked' or reason!=expected_reason))):
                raise ValueError('request_ownership_unresolved')
            priority=row['priority']
            if expected_reason in ('provider_error','not_found_unknown'):
                from stock_minute_repair import eligible_source_retry
                if not eligible_source_retry(value,expected_reason,aware(now)):
                    raise ValueError('source_retry_unavailable')
                # Retain the original failure, keep history within its own
                # quota, and route old archives behind today's coverage.
                value['source_retry']={'queued_at':now,'prior_result':value['last_result'],'priority':priority}
                priority=max(priority,2)
                value['priority']=priority
            value.setdefault('resume_log',[]).append(now)
            # Attempts remain cumulative; retries cannot reset the daily budget.
            await self._execute("UPDATE minute_ingestion_jobs SET state='queued',priority=%s,next_retry_at=NULL,updated_at=%s,payload_json=%s WHERE job_key=%s",(priority,sqltime(now),encoded(value),key))
            return True

    async def reconcile_repaired_minute_job(self, ticker, day, result, now):
        """Close an old held job using an already published local assessment."""
        async with self.transaction():
            stamp = sqltime(now)
            rows = await self._fetchall("""SELECT * FROM minute_ingestion_jobs
                WHERE ticker=%s AND state='blocked' AND JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.date'))=%s
                  AND (lease_owner IS NULL OR lease_expires_at < %s)
                FOR UPDATE""", (ticker,day,stamp))
            changed = 0
            for row in rows:
                value = unpack(row)
                previous = value.get('last_result')
                reason = (previous or {}).get('reason_code')
                if reason not in (None,'request_lifecycle_unknown','source_response_unpublished'):
                    continue
                value.setdefault('reconciliation_log',[]).append({'at':now,'prior_result':previous,
                    'repair_evidence_ref':result['repair_evidence_ref']})
                value['last_result'] = result
                await self._execute("""UPDATE minute_ingestion_jobs SET state=%s,payload_json=%s,
                    next_retry_at=NULL,lease_expires_at=NULL,lease_owner=NULL,updated_at=%s WHERE job_key=%s""",
                    (result['state'],encoded(value),stamp,row['job_key']))
                changed += 1
            return changed
