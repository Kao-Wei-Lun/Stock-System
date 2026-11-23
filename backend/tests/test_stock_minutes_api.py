from types import SimpleNamespace
from unittest.mock import AsyncMock


def test_bars_and_diagnostics_share_dated_market_exclusions(client,monkeypatch):
    from routers import stock_minutes as api
    day='2026-11-20'; cutoff=day+'T20:00:00+08:00'
    universe={'date':day,'available_at':day+'T16:40:00+08:00','dated_eligibility':{'exclusions':[
        {'ticker':'2301.TW','reason':'suspended','event_key':'official','source':'TWSE','source_url':'https://www.twse.com.tw'}]}}
    db=SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[universe]),read_minute_observations=AsyncMock(return_value=[]))
    monkeypatch.setattr(api,'db',db)
    monkeypatch.setattr(api,'calendar',SimpleNamespace(session=lambda _: {'status':'open'}))
    common={'ticker':'2301.TW','cutoff':cutoff}
    bars=client.get('/api/market-data/minutes/bars',params={**common,'start':day+'T10:00:00+08:00',
        'end':day+'T10:05:00+08:00','interval':'5m'}).json()
    diagnostic=client.get('/api/market-data/minutes/diagnostics',params={**common,'date':day}).json()
    assert diagnostic['counts']==bars['quality'][0]['counts']=={'not_applicable':265}
    assert bars['items'][0]['quality']=='not_applicable' and bars['items'][0]['close'] is None
    assert db.list_minute_manifests.await_args.kwargs['cutoff'].isoformat()==cutoff


def test_coverage_keeps_uncollected_members_in_denominator(client,monkeypatch):
    from routers import stock_minutes as api
    store=SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[{'members':[{'ticker':'2330.TW','market':'TSE'},{'ticker':'2317.TW','market':'TSE'}]}]),
                          minute_quality_summary=AsyncMock(return_value=[{'ticker':'2330.TW','status':'complete','coverage_pct':100,'applicable_minutes':265,'resolved_minutes':265}]))
    monkeypatch.setattr(api,'db',store)
    r=client.get('/api/market-data/minutes/coverage?date=2026-10-27').json()
    assert r['universe_count']==2 and r['counts']=={'complete':1,'unknown':1}
    assert r['complete_instrument_pct']==50


def test_backfill_defaults_to_preview_and_rejects_invalid_range(client,monkeypatch):
    from routers import stock_minutes as api
    method=AsyncMock(return_value={'dry_run':True,'estimated_requests':2})
    monkeypatch.setattr(api.minute_ingestion,'enqueue',method)
    r=client.post('/api/market-data/minutes/backfills',json={'tickers':['2330.TW'],'start':'2026-10-20','end':'2026-10-21'})
    assert r.status_code==200 and method.call_args.kwargs['dry_run'] is True
    r=client.get('/api/market-data/minutes/bars?ticker=2330.TW&start=2026-10-20T09:00:00&end=2026-10-20T13:25:00&cutoff=2026-10-20T14:00:00')
    assert r.status_code==422


def test_no_roster_is_unknown_not_zero_opportunities(client,monkeypatch):
    from routers import stock_minutes as api
    monkeypatch.setattr(api,'db',SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[]),minute_quality_summary=AsyncMock(return_value=[])))
    r=client.get('/api/market-data/minutes/coverage?date=2026-10-27').json()
    assert r['status']=='universe_unavailable' and r['complete_instrument_pct'] is None


def test_coverage_separates_scope_without_hiding_missing_supported_data(client,monkeypatch):
    from routers import stock_minutes as api
    members=[{'ticker':'2330.TW','market':'TSE','instrument_type':'stock'},
             {'ticker':'0050.TW','market':'TSE','instrument_type':'etf'},
             {'ticker':'11011.TWO','market':'OTC','instrument_type':'other'}]
    store=SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[{'members':members}]),
                          minute_quality_summary=AsyncMock(return_value=[{'ticker':'2330.TW','status':'complete'}]))
    monkeypatch.setattr(api,'db',store)
    r=client.get('/api/market-data/minutes/coverage?date=2026-11-20&status=unknown&page_size=1').json()
    assert r['universe_count']==3 and r['counts']=={'complete':1,'unknown':2}
    assert r['collection_scope']=={'supported_count':2,'unsupported_count':1,
        'supported_counts':{'complete':1,'unknown':1},'unsupported_by_type':{'other':1}}
    assert r['total']==2 and r['items'][0]['collection_supported'] is True
    r=client.get('/api/market-data/minutes/coverage?date=2026-11-20&market=OTC').json()
    assert r['items'][0]['status']=='unknown' and r['items'][0]['collection_supported'] is False
    assert r['collection_scope']['supported_count']==0
