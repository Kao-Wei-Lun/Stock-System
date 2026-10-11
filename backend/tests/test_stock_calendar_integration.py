import asyncio
import importlib
import json
from datetime import datetime
from types import SimpleNamespace
import sys
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))

from opportunity_service import OpportunityService
from opportunity_tracking import TZ
from tw_trading_calendar import CalendarUnavailable, MarketClosed
from scripts import send_daily_tw_report_email as sender


def fail(*args, **kwargs):
    pytest.fail('must not access provider, database, snapshot or delivery')


@pytest.mark.parametrize('day', ['2026-10-09', '2026-10-10', '2027-01-04'])
def test_closed_or_unknown_service_does_no_work(tmp_path, day):
    service = OpportunityService(SimpleNamespace(get_ohlcv_range=fail), SimpleNamespace(fetch_and_store=fail), tmp_path)
    now = datetime.fromisoformat(day).replace(hour=10, tzinfo=TZ)
    assert asyncio.run(service.evaluate(now)) == 0
    assert not (tmp_path/'opportunities').exists()


def test_closed_snapshot_marks_legacy_observations_inactive_without_rewriting(tmp_path):
    folder=tmp_path/'opportunities'; folder.mkdir()
    path=folder/'opportunities_2026-10-09.json'
    raw=json.dumps({'status':'available','items':[{'actionable_observation':True}],'events':[{'event_id':'kept'}]})
    path.write_text(raw)
    service=OpportunityService(None,None,tmp_path)
    result=service.snapshot('2026-10-09')
    assert result['status']=='market_closed' and not result['items'][0]['actionable_observation']
    assert result['events']==[{'event_id':'kept'}] and path.read_text()==raw


@pytest.mark.parametrize('flags', [[], ['--skip-data-ready-wait'], ['--context-only'], ['--require-snapshot'], ['--dry-run']])
def test_report_sender_skips_closed_day_before_any_side_effect(tmp_path,monkeypatch,flags):
    monkeypatch.setattr(sender,'PROJECT_ROOT',tmp_path)
    monkeypatch.setattr(sender,'_load_dotenv',lambda *_:None)
    monkeypatch.setattr(sender,'wait_for_data_ready',fail)
    monkeypatch.setattr(sender,'_report_from_context_preview',fail)
    monkeypatch.setattr(sender,'check_api',fail)
    monkeypatch.setattr(sys,'argv',['send_daily_tw_report_email.py','--date','2026-10-09',*flags])
    assert sender.main()==0
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('name', ['ai_daily_report_tw','codex_daily_report_fallback','codex_daily_report_direct_db'])
def test_other_report_entrypoints_skip_closed_day(name,monkeypatch):
    report=importlib.import_module('scripts.'+name)
    for method in ('build_report','build_context','build_all','check_api'):
        if hasattr(report,method): monkeypatch.setattr(report,method,fail)
    monkeypatch.setattr(sys,'argv',[name+'.py','--date','2026-10-09'])
    assert report.main()==0


def test_unknown_calendar_stops_sender_even_if_wait_is_disabled(monkeypatch):
    monkeypatch.setattr(sender,'_load_dotenv',lambda *_:None)
    monkeypatch.setattr(sender,'check_api',fail)
    monkeypatch.setattr(sys,'argv',['send_daily_tw_report_email.py','--date','2027-01-04','--skip-data-ready-wait'])
    with pytest.raises(CalendarUnavailable): sender.main()


def test_expected_report_date_uses_holidays_and_spring_shutdown():
    assert sender._expected_latest_date('2026-10-09')=='2026-10-08'
    assert sender._expected_latest_date('2026-02-20')=='2026-02-11'


def test_entire_missing_session_blocks_price_confirmation(tmp_path):
    p=dict(plan_id='p',setup_id='s',ticker='2330.TW',signal_date='2026-10-07',entry_trigger=101,max_entry_price=102,stop_price=98)
    folder=tmp_path/'trade_plans';folder.mkdir()
    (folder/'plans_2026-10-07.json').write_text(json.dumps({'plans':[p]}))
    async def fetch(*a,**kw): pass
    async def rows(*a,**kw):
        if kw['interval']=='1d':return [{'date':'2026-10-07','close':100}]
        return [dict(date='2026-10-12T09:00:00+08:00',open=100,high=101.5,low=99,close=101,volume=20,source='fubon_neo')]
    service=OpportunityService(SimpleNamespace(get_ohlcv_range=rows),SimpleNamespace(fetch_and_store=fetch),tmp_path)
    asyncio.run(service.evaluate(datetime(2026,10,12,9,1,tzinfo=TZ)))
    item=service.snapshot('2026-10-12')['items'][0]
    assert item['quality']=='gap' and not item['events']
