"""Additive market-wide archive; immutable revisions retain actual availability.

The existing ticker-based MySQL tables remain readable. This bounded SQLite
archive follows the local research-store pattern and never rewrites their data.
"""
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import contextmanager

from news_identity import canonicalize_news_url


def utc(value=None):
    value = value or datetime.now(timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('timestamp_timezone_required')
    return value.astimezone(timezone.utc).isoformat()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class MarketIntelligenceStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS revisions (
                item_id TEXT NOT NULL, revision TEXT NOT NULL, available_at TEXT NOT NULL,
                kind TEXT NOT NULL, source TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(item_id, revision));
            CREATE INDEX IF NOT EXISTS revision_available ON revisions(available_at,item_id);
            CREATE TABLE IF NOT EXISTS source_status (source TEXT PRIMARY KEY, payload TEXT NOT NULL);
        ''')
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def source_states(self):
        with self.connect() as conn:
            return {r['source']: json.loads(r['payload']) for r in conn.execute('SELECT * FROM source_status')}

    def set_source(self, source, value):
        with self.connect() as conn:
            conn.execute('INSERT INTO source_status VALUES (?,?) ON CONFLICT(source) DO UPDATE SET payload=excluded.payload',
                         (source, encoded(value)))

    def ingest(self, source, items, *, now=None):
        available = utc(now)
        counts = {'fetched': len(items), 'new': 0, 'updated': 0, 'unchanged': 0}
        with self.connect() as conn:
            for incoming in items:
                item = dict(incoming)
                if not item.get('title') or item.get('kind') not in ('news', 'announcement', 'release', 'event'):
                    raise ValueError('invalid_market_item')
                item['source'] = source
                if item.get('published_at'):
                    item['published_at'] = utc(item['published_at'])
                if item.get('event_time'):
                    item['event_time'] = utc(item['event_time'])
                url = canonicalize_news_url(item.get('url'))
                if not url:
                    raise ValueError('source_url_required')
                item['url'] = url
                identity = item.get('source_id') or url
                item_id = hashlib.sha256(f'{source}:{identity}'.encode()).hexdigest()
                # Retrieval time must not create a new revision or promote old news.
                for key in ('available_at', 'fetched_at', 'item_id', 'revision', 'first_seen_at'):
                    item.pop(key, None)
                revision = hashlib.sha256(encoded(item).encode()).hexdigest()
                exists = conn.execute('SELECT 1 FROM revisions WHERE item_id=? LIMIT 1', (item_id,)).fetchone()
                inserted = conn.execute('INSERT OR IGNORE INTO revisions VALUES (?,?,?,?,?,?)',
                    (item_id, revision, available, item['kind'], source, encoded(item))).rowcount
                counts['updated' if exists else 'new' if inserted else 'unchanged'] += int(bool(inserted))
                if not inserted:
                    counts['unchanged'] += 1
        return counts

    def records(self, *, cutoff=None):
        cutoff = utc(cutoff)
        with self.connect() as conn:
            rows = conn.execute('''SELECT * FROM (SELECT *, ROW_NUMBER() OVER
                (PARTITION BY item_id ORDER BY available_at DESC, rowid DESC) n
                FROM revisions WHERE available_at<=?) WHERE n=1''', (cutoff,)).fetchall()
        result = []
        for row in rows:
            item = json.loads(row['payload'])
            # Scheduled events can occur later; their publication must be known.
            if item.get('published_at') and item['published_at'] > cutoff:
                continue
            result.append({**item, 'item_id': row['item_id'], 'revision': row['revision'],
                           'available_at': row['available_at'], 'group_id': hashlib.sha256(item['url'].encode()).hexdigest()})
        return result

    def query(self, *, cutoff=None, days=7, future_days=30, market=None, kind=None,
              ticker=None, instrument_type=None, sector=None, importance=None, cursor=0, limit=60):
        now = datetime.fromisoformat(utc(cutoff))
        low, high = (now - timedelta(days=days)).date().isoformat(), (now + timedelta(days=future_days)).date().isoformat()
        records = []
        for item in self.records(cutoff=now):
            stamp = item.get('event_date') if item['kind'] == 'event' else (item.get('published_at') or item['available_at'])[:10]
            if not stamp or not low <= stamp <= (high if item['kind'] == 'event' else now.date().isoformat()):
                continue
            if market and market not in item.get('markets', []):
                continue
            if kind and item['kind'] != kind:
                continue
            if importance and item.get('importance') != importance:
                continue
            entities = item.get('entities', [])
            if ticker and not any(e.get('ticker') == ticker for e in entities):
                continue
            if instrument_type and not any(e.get('instrument_type') == instrument_type for e in entities):
                continue
            if sector and not any(e.get('sector') == sector for e in entities):
                continue
            records.append(item)
        records.sort(key=lambda r: (r.get('published_at') or r['available_at'], r['item_id']), reverse=True)
        page = records[cursor:cursor + limit]
        return {'items': page, 'total': len(records), 'next_cursor': cursor + limit if cursor + limit < len(records) else None}
