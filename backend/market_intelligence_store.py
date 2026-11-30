"""Additive market-wide archive; immutable revisions retain actual availability.

The existing ticker-based MySQL tables remain readable. This bounded SQLite
archive follows the local research-store pattern and never rewrites their data.
"""
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from contextlib import contextmanager
from zoneinfo import ZoneInfo
from market_news_entities import relate
from market_importance import with_assessment
from omb_calendar import bls_release_key
from collections import Counter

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
    def connect(self, *, readonly=False):
        if readonly:
            conn = sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro', uri=True, timeout=2)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
            finally:
                conn.close()
            return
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
        if not self.path.exists(): return {}
        with self.connect(readonly=True) as conn:
            return {r['source']: json.loads(r['payload']) for r in conn.execute('SELECT * FROM source_status')}

    def set_source(self, source, value):
        with self.connect() as conn:
            conn.execute('INSERT INTO source_status VALUES (?,?) ON CONFLICT(source) DO UPDATE SET payload=excluded.payload',
                         (source, encoded(value)))

    def ingest(self, source, items, *, now=None, expected_revisions=None):
        available = utc(now)
        counts = {'fetched': len(items), 'new': 0, 'updated': 0, 'unchanged': 0}
        if expected_revisions is not None:
            counts['conflicts'] = 0
        with self.connect() as conn:
            # Maintenance uses optimistic version checks inside the same writer
            # transaction, so a live collector's newer data cannot be overwritten.
            conn.execute('BEGIN IMMEDIATE')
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
                if not url or urlsplit(url).scheme not in ('http','https') or not urlsplit(url).netloc:
                    raise ValueError('source_url_required')
                item['url'] = url
                identity = item.get('source_id') or url
                item_id = hashlib.sha256(f'{source}:{identity}'.encode()).hexdigest()
                # Retrieval time must not create a new revision or promote old news.
                for key in ('available_at', 'fetched_at', 'item_id', 'revision', 'first_seen_at', 'group_id', 'other_sources', 'selected_relation', 'relation_reason'):
                    item.pop(key, None)
                item = with_assessment(item)
                payload = encoded(item)
                exists = conn.execute('SELECT payload,revision FROM revisions WHERE item_id=? ORDER BY available_at DESC,rowid DESC LIMIT 1', (item_id,)).fetchone()
                if expected_revisions is not None and (not exists or exists['revision'] != expected_revisions.get(item_id)):
                    counts['conflicts'] += 1
                    continue
                if exists and exists['payload'] == payload:
                    counts['unchanged'] += 1
                    continue
                # A -> B -> A is a real revision, not an ignored duplicate.
                revision = hashlib.sha256((payload+available).encode()).hexdigest()
                inserted = conn.execute('INSERT OR IGNORE INTO revisions VALUES (?,?,?,?,?,?)',
                    (item_id, revision, available, item['kind'], source, encoded(item))).rowcount
                counts['updated' if exists else 'new'] += int(bool(inserted))
                if not inserted:
                    counts['unchanged'] += 1
        return counts

    def records(self, *, cutoff=None, kind=None):
        cutoff = utc(cutoff)
        if not self.path.exists(): return []
        with self.connect(readonly=True) as conn:
            # Rank only row identities, not large JSON payloads. Filter kind
            # AFTER selecting the latest known revision: an older revision of
            # another kind must never resurface, including point-in-time reads.
            rows = conn.execute('''SELECT r.* FROM revisions r JOIN (
                SELECT rowid AS rid, ROW_NUMBER() OVER
                (PARTITION BY item_id ORDER BY available_at DESC, rowid DESC) n
                FROM revisions WHERE available_at<=?) latest ON r.rowid=latest.rid
                WHERE latest.n=1 AND (? IS NULL OR r.kind=?)''', (cutoff, kind, kind)).fetchall()
        result = []
        for row in rows:
            item = json.loads(row['payload'])
            if item.get('assessment'):
                item['assessment'] = {**item['assessment'], 'assessed_at':row['available_at']}
            # Scheduled events can occur later; their publication must be known.
            if item.get('published_at') and item['published_at'] > cutoff:
                continue
            result.append({**item, 'source': row['source'], 'item_id': row['item_id'], 'revision': row['revision'],
                           'available_at': row['available_at'], 'group_id': hashlib.sha256(item['url'].encode()).hexdigest()})
        return result

    def query(self, *, cutoff=None, days=7, future_days=30, market=None, kind=None,
              ticker=None, instrument_type=None, sector=None, importance=None, cursor=0, limit=60, upcoming_only=False,
              assessment_status=None):
        now = datetime.fromisoformat(utc(cutoff)).astimezone(ZoneInfo('Asia/Taipei'))
        low, high = (now - timedelta(days=days)).date().isoformat(), (now + timedelta(days=future_days)).date().isoformat()
        records = []
        latest = self.records(cutoff=now, kind=kind)
        timed_releases = {'bls': set(), 'dol_bls': set()}
        for item in latest:
            if item['source'] in timed_releases and item['kind'] == 'event' and item.get('event_time'):
                key = bls_release_key(item)
                if key:
                    timed_releases[item['source']].add(key)
        confirmed_releases = timed_releases['bls'] | timed_releases['dol_bls']
        for item in latest:
            if item['source'] == 'dol_bls' and bls_release_key(item) in timed_releases['bls']:
                continue
            if item['source'] == 'omb_pfei' and (item.get('release_series'), item.get('release_month')) in confirmed_releases:
                continue
            stamp = item.get('event_date') if item['kind'] == 'event' else datetime.fromisoformat(item.get('published_at') or item['available_at']).astimezone(ZoneInfo('Asia/Taipei')).date().isoformat()
            if not stamp or not low <= stamp <= (high if item['kind'] == 'event' else now.date().isoformat()):
                continue
            if item['kind'] != 'event' and datetime.fromisoformat(item.get('published_at') or item['available_at']) < now - timedelta(days=days):
                continue
            if upcoming_only and item['kind']=='event' and stamp < now.date().isoformat():
                continue
            if market and market not in item.get('markets', []):
                continue
            if kind and item['kind'] != kind:
                continue
            if importance and item.get('importance') != importance:
                continue
            if assessment_status and (item.get('assessment') or {}).get('status','not_assessed') != assessment_status:
                continue
            entities = item.get('entities', [])
            if ticker:
                relation, reason = relate(item,ticker)
                if not relation:
                    continue
                item = {**item, 'selected_relation':relation, 'relation_reason':reason}
            if instrument_type and not any(e.get('instrument_type') == instrument_type for e in entities):
                continue
            if sector and not any(e.get('sector') == sector for e in entities):
                continue
            records.append(item)
        if kind == 'event':
            records.sort(key=lambda r: (r['event_date'],r['item_id']))
        else:
            # Unknown publication time is not "newest news" merely because an
            # old source index was first imported today. Known publication wins.
            records.sort(key=lambda r: (bool(r.get('published_at')),r.get('published_at') or r['available_at'], r['item_id']), reverse=True)
        # Only exact same canonical news URL is collapsed. Official bulk URLs
        # contain many different announcements and must never collapse together.
        grouped = {}
        for item in records:
            key = item['group_id'] if item['kind']=='news' else item['item_id']
            if key in grouped:
                grouped[key].setdefault('other_sources',[]).append({'source':item['source'],'url':item['url']})
            else:
                grouped[key] = item
        records = list(grouped.values())
        page = records[cursor:cursor + limit]
        return {'items': page, 'total': len(records), 'next_cursor': cursor + limit if cursor + limit < len(records) else None,
                'assessment_counts':dict(Counter((r.get('assessment') or {}).get('status','not_assessed') for r in records))}
