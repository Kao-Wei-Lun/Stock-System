import pytest
from datetime import datetime
from routers import market_data, reports
from scripts import ai_daily_report_tw as report


@pytest.mark.anyio
async def test_report_price_read_never_triggers_sync_but_default_still_can(monkeypatch):
    calls = []
    async def rows(*args, **kwargs):
        return []
    async def sync(*args, **kwargs):
        calls.append(args[0])
    monkeypatch.setattr(market_data.db, 'get_ohlcv', rows)
    monkeypatch.setattr(market_data.fetcher, 'fetch_and_store', sync)
    monkeypatch.setattr(market_data, '_needs_history_backfill', lambda *args: True)
    result = await market_data._get_ohlc_payload('2330.TW', '6mo', '1d', auto_sync=False)
    assert result['data'] == [] and not calls
    await market_data._get_ohlc_payload('2330.TW', '6mo', '1d')
    assert calls == ['2330.TW']


def test_report_price_request_explicitly_disables_auto_sync(monkeypatch):
    seen = []
    def fetch(url, **kwargs):
        seen.append(url)
        return {'data': [{'date': '2026-10-15', 'close': 100}]}
    monkeypatch.setattr(report, '_fetch_optional_json', fetch)
    assert report._fetch_recent_daily_rows('http://test', '2330.TW')[0]['close'] == 100
    assert 'auto_sync=false' in seen[0]


def test_price_route_passes_read_only_flag(client, monkeypatch):
    async def payload(*args, **kwargs):
        return {'auto_sync': kwargs['auto_sync']}
    monkeypatch.setattr(market_data, '_get_ohlc_payload', payload)
    assert client.get('/api/kline/2330.TW?auto_sync=false').json() == {'auto_sync': False}
    assert client.get('/api/kline/2330.TW').json() == {'auto_sync': True}


def test_report_price_chip_and_spot_routes_use_the_same_frozen_version(client, monkeypatch):
    day = '2026-10-15'
    cutoff = '2026-10-15T19:42:00+08:00'
    known = datetime.fromisoformat(cutoff).timestamp()
    calls = []

    async def prices(ticker, *, limit, end_date, known_before):
        calls.append((ticker, limit, end_date, known_before))
        return [{'date': '2026-10-14', 'close': 100}, {'date': day, 'close': 105}]

    async def chips(tickers, *, limit, end_date, known_before):
        calls.append((tickers[0], limit, end_date, known_before))
        return {tickers[0]: [{'snapshot_date': day, 'source': 'twse_t86', 'institutional_net_buy_sell': 5}]}

    monkeypatch.setattr(reports.db, 'get_recent_ohlcv_rows', prices)
    monkeypatch.setattr(reports.db, 'list_taiwan_chip_snapshots_many', chips)
    query = {'report_date': day, 'cutoff': cutoff}
    path = '/api/reports/daily-tw/evidence/2330.TW'
    response = client.get(path, params=query)
    assert response.json()['data'][-1]['close'] == 105
    assert response.json()['cutoff'] == cutoff
    assert client.get(path, params={**query, 'kind': 'chips', 'limit': 20}).json()['series'][0]['source'] == 'twse_t86'
    assert client.get('/api/reports/daily-tw/spot-reference', params=query).json()['spot_reference'][0]['change_pct'] == pytest.approx(5)
    assert calls == [('2330.TW', 60, day, known), ('2330.TW', 20, day, known),
                     ('^TWII', 2, day, known), ('^TWOII', 2, day, known)]
    assert client.get(path, params={**query, 'cutoff': '2026-10-15T19:42:00'}).status_code == 422


def test_report_profiles_do_not_use_a_live_or_mismatched_price_response(monkeypatch, tmp_path):
    evidence = report.report_evidence
    day = '2026-10-15'
    run = evidence.begin(tmp_path, day)
    token = evidence.RUN.set(run)
    missing = {'data': [{'date': day, 'close': 100}]}
    replies = iter([missing, {**missing, 'report_date': day, 'cutoff': '2026-10-15T19:45:00+08:00'},
                    {**missing, 'report_date': day, 'cutoff': run['analysis_cutoff']}])
    seen = []

    def fetch(url, **_):
        seen.append(url)
        return next(replies)

    try:
        monkeypatch.setattr(report, '_fetch_optional_json', fetch)
        assert report._fetch_recent_daily_rows('http://test', '2330.TW') == []
        assert report._fetch_recent_daily_rows('http://test', '2330.TW') == []
        assert report._fetch_recent_daily_rows('http://test', '2330.TW') == missing['data']
        assert all('/api/reports/daily-tw/evidence/' in url and 'cutoff=' in url for url in seen)
    finally:
        evidence.RUN.reset(token)
