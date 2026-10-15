import pytest
from routers import market_data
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
