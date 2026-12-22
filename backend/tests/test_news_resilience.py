from datetime import datetime,timedelta,timezone
from unittest.mock import AsyncMock
import httpx
import pytest
import market_news_sources as sources


@pytest.mark.anyio
async def test_expiry_night_session_retry_respects_backoff_then_returns_to_normal_interval(tmp_path, monkeypatch):
    from market_news_service import MarketNewsService
    from types import SimpleNamespace
    now = datetime.now(timezone.utc)
    service = MarketNewsService(tmp_path / 'archive.sqlite')
    async def contracts(**kwargs):
        assert kwargs['session'] == 'AFTERHOURS'
        return [{'symbol': kwargs['product'] + 'A7', 'endDate': '2027-01-20'}]
    lookup = AsyncMock(side_effect=contracts)
    monkeypatch.setattr(sources, 'resolve_futopt_session', lambda s: 'AFTERHOURS')
    sources.register_market_sources(service, None, SimpleNamespace(_fetch_cached_tickers=lookup))
    key = 'taifex_expiry'
    service.collectors = {key: service.collectors[key]}
    status = {'checked_at': (now - timedelta(minutes=4)).isoformat(), 'status': 'failed'}
    service.store.set_source(key, {**status, 'retry_at': (now + timedelta(minutes=1)).isoformat()})
    await service.refresh()
    assert lookup.await_count == 0
    service.store.set_source(key, {**status, 'retry_at': (now - timedelta(minutes=1)).isoformat()})
    result = await service.refresh()
    assert result['run_counts']['fetched'] == 3
    await service.refresh()
    assert lookup.await_count == 3


@pytest.mark.anyio
async def test_yahoo_uses_named_client_only_on_published_rss_endpoint(monkeypatch):
    async def serve(request):
        named = request.headers['user-agent'].startswith('Stock-System ')
        if str(request.url) == sources.YAHOO_MARKET and not named:
            return httpx.Response(404)
        if str(request.url) != sources.YAHOO_MARKET:
            assert not named
        return httpx.Response(200, text='<rss><channel><item><title>Example</title>'
                              '<link>https://tw.stock.yahoo.com/news/example</link>'
                              '</item></channel></rss>')

    client = httpx.AsyncClient
    monkeypatch.setattr(sources.httpx, 'AsyncClient',
                        lambda **kwargs: client(transport=httpx.MockTransport(serve), **kwargs))
    rows = await sources.collect_feed(sources.YAHOO_MARKET, ['TW', 'GLOBAL'])
    assert [row['title'] for row in rows] == ['Example']
    await sources.download('https://example.com/rss')


@pytest.mark.anyio
async def test_changed_news_request_rechecks_only_cached_404_once(tmp_path):
    from market_news_service import MarketNewsService

    service=MarketNewsService(tmp_path/'archive.sqlite')
    now=datetime.now(timezone.utc)
    calls={}
    for name,code,retry_after in [('old_404',404,False),('retry_after',404,True),('rate_limit',429,False),('denied',403,False)]:
        request=httpx.Request('GET','https://example.com/rss')
        error=httpx.HTTPStatusError('failed',request=request,response=httpx.Response(code,request=request))
        error.source_diagnostics={'http_status':code}
        calls[name]=AsyncMock(side_effect=error)
        service.register(name,calls[name],label=name,markets=['TW'],request_profile='new')
        service.store.set_source(name,{'checked_at':(now-timedelta(minutes=2)).isoformat(),
            'retry_at':(now+timedelta(minutes=10)).isoformat(),'status':'failed',
            'error_detail':{'http_status':code,'retry_after_supplied':retry_after}})
    await service.refresh()
    await service.refresh(force=True)
    assert {name:call.await_count for name,call in calls.items()}=={'old_404':1,'retry_after':0,'rate_limit':0,'denied':0}


def calendar(day='Friday, July 10, 2026'):
    return f'<p>NOTE: All times on calendar are Eastern Time.</p><table><tr><th>Date</th><th>Time</th><th>Release</th></tr><tr><td>{day}</td><td>08:30 AM</td><td>Employment Situation</td></tr></table>'


@pytest.mark.anyio
async def test_bea_keeps_own_identity_unfolding_and_utc_dates():
    text='BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:gdp\nSUMMARY:GDP\\, 3rd Quar\n ter\nDTSTART;VALUE=DATE-TIME:20261125T133000Z\nEND:VEVENT\nEND:VCALENDAR'
    rows=await sources.collect_bea(fetch=AsyncMock(return_value=text))
    assert rows[0]['url']==sources.BEA
    assert rows[0]['title']=='GDP, 3rd Quarter'
    assert rows[0]['event_time']=='2026-11-25T13:30:00+00:00'
    assert rows[0]['source_class']=='official'
    assert 'BLS' in rows[0]['summary']
    with pytest.raises(ValueError):
        await sources.collect_bea(fetch=AsyncMock(return_value='<html>unavailable</html>'))


def test_official_calendar_requires_timezone_schema_and_converts_dst():
    row=sources.bls_html_calendar(calendar(),'https://www.bls.gov/schedule/2026/home.htm')[0]
    assert row['event_time']=='2026-07-10T08:30:00-04:00'
    row=sources.bls_html_calendar(calendar('Tuesday, November 10, 2026'),'https://www.bls.gov/schedule/2026/home.htm')[0]
    assert row['event_time']=='2026-11-10T08:30:00-05:00'
    with pytest.raises(ValueError):sources.bls_html_calendar('<html>Access denied</html>','https://www.bls.gov/')


def test_omb_calendar_keeps_tentative_dates_and_rejects_incomplete_month_columns():
    from omb_calendar import SERIES, parse_schedule

    page = ('PRINCIPAL FEDERAL ECONOMIC INDICATORS FOR 2027\n'
            'DEPT JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC\nBUREAU OF LABOR STATISTICS\n')
    page += ''.join(f'{name} \n(Data are for previous month) \n' + ' 8' * 12 + '\n' for name in SERIES)
    rows = parse_schedule([page], 2027, 'https://www.whitehouse.gov/sample.pdf', 'hash')
    assert len(rows) == 36
    assert rows[0]['release_month'] == '2027-01' and rows[0]['event_date'] == '2027-01-08'
    assert rows[0]['event_time'] is None and rows[0]['document_sha256'] == 'hash'
    with pytest.raises(ValueError, match='month_columns'):
        parse_schedule([page.replace(' 8' * 12, ' 8' * 11, 1)], 2027, 'url', 'hash')


@pytest.mark.anyio
async def test_bls_fallback_preserves_official_identity_and_denial():
    async def fetch(url):
        if url.endswith('.ics'):raise httpx.ConnectTimeout('timeout')
        return calendar()
    rows=await sources.collect_bls(fetch=fetch,now=datetime(2026,7,1,tzinfo=timezone.utc))
    assert rows[0]['retrieval_method']=='official_html' and rows[0]['source_class']=='official'
    request=httpx.Request('GET',sources.BLS)
    async def denied(url):
        raise httpx.HTTPStatusError('denied',request=request,response=httpx.Response(403,request=request))
    with pytest.raises(httpx.HTTPStatusError) as exc:await sources.collect_bls(fetch=denied)
    assert exc.value.source_diagnostics['access_restored'] is False


@pytest.mark.anyio
async def test_denied_calendar_lists_only_current_official_alternatives(tmp_path):
    from market_news_service import MarketNewsService

    service = MarketNewsService(tmp_path / 'archive.sqlite')
    now = datetime.now(timezone.utc)
    future = now + timedelta(days=8)
    request = httpx.Request('GET', sources.BLS)
    denied = httpx.HTTPStatusError('denied', request=request, response=httpx.Response(403, request=request))
    service.register('bls', AsyncMock(side_effect=denied), label='BLS', markets=['US'], interval=86400)
    common = {'kind': 'event', 'title': 'Consumer Price Index for October 2026',
              'url': 'https://www.dol.gov/test', 'event_date': future.date().isoformat()}
    service.register('dol_bls', AsyncMock(return_value=[{**common, 'event_time':future.isoformat()}]),
                     label='DOL', markets=['US'])
    service.register('omb_pfei', AsyncMock(return_value=[{**common, 'release_series':'cpi'}]),
                     label='OMB', markets=['US'])
    result = await service.refresh()
    assert result['status'] == 'partial' and result['healthy_sources'] == 2
    bls = result['sources'][0]
    assert bls['status'] == 'failed' and bls['error'] == 'HTTP 403'
    assert bls['next_scheduled_check_at'] > bls['retry_at']
    assert bls['alternative_sources'] == ['dol_bls', 'omb_pfei']
    dol, omb = bls['calendar_alternatives']
    assert dol['upcoming'] == [{'series':'cpi', 'date':common['event_date'], 'time':future.isoformat()}]
    assert omb['upcoming'] == [{'series':'cpi', 'date':common['event_date'], 'time':None}]
    assert (await service.status())['sources'][0]['calendar_alternatives'] == bls['calendar_alternatives']
    service.store.set_source('dol_bls', {'status':'no_results', 'counts':{'fetched':0}})
    service.store.set_source('omb_pfei', {'status':'available', 'counts':{'fetched':1},
                             'labor_dates':[{'series':'cpi','date':'2000-01-01','time':None}]})
    updated = (await service.status(refresh_complete=True))['sources'][0]
    assert updated['calendar_alternatives'] == [] and updated['alternative_sources'] == []
    # Older caches can report successful collection without inventing specific dates.
    service.store.set_source('dol_bls', {'status':'available', 'counts':{'fetched':2}})
    updated = (await service.status(refresh_complete=True))['sources'][0]
    assert updated['calendar_alternatives'][0]['upcoming'] == []
    assert updated['alternative_sources'] == ['dol_bls']


@pytest.mark.anyio
async def test_transient_retry_but_never_retry_denial_or_rate_limit(monkeypatch):
    call=AsyncMock(side_effect=[httpx.ConnectTimeout('temporary'),'success'])
    monkeypatch.setattr(sources,'_download_once',call)
    monkeypatch.setattr(sources.asyncio,'sleep',AsyncMock())
    assert await sources.download('https://example.com/')=='success'
    assert call.await_count==2
    for code in (403,429):
        req=httpx.Request('GET','https://example.com/')
        call=AsyncMock(side_effect=httpx.HTTPStatusError('no',request=req,response=httpx.Response(code,request=req)))
        monkeypatch.setattr(sources,'_download_once',call)
        with pytest.raises(httpx.HTTPStatusError) as exc:await sources.download(str(req.url))
        assert call.await_count==1
        assert exc.value.source_diagnostics['http_status']==code
