from types import SimpleNamespace
from unittest.mock import AsyncMock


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
