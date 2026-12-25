from datetime import date
from pathlib import Path
import sys
import pytest

# Standalone runs must not depend on another test module adding the CLI path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from scripts import send_daily_tw_report_email as report_email
from repositories.market_data import MarketDataMixin
from scheduler import sync_taiwan_chips_for_day


@pytest.mark.anyio
async def test_dated_coverage_cannot_use_later_or_wrong_source_bars():
    class Repository(MarketDataMixin):
        async def _fetchall(self, *args): return []
        async def list_tw_equity_universe(self, **kwargs):
            return [dict(ticker=t, symbol=t[:4]) for t in ('2330.TW', '2317.TW', '2609.TW')]
        async def get_latest_ohlcv_many(self, tickers, interval):
            return {t: {'date': '2026-10-15'} for t in tickers}
        async def get_ohlcv_on_date_many(self, tickers, target_date, interval):
            assert target_date == '2026-10-14'
            bar = dict(date=target_date, open=100, high=102, low=99, close=101, volume=100, source='fubon_neo')
            return {'2330.TW': bar, '2317.TW': {**bar, 'source': 'yahoo_finance'}}
    result = await Repository().get_tw_analysis_kline_coverage(target_date='2026-10-14')
    assert result['latest_covered_count'] == 1
    assert result['latest_coverage_pct'] == 33.33
    assert result['missing_tickers'] == ['2317.TW', '2609.TW']


def readiness_fetch(path_coverage):
    def fetch(url, **kwargs):
        if '/api/health' in url: return {'status': 'ok'}
        if 'analysis-coverage' in url: return path_coverage
        if 'status=running' in url: return {'items': [{'ticker': '00845B.TWO'}]}
        if 'status=pending' in url: return {'items': [{'ticker': '0050.TW'}]}
        if '/chips/coverage' in url:
            return {'resolved_date': '2026-10-15', 'source_counts': {'twse_t86': 1000, 'tpex_3itrade_hedge': 800}}
        raise AssertionError(url)
    return fetch


def test_history_queue_does_not_block_verified_day_and_zero_is_not_historical_coverage(monkeypatch):
    coverage = dict(target_date='2026-10-15', coverage_basis='validated_target_date',
                    latest_coverage_pct=100, latest_covered_count=100, universe_count=100, coverage_pct=100)
    monkeypatch.setattr(report_email, '_http_json', readiness_fetch(coverage))
    monkeypatch.setattr(report_email, '_expected_latest_date', lambda d: d)
    args = dict(base_url='http://test', report_date='2026-10-15', min_stock_kline_ready_pct=99)
    assert report_email.check_data_readiness(**args).ready
    coverage.update(latest_coverage_pct=0, latest_covered_count=0)
    result = report_email.check_data_readiness(**args)
    assert not result.ready and result.stock_kline_ready_pct == 0


def test_ready_gate_preserves_raw_coverage_and_reports_verified_no_trade(monkeypatch):
    coverage = dict(target_date='2026-10-15', coverage_basis='validated_target_date',
                    latest_coverage_pct=98, latest_covered_count=98, universe_count=100,
                    report_ready_coverage_pct=100, verified_no_trade_count=2, required_traded_count=98)
    monkeypatch.setattr(report_email, '_http_json', readiness_fetch(coverage))
    monkeypatch.setattr(report_email, '_expected_latest_date', lambda d: d)
    result = report_email.check_data_readiness(base_url='http://test', report_date='2026-10-15',
                                              min_stock_kline_ready_pct=99)
    assert result.ready and result.stock_kline_ready_pct == 100
    assert result.stock_kline_raw_ready_pct == 98
    assert result.stock_kline_no_trade_count == 2 and result.stock_kline_required_count == 98


def test_cli_timeout_records_reason_without_generating_or_sending(monkeypatch, tmp_path):
    monkeypatch.setattr(report_email, 'PROJECT_ROOT', tmp_path)
    written = []
    failure = report_email.DataReadiness(False, True, '2026-10-15', '', True, 1, 0, None,
        '2026-10-14', '2026-10-15', 1, 1, 100, ['Kline coverage below threshold'])
    monkeypatch.setattr(report_email, '_load_dotenv', lambda *args: None)
    monkeypatch.setattr(report_email, 'skip_closed_report', lambda d: False)
    monkeypatch.setattr(report_email.sys, 'argv', ['report', '--date', '2026-10-15', '--context-only', '--wait-for-data-ready'])
    monkeypatch.setattr(report_email, 'wait_for_data_ready', lambda **kwargs: failure)
    monkeypatch.setattr(report_email, '_write_text', lambda path, text: written.append((path, text)))
    monkeypatch.setattr(report_email, 'build_report', lambda **kwargs: pytest.fail('Generated incomplete report'))
    assert report_email.main() == 2
    assert len(written) == 2 and all('report_readiness_' in p.name for p, _ in written)


@pytest.mark.anyio
async def test_chip_job_retries_network_failure_and_rejects_old_date():
    calls = []
    async def fetch(day, **kwargs):
        assert kwargs['allow_fallback'] is False
        calls.append(day)
        if len(calls) == 1: raise RuntimeError('DNS unavailable')
        return {'resolved_date': '2026-10-14' if len(calls) == 2 else '2026-10-15'}
    result = await sync_taiwan_chips_for_day(fetch, date(2026, 10, 15), attempts=3, retry_seconds=0)
    assert result['resolved_date'] == '2026-10-15' and len(calls) == 3
