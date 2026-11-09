from market_news_entities import target, relate, enrich
from market_intelligence_store import MarketIntelligenceStore
from test_market_wide_news import article
import pytest


def test_taiwan_contract_and_us_tmf_are_different_entities():
    assert target('TMFK6')['family']=='TMF'
    assert target('TMF')['market']=='US' and target('TMF')['family'] is None
    row=dict(markets=['TW'],entities=[dict(ticker='TMFL6',market='TW',family='TMF')])
    assert relate(row,'TMFK6')[0]=='family'
    assert relate(row,'TMF')[0] is None
    assert relate(dict(markets=['TW'],entities=[]),'TMFK6')[0]=='market_context'
    assert relate(dict(markets=['TW'],entities=[dict(ticker='2330.TW',market='TW')]),'TMFK6')[0] is None


def test_multi_issuer_names_and_codes_reject_ambiguous_names():
    roster=[dict(ticker='2330.TW',name='台積電',sector='半導體'),dict(ticker='2317.TW',name='鴻海'),
            dict(ticker='1101.TW',name='重名'),dict(ticker='1102.TW',name='重名'),dict(ticker='00878.TW',name='國泰永續高股息')]
    row=enrich([article(title='台積電、鴻海（2317）與重名公司 2026 年展望（00878）')],roster)[0]
    assert {e['ticker'] for e in row['entities']}=={'2330.TW','2317.TW','00878.TW'}
    assert next(e for e in row['entities'] if e['ticker']=='00878.TW')['instrument_type']=='etf'
    assert row['price_confirmation']=='not_evaluated'
    assert not enrich([article(title='台積電',markets=['US'])],roster)[0]['entities']


def test_city_names_are_not_company_mentions_without_financial_evidence():
    roster=[dict(ticker='1473.TW',name='台南'),dict(ticker='2317.TW',name='鴻海')]
    assert not enrich([article(title='太空產業博覽會台南登場，112家廠商齊聚')],roster)[0]['entities']
    assert enrich([article(title='台南營收成長')],roster)[0]['entities'][0]['ticker']=='1473.TW'
    assert enrich([article(title='鴻海（2317）展望')],roster)[0]['entities'][0]['ticker']=='2317.TW'


def test_revision_reversion_is_new_and_as_known_cutoff_preserved(tmp_path):
    s=MarketIntelligenceStore(tmp_path/'a.sqlite')
    for hour,title in [(2,'A'),(3,'B'),(4,'A')]:
        s.ingest('feed',[article(title=title)],now=f'2026-11-09T0{hour}:00:00+00:00')
    assert s.records(cutoff='2026-11-09T03:30:00+00:00')[0]['title']=='B'
    assert s.records(cutoff='2026-11-09T04:30:00+00:00')[0]['title']=='A'


def test_canonical_news_group_keeps_sources_but_does_not_merge_bulk_notices(tmp_path):
    s=MarketIntelligenceStore(tmp_path/'a.sqlite')
    s.ingest('one',[article(url='https://example.com/a?utm_source=x')],now='2026-11-09T02:00:00+00:00')
    s.ingest('two',[article(url='https://example.com/a')],now='2026-11-09T02:00:00+00:00')
    result=s.query(cutoff='2026-11-09T03:00:00+00:00')
    assert result['total']==1 and len(result['items'][0]['other_sources'])==1
    s.ingest('bulk',[article(kind='announcement',source_id=str(i)) for i in range(2)],now='2026-11-09T02:00:00+00:00')
    assert s.query(kind='announcement',cutoff='2026-11-09T03:00:00+00:00')['total']==2


@pytest.mark.anyio
async def test_alert_projection_excludes_indirect_family_events(tmp_path):
    from market_news_service import MarketNewsService
    service=MarketNewsService(tmp_path/'a.sqlite')
    service.store.ingest('expiry',[article(kind='event',published_at=None,event_date='2026-11-18',entities=[dict(ticker='TMFK6',family='TMF',market='TW')])])
    assert not await service.legacy_events(ticker='TMFL6')
    assert (await service.legacy_events(ticker='TMFK6'))[0]['ticker']=='TMFK6'
