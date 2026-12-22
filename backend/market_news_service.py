"""Market-source collection is independent of watchlists and UI selection."""
import asyncio
from isolated_io import run_io
from datetime import datetime, timezone, timedelta
from pathlib import Path
from email.utils import parsedate_to_datetime
from time import monotonic
from zoneinfo import ZoneInfo

from market_intelligence_store import MarketIntelligenceStore, utc
from omb_calendar import bls_release_key

ROOT = Path(__file__).resolve().parents[1]
LABOR_CALENDARS = ('dol_bls', 'omb_pfei')


def _labor_dates(source, items):
    """Keep the latest fetch's actual dates, separate from historical revisions."""
    releases = []
    for item in items:
        if source == 'dol_bls':
            key = bls_release_key(item)
            if not key or not item.get('event_time'):
                continue
            series = key[0]
            stamp = utc(item['event_time'])
        else:
            series = item.get('release_series')
            stamp = None
        if series in ('employment', 'cpi', 'ppi') and item.get('event_date'):
            releases.append({'series': series, 'date': item['event_date'], 'time': stamp})
    return releases


def _labor_alternatives(sources, now):
    # A successful empty poll or an expired calendar cannot cover a missed feed.
    # For old source states retain fetched counts, without inferring future dates.
    today = now.astimezone(ZoneInfo('America/New_York')).date().isoformat()
    alternatives = []
    for source in sources:
        if source['source'] not in LABOR_CALENDARS or source['status'] != 'available':
            continue
        fetched = (source.get('counts') or {}).get('fetched', 0)
        if not fetched:
            continue
        releases = source.get('labor_dates')
        upcoming = {}
        for row in sorted(releases or [], key=lambda r: r['time'] or r['date']):
            if (row['time'] >= utc(now) if row['time'] else row['date'] >= today):
                upcoming.setdefault(row['series'], row)
        if releases is not None and not upcoming:
            continue
        alternatives.append({'source': source['source'], 'coverage': source['coverage'],
                             'fetched': fetched, 'upcoming': list(upcoming.values())})
    return alternatives


class MarketNewsService:
    def __init__(self, path=None):
        self.store = MarketIntelligenceStore(path or ROOT / '.runtime/market-intelligence.sqlite3')
        self.collectors = {}
        self._task = None
        self._lock = asyncio.Lock()
        self.enricher = None
        self._status_cache = None
        self._status_task = None

    def register(self, source, collector, *, label, markets, interval=600, coverage='latest_feed',
                 request_profile=None):
        self.collectors[source] = {'collect': collector, 'label': label, 'markets': markets,
                                   'interval_seconds': interval, 'coverage': coverage}
        if request_profile:
            self.collectors[source]['request_profile'] = request_profile

    async def refresh(self, *, force=False):
        async with self._lock:
            return await self._refresh(force=force)

    async def _refresh(self, *, force=False):
        states = await run_io('news-read', self.store.source_states)
        totals = dict(fetched=0, new=0, updated=0, unchanged=0, failed=0, checked_sources=0)
        for source, config in self.collectors.items():
            now = datetime.now(timezone.utc)
            old = states.get(source, {})
            # A changed request may recheck a cached missing resource once.
            # Server Retry-After and access/rate-limit failures remain binding.
            profile = config.get('request_profile')
            error_detail = old.get('error_detail') or {}
            stale_not_found = (profile and profile != old.get('request_profile')
                               and error_detail.get('http_status') == 404
                               and not error_detail.get('retry_after_supplied'))
            if old.get('retry_at') and old['retry_at'] > utc(now) and not stale_not_found:
                continue
            # Contract metadata can vanish temporarily at a session change.
            # Its successful six-hour cadence must not mask a due retry.
            retry_expiry = (source == 'taifex_expiry' and old.get('status') == 'failed'
                            and old.get('retry_at') and old['retry_at'] <= utc(now))
            gap = 60 if force or stale_not_found or retry_expiry else max(60, config['interval_seconds'])
            if old.get('checked_at') and (now - datetime.fromisoformat(old['checked_at'])).total_seconds() < gap:
                continue
            state = {**old, 'checked_at': utc(now), 'status': 'refreshing'}
            if profile:
                state['request_profile'] = profile
            totals['checked_sources'] += 1
            await run_io('news-write', self.store.set_source, source, state)
            try:
                # One unresponsive source must not stop every later publisher.
                # No partially collected source is committed on timeout.
                async with asyncio.timeout(config.get('timeout_seconds', 90)):
                    items = await config['collect']()
                    if self.enricher:
                        items = await self.enricher(items)
                finished = datetime.now(timezone.utc)
                if source in LABOR_CALENDARS:
                    dates = _labor_dates(source, items)
                stats = await run_io('news-write', self.store.ingest, source, items, now=finished)
                for key, value in stats.items():
                    totals[key] += value
                state.update(status='available' if items else 'no_results', last_success_at=utc(finished),
                             counts=stats, failures=0, error=None, retry_at=None, error_detail=None,
                             retrieval_methods=sorted({r['retrieval_method'] for r in items if r.get('retrieval_method')}),
                             fallback_used=any(r.get('retrieval_method')=='official_html' for r in items))
                if source in LABOR_CALENDARS:
                    state['labor_dates'] = dates
            except Exception as exc:
                totals['failed'] += 1
                response = getattr(exc, 'response', None)
                code = getattr(response, 'status_code', None)
                failures = old.get('failures', 0) + 1
                delay = min(3600, 60 * 2 ** min(failures - 1, 6))
                retry = getattr(response, 'headers', {}).get('Retry-After') if response is not None else None
                if retry and str(retry).isdigit():
                    delay = max(delay, min(int(retry), 86400))
                elif retry:
                    try:
                        delay = max(delay, min((parsedate_to_datetime(retry)-now).total_seconds(), 86400))
                    except (TypeError, ValueError):
                        pass
                state.update(status='failed', failures=failures, error=f'HTTP {code}' if code else type(exc).__name__,
                             error_detail={**getattr(exc,'source_diagnostics',{'stage':type(exc).__name__}),
                                           'retry_after_supplied':bool(retry)},
                             retry_at=utc(now + timedelta(seconds=delay)))
            await run_io('news-write', self.store.set_source, source, state)
        return {**await self.status(refresh_complete=True), 'run_counts': totals}

    def request_refresh(self, *, force=False):
        if self._task is not None and not self._task.done():
            return 'already_running'
        self._task = asyncio.create_task(self.refresh(force=force), name='market-wide-news-refresh')
        # Consume failures at the job boundary; source errors are persisted above.
        self._task.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
        return 'queued'

    async def _source_states_for_status(self, *, refresh_complete):
        key = self.store.path
        if not refresh_complete and self._status_cache:
            cached_key, expires, states = self._status_cache
            if cached_key == key and monotonic() < expires:
                return states
        # Polling different panels shares the same small status read.
        if refresh_complete:
            self._status_task = None
            self._status_cache = None
            states = await run_io('news-read', self.store.source_states)
        else:
            pending = self._status_task
            if not pending or pending[0] != key or pending[1].done():
                task = asyncio.create_task(run_io('news-read', self.store.source_states))
                task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
                self._status_task = (key, task)
            else:
                task = pending[1]
            states = await asyncio.shield(task)
            if self._status_task != (key, task):
                return states
        self._status_cache = (key, monotonic() + 5, states)
        return states

    async def status(self, *, refresh_complete=False):
        states = await self._source_states_for_status(refresh_complete=refresh_complete)
        now = datetime.now(timezone.utc)
        sources = []
        for key, config in self.collectors.items():
            value = {**{k: v for k, v in config.items() if k != 'collect'}, 'source': key,
                     'status': 'not_synced', **states.get(key, {})}
            if value['status'] in ('available', 'no_results') and value.get('last_success_at'):
                age = (now - datetime.fromisoformat(value['last_success_at'])).total_seconds()
                value['age_seconds'] = round(age)
                if age > max(config['interval_seconds'] * 2, 1800):
                    value['status'] = 'stale'
            if value['status'] == 'refreshing' and (self._task is None or self._task.done()):
                value.update(status='failed', error='interrupted_refresh')
            sources.append(value)
        # Alternative publishers supply complementary coverage, never count as
        # recovery of the failed publisher or replace its identity in storage.
        healthy_ids={s['source'] for s in sources if s['status'] in ('available','no_results')}
        for source in sources:
            if source['source']=='yahoo_market':
                source['alternative_sources']=[k for k in ('cna_finance','twse_news') if k in healthy_ids]
            if source['source']=='bls':
                alternatives = _labor_alternatives(sources, now)
                source['alternative_sources'] = [row['source'] for row in alternatives]
                if source['status'] in ('failed', 'stale', 'no_results'):
                    source['calendar_alternatives'] = alternatives
                    if source.get('checked_at'):
                        scheduled = datetime.fromisoformat(source['checked_at']) + timedelta(
                            seconds=source['interval_seconds'])
                        source['next_scheduled_check_at'] = max(utc(scheduled), source.get('retry_at') or '')
        for source in sources:
            source.pop('labor_dates', None)
        running = not refresh_complete and self._task is not None and not self._task.done()
        healthy = sum(s['status'] in ('available', 'no_results') for s in sources)
        return {'status': 'refreshing' if running else 'not_synced' if not sources or not states else
                'available' if healthy == len(sources) else 'partial' if healthy else 'failed',
                'refreshing': running, 'sources': sources, 'healthy_sources': healthy,
                'source_count': len(sources), 'scope': 'market_wide',
                'coverage_gaps': ['海外個別公司財報／除息未接入', '港股／陸股專屬來源未接入',
                    '法說附件尚未解析逐家公司時刻', 'RSS僅涵蓋來源提供的最新頁面，歷史缺口不自動補造',
                    'ETF／ETN／基金／REIT專屬公告源尚未完整涵蓋，分類僅依已收錄資料'],
                'notice': '涵蓋已列出的來源；未接入的市場及個股資訊不視為完整。'}

    async def query_items(self, **filters):
        return await run_io('news-read', self.store.query, **filters)

    async def overview(self, **filters):
        result = await self.query_items(**filters)
        status = await self.status()
        if status['status'] == 'available' and not result['total']:
            status['status'] = 'no_results'
        return {**result, **status, 'checked_at': utc(), 'filters': filters}

    async def legacy_events(self, *, ticker=None, date_from=None, date_to=None, limit=100):
        """Direct event projection for existing event alerts; never infer issuer
        events from family or market-context relationships."""
        rows = await run_io('news-read', self.store.query, kind='event', ticker=ticker,
                                       days=90, future_days=180, limit=100000)
        result=[]
        for row in rows['items']:
            if date_from and row['event_date'] < date_from or date_to and row['event_date'] > date_to:
                continue
            entities=row.get('entities') or [{}]
            for e in entities:
                if ticker and e.get('ticker') != ticker:
                    continue
                result.append({**row,'ticker':e.get('ticker'),'market':e.get('market') or 'GLOBAL',
                               'description':row.get('summary','')})
        return result[:limit]


market_news_service = MarketNewsService()
