from datetime import datetime, timezone
import pytest
from data_quality_service import DataQualityService
from test_dated_security_coverage import Repository
from scripts.ai_daily_report_tw import _dated_coverage_markdown
from test_report_date_readiness import readiness_fetch
from scripts import send_daily_tw_report_email as email


@pytest.mark.anyio
async def test_quality_uses_previous_session_before_sync_window_and_caches(monkeypatch):
    from tw_trading_calendar import calendar
    monkeypatch.setattr(calendar,'previous_or_same',lambda day: day.isoformat())
    class Db(Repository):
        calls = 0
        async def get_tw_analysis_kline_coverage(self, **kwargs):
            self.calls += 1
            return await super().get_tw_analysis_kline_coverage(**kwargs)
    db = Db()
    service = DataQualityService(db,None,None,None)
    now = datetime(2026,10,16,1,tzinfo=timezone.utc)
    result = await service._stock_report_quality(now)
    assert result['target_date'] == '2026-10-15'
    assert result['required_traded_count'] == 3 and result['status'] == 'warning'
    assert not result['status_sources_available']
    await service._stock_report_quality(now)
    assert db.calls == 1
    await service._stock_report_quality(now.replace(hour=10))
    assert db.calls == 2


@pytest.mark.anyio
async def test_quality_failure_is_visible():
    class Db:
        async def get_tw_analysis_kline_coverage(self, **kwargs): raise RuntimeError('offline')
    result = await DataQualityService(Db(),None,None,None)._stock_report_quality(datetime(2026,10,16,1,tzinfo=timezone.utc))
    assert result['status'] == 'warning' and '核對失敗' in result['label']


@pytest.mark.anyio
async def test_verified_historical_venue_evidence_is_not_a_stale_live_source():
    class Db:
        async def get_tw_analysis_kline_coverage(self, **kwargs):
            return {'report_ready_coverage_pct': 100, 'status_sources': [
                {'source': 'tpex_emerging_daily', 'status': 'ok', 'checked_at': '2026-11-30T05:00:00'},
                {'source': 'tpex_listed', 'status': 'ok', 'checked_at': '2026-11-30T05:00:00'},
            ]}

    result = await DataQualityService(Db(), None, None, None)._stock_report_quality(
        datetime(2026, 12, 8, 10, tzinfo=timezone.utc),
    )
    assert result['source_issues'] == ['tpex_listed']


@pytest.mark.anyio
async def test_report_shows_denominator_reasons_unknowns_and_conflicting_gate(monkeypatch):
    coverage = await Repository().get_tw_analysis_kline_coverage(target_date='2026-10-15')
    text = '\n'.join(_dated_coverage_markdown(coverage,details=True))
    for expected in ['應有日K 3','已終止上市櫃 1','全日停牌 1','1002.TW','1004.TW','原始覆蓋率 16.67%']:
        assert expected in text
    coverage.update(report_ready_coverage_pct=100,status_conflicts=[{'ticker':'1001.TW'}])
    monkeypatch.setattr(email,'_http_json',readiness_fetch(coverage))
    monkeypatch.setattr(email,'_expected_latest_date',lambda d:d)
    gate = email.check_data_readiness(base_url='http://test',report_date='2026-10-15',min_stock_kline_ready_pct=99)
    assert not gate.ready and any('conflicts' in r for r in gate.reasons)
    assert gate.stock_kline_exclusion_counts == coverage['exclusion_counts']
