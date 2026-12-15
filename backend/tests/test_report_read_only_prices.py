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
        if ticker == '^SOX':
            return [{'date': '2026-10-13', 'close': 100}, {'date': '2026-10-14', 'close': 104}]
        return [{'date': '2026-10-14', 'close': 100}, {'date': day, 'close': 105}]

    async def chips(tickers, *, limit, end_date, known_before):
        calls.append((tickers[0], limit, end_date, known_before))
        return {tickers[0]: [{'snapshot_date': day, 'source': 'twse_t86', 'institutional_net_buy_sell': 5}]}

    monkeypatch.setattr(reports.db, 'get_recent_ohlcv_rows', prices)
    monkeypatch.setattr(reports.db, 'list_taiwan_chip_snapshots_many', chips)
    async def macro(**_):
        return [{'metric_code': code, 'change_pct': -5, 'quote_timestamp': '2026-10-15T09:00:00+08:00'}
                for code in ('TWII', 'SOX')]
    monkeypatch.setattr(reports.db, 'list_macro_snapshots', macro)
    query = {'report_date': day, 'cutoff': cutoff}
    path = '/api/reports/daily-tw/evidence/2330.TW'
    response = client.get(path, params=query)
    assert response.json()['data'][-1]['close'] == 105
    assert response.json()['cutoff'] == cutoff
    assert client.get(path, params={**query, 'kind': 'chips', 'limit': 20}).json()['series'][0]['source'] == 'twse_t86'
    spot = client.get('/api/reports/daily-tw/spot-reference', params=query).json()
    assert spot['spot_reference'][0]['change_pct'] == pytest.approx(5)
    assert spot['market_context']['index_references']['TWII']['change_pct'] == pytest.approx(5)
    assert spot['market_context']['index_references']['SOX']['source_date'] == '2026-10-14'
    assert spot['market_context']['index_references']['SOX']['change_pct'] == pytest.approx(4)
    assert spot['market_context']['risk_score'] == 0
    assert spot['market_context']['overall_risk'] == 'unknown'
    assert spot['market_context']['missing_risk_inputs'] == ['DXY', 'US10Y', 'VIX']
    assert calls == [('2330.TW', 60, day, known), ('2330.TW', 20, day, known),
                     ('^TWII', 2, day, known), ('^TWOII', 2, day, known), ('^SOX', 2, '2026-10-14', known)]
    assert client.get(path, params={**query, 'cutoff': '2026-10-15T19:42:00'}).status_code == 422


@pytest.mark.anyio
async def test_frozen_index_does_not_substitute_preliminary_or_disconnected_closes():
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from report_market_reference import load_index_reference

    cutoff = datetime.fromisoformat('2026-12-14T19:30:25+08:00')
    reports_day = date(2026, 12, 14)
    db = SimpleNamespace(get_recent_ohlcv_rows=AsyncMock(return_value=[
        {'date': '2026-12-08', 'close': 38976.81}, {'date': '2026-12-14', 'close': 37028.17},
    ]))
    reference = await load_index_reference(db, '^TWII', reports_day, cutoff)
    assert reference['price'] == 37028.17 and reference['change_pct'] is None

    db.get_recent_ohlcv_rows.return_value = [
        {'date': '2026-12-10', 'close': 8794.9502},
        {'date': '2026-12-11', 'close': 9167.8398,
         'available_epoch': datetime.fromisoformat('2026-12-11T15:59:00-05:00').timestamp()},
    ]
    assert await load_index_reference(db, '^SOX', reports_day, cutoff) is None
    db.get_recent_ohlcv_rows.return_value[-1]['available_epoch'] = cutoff.timestamp() + 1
    assert await load_index_reference(db, '^SOX', reports_day, cutoff) is None
    db.get_recent_ohlcv_rows.return_value[-1]['available_epoch'] = cutoff.timestamp() - 1
    reference = await load_index_reference(db, '^SOX', reports_day, cutoff)
    assert reference['source_date'] == '2026-12-11'
    assert reference['change_pct'] == pytest.approx(4.24, abs=.005)


def test_assembly_rejects_screened_candidates_with_conflicting_frozen_index(tmp_path):
    from scripts.daily_report import data_assembly, evidence

    day = '2026-12-14'
    cutoff = '2026-12-14T19:30:25+08:00'
    token = evidence.RUN.set(evidence.begin(tmp_path, day, frozen_cutoff=cutoff))
    def http(url, **_):
        if '/api/screener/run' in url:
            return {'filters': {'report_date': day}, 'point_in_time': {'cutoff': cutoff},
                    'items': [{'ticker': '2330.TW'}], 'market_context': {'index_references': {'TWII': {'change_pct': -5}}}}
        if '/spot-reference' in url:
            return {'report_date': day, 'cutoff': cutoff,
                    'spot_reference': [{'ticker': '^TWII', 'change_pct': .58}],
                    'market_context': {'index_references': {'TWII': {'change_pct': .58}}}}
        return {}

    try:
        assembled = data_assembly.assemble_source_data(base_url='http://test', report_date=day, http_json=http)
        assert assembled.market_context['index_references']['TWII']['change_pct'] == .58
        assert assembled.taifex['spot_reference'][0]['change_pct'] == .58
        assert assembled.screener['items'] == [] and assembled.screener['source_error']
        assert assembled.momentum_candidates_raw == []
    finally:
        evidence.RUN.reset(token)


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
