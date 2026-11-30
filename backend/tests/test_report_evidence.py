import importlib.util
from pathlib import Path
from datetime import datetime
import json
import pytest
from company_evidence import parse, CompanyEvidenceService
from opportunity_queue import save_json

spec=importlib.util.spec_from_file_location('evidence',Path(__file__).resolve().parents[2]/'scripts/daily_report/evidence.py')
e=importlib.util.module_from_spec(spec);spec.loader.exec_module(e)


def test_chip_windows_exclude_future_and_preserve_unknown():
    rows=[{'snapshot_date':f'2026-10-{i:02d}','source':'twse_t86','institutional_net_buy_sell':10,'foreign_net_buy_sell':5,'dealer_net_buy_sell':None} for i in range(1,12)]
    r=e.chip_evidence({'series':rows},'2026-10-10')
    assert r['latest_date']=='2026-10-10' and r['institutional_5d_sum']==50
    assert r['dealer_5d_sum'] is None and r['sample_counts']['dealer_5d_sum']==0
    assert r['unit']=='股' and r['source']==['twse_t86']


def test_news_timezones_and_cutoff_are_required():
    rows=[{'published_at':t} for t in ['2026-10-15T19:00:00+08:00','2026-10-15T12:00:00Z','2026-10-15T12:00:00','bad']]
    assert e.before_cutoff(rows,'2026-10-15T19:30:00+08:00')==[{**rows[0],'publication_status':'verified_timestamp'}]


def test_company_period_is_not_publication_time_and_archive_is_dated(tmp_path):
    fetched='2026-10-16T08:00:00+08:00'
    r=parse([{'公司代號':'2330','資料年月':'11509','營業收入-當月營收':'123'}],'twse_revenue',fetched)[0]
    assert r['published_at'] is None and r['available_at']==fetched
    service=CompanyEvidenceService(tmp_path)
    save_json(service.folder/'snapshot_20261016.json',{'checked_at':fetched,'items':[r]})
    assert service.read('2026-10-15T19:30:00+08:00')['status']=='unavailable'
    assert service.read('2026-10-16T19:30:00+08:00')['items'][0]['data_period']=='11509'
    a=parse([{'公司代號':'2330','發言日期':'115/10/15','發言時間':'18:30:00','主旨 ':'董事會通過財報'}],'twse_announcements',fetched)[0]
    assert a['published_at']=='2026-10-15T18:30:00+08:00'
    with pytest.raises(ValueError):parse({'bad':1},'twse_revenue',fetched)


def test_complete_daily_prices_do_not_hide_minute_failure():
    ctx={'report_date':'2026-10-15','coverage':{'report_date_coverage':{'report_ready_coverage_pct':100,'latest_covered_count':10,'required_traded_count':10}},
         'decision_feedback':{'intraday':{'items':[{'quality':'unavailable'}]}},'candidates':[]}
    result=e.attach(ctx)
    assert result['source_completeness'][0]['status']=='available'
    assert result['source_completeness'][1]['status']=='partial'
    assert any(r['source']=='分鐘確認' for r in result['repair_queue'])


def test_report_chip_enrichment_accepts_explicit_null_accumulation_profile(monkeypatch,tmp_path):
    from scripts import ai_daily_report_tw as report
    evidence=report.report_evidence
    token=evidence.RUN.set(evidence.begin(tmp_path,'2026-10-15'))
    try:
        run = evidence.RUN.get()
        def fetch(url, **_):
            assert '/api/reports/daily-tw/evidence/2330.TW' in url and 'kind=chips' in url
            return {'report_date': run['report_date'], 'cutoff': run['analysis_cutoff'],
                    'series': [{'snapshot_date': '2026-10-15', 'source': 'twse_t86', 'institutional_net_buy_sell': 5}]}
        monkeypatch.setattr(report, '_fetch_optional_json', fetch)
        row={'ticker':'2330.TW','accumulation_profile':None}
        report._ensure_chip_profiles('http://test',[row])
        assert row['accumulation_profile']['chip']['latest_date']=='2026-10-15'
        assert row['accumulation_profile']['chip']['institutional_5d_sum'] is None
    finally:evidence.RUN.reset(token)


def test_first_ready_run_can_freeze_after_schedule_but_reruns_and_history_cannot(monkeypatch, tmp_path):
    class Clock(datetime):
        @classmethod
        def now(cls, *args):
            return cls.fromisoformat('2026-11-30T20:08:00+08:00')

    monkeypatch.setattr(e, 'datetime', Clock)
    day = '2026-11-30'
    ready_at = '2026-11-30T20:07:00+08:00'
    approved = e.begin(tmp_path, day, readiness_checked_at=ready_at)
    assert approved['analysis_cutoff'] == '2026-11-30T20:08:00+08:00'
    assert approved['cutoff_basis'] == 'actual_ready_context'
    assert approved['scheduled_cutoff'] == '2026-11-30T19:30:00+08:00'

    frozen = '2026-11-30T19:41:00+08:00'
    replay = e.begin(tmp_path, day, readiness_checked_at=ready_at, frozen_cutoff=frozen)
    assert replay['analysis_cutoff'] == frozen and replay['cutoff_basis'] == 'prior_frozen_context'
    assert e.begin(tmp_path, day)['analysis_cutoff'] == approved['scheduled_cutoff']
    prior = e.begin(tmp_path, '2026-11-27', readiness_checked_at=ready_at)
    assert prior['analysis_cutoff'] == '2026-11-27T19:30:00+08:00'


def test_news_with_late_first_available_time_is_excluded():
    early = {'published_at': '2026-10-15T19:00:00+08:00', 'available_at': '2026-10-15T19:28:00+08:00'}
    late = {**early, 'available_at': '2026-10-15T19:31:00+08:00'}
    assert e.before_cutoff([early, late], '2026-10-15T19:30:00+08:00') == [
        {**early, 'publication_status': 'verified_timestamp'}]


def test_source_assembly_rejects_legacy_screener_without_frozen_revision(tmp_path):
    from scripts.daily_report.data_assembly import assemble_source_data
    from scripts.daily_report.evidence import RUN, begin

    day = '2026-10-15'
    run = begin(tmp_path, day)
    token = RUN.set(run)

    def fetch(url, **kwargs):
        if '/screener/run' in url:
            filters = kwargs['json_body']['filters']
            assert filters['analysis_cutoff'] == run['analysis_cutoff']
            return {'items': [{'ticker': '2330.TW'}], 'filters': filters}
        return {}

    try:
        result = assemble_source_data(base_url='http://test', report_date=day, http_json=fetch)
        assert result.screener['items'] == [] and result.screener['source_error']
        assert result.momentum_candidates_raw == []
    finally:
        RUN.reset(token)


def test_prior_context_is_archived_when_a_report_is_regenerated(monkeypatch,tmp_path):
    from scripts import ai_daily_report_tw as report
    monkeypatch.setattr(report,'_report_log_dir',lambda:tmp_path)
    monkeypatch.setattr(report,'_http_json',lambda *a,**k:{})
    monkeypatch.setattr(report,'_market_news_records',lambda *a,**k:[])
    monkeypatch.setenv('DAILY_REPORT_AI_ANALYSIS_ENABLED','false')
    report.build_report(base_url='http://example.invalid',report_date='2026-10-15')
    path=tmp_path/'codex_report_context_2026-10-15.json';old=path.read_bytes()
    report.build_report(base_url='http://example.invalid',report_date='2026-10-15')
    assert path.read_bytes()!=old
    assert any(p.read_bytes()==old for p in (tmp_path/'report_revisions/2026-10-15').glob('*.json'))


def test_stock_activity_report_preserves_unknown_share_and_scope():
    ctx={'capital_activity':{'as_of':'2026-10-16T13:30:00+08:00','sectors':[
        {'instrument_type':'stock','sector':'電子','amount':100,'share_pct':60,'share_change_pp':None,'top1_pct':90},
        {'instrument_type':'etf','sector':'ETF測試','amount':200}],
        'leaders':[{'ticker':'2330.TW','first_seen_at':'2026-10-16T10:00:00+08:00','status':'末次未在前十名，不能據此判定走弱'}]}}
    text='\n'.join(e.lines(ctx))
    assert '未提供 個百分點' in text and 'ETF測試' not in text
    assert '不能據此判定走弱' in text and '成交額不是淨流入' in text
    assert not any(word in text for word in ('期貨','模擬','Bot'))


def test_report_distinguishes_session_sampling_from_turnover_and_retains_event_cutoffs():
    ctx={'capital_activity':{'session_summary':{'status':'available','observed_minutes':100,'expected_minutes':270,'coverage_pct':100/270*100,
        'notice':'缺口不補值，不加總重疊五分鐘成交額。','sectors':[{'sector':'電子','instrument_type':'stock','weighted_share_pct':35,'observed_minutes':100,'maximum_top1_pct':80}]},
        'abnormal_activity':{'events':[{'ticker':'2330.TW','first_seen_at':'10:00','confirmed_at':'10:02','label':'異常活躍，方向未確認',
            'observed_price_change_pct':2,'latest_price_at':'13:30','observed_hot_minutes':15,'longest_continuous_minutes':8,'missing_followup_samples':3}]}}}
    text='\n'.join(e.lines(ctx))
    assert '時間加權成交占比 35.00%' in text and '不加總重疊' in text
    assert '價格截止 13:30' in text and '後續缺採樣 3 次' in text
    assert not any(word in text for word in ('期貨','模擬','Bot'))
