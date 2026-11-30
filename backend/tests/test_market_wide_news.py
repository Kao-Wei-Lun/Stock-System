import asyncio
from datetime import datetime, timezone, timedelta

import pytest
import requests

from market_intelligence_store import MarketIntelligenceStore
from market_news_service import MarketNewsService
from isolated_io import IOAdmissionTimeout


def article(**kwargs):
    return {'source_id': 'one', 'kind': 'news', 'title': '市場新聞', 'url': 'https://example.com/news/1',
            'published_at': '2026-11-09T01:00:00+00:00', 'markets': ['TW'], 'entities': [], **kwargs}


@pytest.mark.anyio
async def test_status_polling_uses_one_physical_read(tmp_path, monkeypatch):
    import market_news_service

    service = MarketNewsService(tmp_path/'archive.sqlite')
    count = 0
    async def read(_lane, _operation):
        nonlocal count
        count += 1
        await asyncio.sleep(.01)
        return {}

    monkeypatch.setattr(market_news_service, "run_io", read)
    await asyncio.gather(*(service.status() for _ in range(7)))
    await service.status()
    assert count == 1


@pytest.mark.parametrize(("path", "method"), [
    ("/api/intelligence/overview", "overview"),
    ("/api/intelligence/status", "status"),
    ("/api/events/calendar", "legacy_events"),
    ("/api/events/2330.TW", "legacy_events"),
    ("/api/news/2330.TW", "query_items"),
])
def test_busy_news_admission_returns_retryable_service_error(client, monkeypatch, path, method):
    from routers import intelligence

    async def rejected(**_kwargs):
        raise IOAdmissionTimeout("test admission pressure")

    async def empty(**_kwargs):
        return []

    monkeypatch.setattr(intelligence.market_news_service, method, rejected)
    monkeypatch.setattr(intelligence.db, "list_market_events", empty)
    monkeypatch.setattr(intelligence.db, "list_news_articles", empty)
    response = client.get(path)
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"


def test_revision_history_never_backdates_or_promotes_old_news(tmp_path):
    store = MarketIntelligenceStore(tmp_path/'archive.sqlite')
    first = store.ingest('feed', [article()], now='2026-11-09T02:00:00+00:00')
    assert first['new'] == 1
    assert not store.records(cutoff='2026-11-09T01:30:00+00:00')
    assert store.ingest('feed', [article()], now='2026-11-09T03:00:00+00:00')['unchanged'] == 1
    assert store.ingest('feed', [article(title='更正後標題')], now='2026-11-09T04:00:00+00:00')['updated'] == 1
    old = store.records(cutoff='2026-11-09T03:30:00+00:00')[0]
    assert old['title'] == '市場新聞' and old['available_at'].startswith('2026-11-09T02:')
    assert store.records(cutoff='2026-11-09T05:00:00+00:00')[0]['title'] == '更正後標題'


def test_future_publication_is_hidden_but_scheduled_event_is_allowed(tmp_path):
    store = MarketIntelligenceStore(tmp_path/'archive.sqlite')
    store.ingest('feed', [article(published_at='2026-11-10T00:00:00+00:00'),
        article(source_id='event', kind='event', event_date='2026-11-12')], now='2026-11-09T02:00:00+00:00')
    result = store.query(cutoff='2026-11-09T03:00:00+00:00')
    assert result['total'] == 1 and result['items'][0]['kind'] == 'event'


def test_market_ingestion_has_no_watchlist_or_twenty_symbol_limit(tmp_path):
    store = MarketIntelligenceStore(tmp_path/'archive.sqlite')
    store.ingest('bulk', [article(source_id=str(i), url=f'https://example.com/{i}', entities=[{'ticker':f'{i:04}.TW','instrument_type':'stock'}]) for i in range(54)],
                 now='2026-11-09T02:00:00+00:00')
    args = {'cutoff':'2026-11-09T03:00:00+00:00','limit':20}
    assert store.query(**args)['total'] == 54
    assert len(store.query(**args,cursor=40)['items']) == 14
    assert store.query(**args,ticker='0053.TW')['total'] == 1


@pytest.mark.anyio
async def test_refresh_is_nonblocking_coalesced_and_read_only_get_never_collects(tmp_path):
    service = MarketNewsService(tmp_path/'archive.sqlite')
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def collect():
        calls.append(1); entered.set(); await release.wait(); return []
    service.register('feed', collect, label='來源', markets=['TW'])
    assert (await service.overview())['status'] == 'not_synced'
    assert not calls
    assert service.request_refresh(force=True) == 'queued'
    await entered.wait()
    assert service.request_refresh(force=True) == 'already_running'
    release.set(); await service._task
    assert service._task.result()['status'] == 'available'
    assert service._task.result()['refreshing'] is False
    assert (await service.status())['sources'][0]['status'] == 'no_results'
    service.request_refresh(force=True); await service._task
    assert len(calls) == 1


@pytest.mark.anyio
@pytest.mark.parametrize('code', [401, 429, 503])
async def test_failed_source_retains_cache_and_backs_off(tmp_path, code):
    service = MarketNewsService(tmp_path/'archive.sqlite')
    service.store.ingest('feed', [article(published_at=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat())])
    calls = []
    async def collect():
        calls.append(1)
        response = requests.Response(); response.status_code=code
        response.headers['Retry-After']='180'
        raise requests.HTTPError(response=response)
    service.register('feed', collect, label='來源', markets=['TW'])
    await service.refresh(force=True)
    status = await service.status()
    assert status['status'] == 'failed'
    assert status['sources'][0]['error'] == f'HTTP {code}'
    assert len(service.store.records()) == 1
    await service.refresh(force=True)
    assert len(calls) == 1


@pytest.mark.anyio
async def test_one_source_failure_does_not_hide_another(tmp_path):
    service = MarketNewsService(tmp_path/'archive.sqlite')
    async def failed(): raise TimeoutError()
    async def empty(): return []
    service.register('bad',failed,label='bad',markets=['TW'])
    service.register('good',empty,label='good',markets=['US'])
    await service.refresh()
    assert (await service.status())['status'] == 'partial'
