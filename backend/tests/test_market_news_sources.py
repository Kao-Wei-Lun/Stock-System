import pytest
from market_news_sources import rss_page, collect_feed, dividends, meeting_notices, fomc_calendar, bls_calendar


def feed(n, next_link=''):
    return '<rss xmlns:atom="http://www.w3.org/2005/Atom"><channel>'+''.join(
        f'<item><title>未自選公司 {i+n}</title><link>https://example.com/{i+n}</link><pubDate>Mon, 09 Nov 2026 00:00:00 GMT</pubDate></item>'
        for i in range(25))+next_link+'</channel></rss>'


@pytest.mark.anyio
async def test_full_feed_pages_no_watchlist_and_failure_restarts_without_partial_success():
    calls=[]
    async def fetch(url):
        calls.append(url)
        return feed(0,'<atom:link rel="next" href="/page2"/>') if url.endswith('/root') else feed(25)
    result=await collect_feed('https://example.com/root',['TW'],fetch=fetch)
    assert len(result)==50 and len(calls)==2
    async def broken(url):
        if url.endswith('page2'): raise TimeoutError()
        return await fetch(url)
    with pytest.raises(TimeoutError): await collect_feed('https://example.com/root',['TW'],fetch=broken)
    assert len(await collect_feed('https://example.com/root',['TW'],fetch=fetch))==50


def test_feed_validation_and_missing_time():
    row,_=rss_page('<rss><channel><item><title>A</title><link>/1</link></item></channel></rss>','https://example.com/feed',['TW'])
    assert row[0]['published_at'] is None and row[0]['url']=='https://example.com/1'
    for value in ['<html/>',feed(0,'<atom:link rel="next" href="https://evil.test/"/>'), '<rss><item><title>A</title></item></rss>']:
        with pytest.raises(ValueError):rss_page(value,'https://example.com/feed',['TW'])


def test_dividend_dates_do_not_assume_instrument_type_or_publication_time():
    row=dividends([dict(Date='1151117',Code='00878',Name='國泰永續高股息',CashDividend='')])[0]
    assert row['event_date']=='2026-11-17' and row['published_at'] is None and row['event_time'] is None
    assert row['entities'][0]['instrument_type']=='unknown'
    with pytest.raises(ValueError):dividends({})


def test_meeting_notices_never_invent_individual_dates():
    row=meeting_notices({'stat':'ok','data':[[1,'2026年上市公司辦理法人說明會(11月)','abc','def']]})[0]
    assert row['kind']=='announcement' and 'event_date' not in row
    assert row['published_at'] is None


def test_fomc_cross_month_date_only():
    data='<h4>2026 FOMC Meetings</h4><div class="fomc-meeting"><span class="fomc-meeting__month">Apr/May</span><span class="fomc-meeting__date">30-1*</span></div>'
    row=fomc_calendar(data)[0]
    assert row['event_date']=='2026-05-01' and row['event_time'] is None


@pytest.mark.parametrize('stamp,expected',[('20260710T083000','2026-07-10T08:30:00-04:00'),('20261110T083000','2026-11-10T08:30:00-05:00')])
def test_macro_dst(stamp,expected):
    text=f'BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:cpi\nSUMMARY:CPI\nDTSTART;TZID=America/New_York:{stamp}\nEND:VEVENT\nEND:VCALENDAR'
    assert bls_calendar(text)[0]['event_time']==expected


@pytest.mark.anyio
async def test_background_market_collection_never_reads_watchlist(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from background_tasks import BackgroundTaskService
    from market_news_service import market_news_service
    market_news_service.register('bulk',AsyncMock(return_value=[]),label='bulk',markets=['TW'])
    # Exercise the real slotted service: a SimpleNamespace misses undeclared
    # runtime state attributes and cannot validate the scheduler integration.
    fake=BackgroundTaskService(db=Mock(),fetcher=Mock(),quote_provider=Mock(),
        macro_snapshot_provider=SimpleNamespace(sync_macro_snapshots=AsyncMock(return_value=[])),
        market_event_provider=Mock(),news_provider=Mock(),startup_download_tickers=[],
        startup_download_delay_seconds=0,latest_data_sync_period='1d',latest_data_sync_interval='1d',logger=Mock())
    result=await BackgroundTaskService.sync_market_intelligence_snapshot(fake)
    assert result['scope']=='market_wide' and result['counts']['checked_sources']==1
    second=await BackgroundTaskService.sync_market_intelligence_snapshot(fake)
    assert second['counts']['checked_sources']==0
    assert fake.macro_snapshot_provider.sync_macro_snapshots.await_count==1
