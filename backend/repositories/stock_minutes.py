"""MySQL-backed minute evidence. Reads do not mutate or contact providers."""
from datetime import datetime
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
        return [unpack(r) for r in rows]

    async def save_minute_manifest(self, table, value, *, day, ticker='', version='v1'):
        if table not in MANIFEST_TABLES: raise ValueError('invalid_manifest_table')
        identity = value.get('dataset_id') or digest(value)
        await self._execute(f'''INSERT IGNORE INTO {table}
            (record_id,trade_date,ticker,version,available_at,payload_json) VALUES (%s,%s,%s,%s,%s,%s)''',
            (identity,day,ticker,version,datetime.now(TZ).replace(tzinfo=None),encoded(value)))
        return identity

    async def list_minute_manifests(self, table, day, *, ticker=None, limit=200, offset=0):
        if table not in MANIFEST_TABLES: raise ValueError('invalid_manifest_table')
        params = [day];clause = ''
        if ticker is not None: clause=' AND ticker=%s';params.append(ticker)
        params.extend([min(max(int(limit),1),200),max(0,int(offset))])
        return [unpack(r) for r in await self._fetchall(f'''SELECT payload_json FROM {table}
            WHERE trade_date=%s{clause} ORDER BY available_at DESC,record_id LIMIT %s OFFSET %s''',tuple(params))]
