from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json
import pytest
from stock_bar_time import TZ
from stock_reference_evidence import StockReferenceEvidence
from opportunity_queue import save_json


def test_corporate_actions_are_dated_and_future_retrieval_is_not_visible(tmp_path):
    s=StockReferenceEvidence(tmp_path,None)
    record={'from':'2026-08-01','through':'2026-11-01','available_at':'2026-10-27T17:00:00+08:00','evidence_id':'e','payloads':{'dividends':{'data':[{'symbol':'2330','date':'2026-10-28'}]},'capital_changes':{'data':[]}}}
    save_json(s.folder/'corporate'/'2026-10-27.json',record)
    assert s.corporate_status('2330.TW','2026-09-01','2026-10-28','2026-10-27T16:00:00+08:00')=={}
    assert s.corporate_status('2330.TW','2026-09-01','2026-10-28','2026-10-27T18:00:00+08:00')['has_adjustment'] is True
    assert s.corporate_status('2317.TW','2026-09-01','2026-10-28','2026-10-27T18:00:00+08:00')['has_adjustment'] is False
    assert s.corporate_status('2317.TW','2026-09-01','2026-11-01','2026-10-31T08:00:00+08:00')['evidence_ref']=='e'
    assert s.corporate_status('2317.TW','2026-07-01','2026-10-28','2026-10-27T18:00:00+08:00')=={}


def test_session_limits_require_dated_normal_stock_and_point_in_time(tmp_path):
    s=StockReferenceEvidence(tmp_path,None)
    row={'securityType':'01','securityStatus':'NORMAL','boardLot':1000,'tradingCurrency':'TWD','isDisposition':False,'matchingInterval':0,'canDayTrade':True,'limitUpPrice':110,'limitDownPrice':90}
    record={'available_at':'2026-10-27T09:01:00+08:00','evidence_id':'e','payload':row}
    save_json(s.folder/'sessions'/'2026-10-27'/'2330.TW.json',record)
    assert s.limits('2330.TW','2026-10-27','2026-10-27T09:00:00+08:00')=={}
    assert s.limits('2330.TW','2026-10-27','2026-10-27T09:20:00+08:00')['verified']
    record['payload']['isDisposition']=True;save_json(s.folder/'sessions'/'2026-10-27'/'2330.TW.json',record)
    assert not s.limits('2330.TW','2026-10-27','2026-10-27T09:20:00+08:00')['verified']


@pytest.mark.anyio
async def test_daily_reference_fetches_are_bounded_and_failure_is_not_no_actions(tmp_path):
    p=SimpleNamespace(fetch_stock_research_reference=AsyncMock(return_value={'data':[]}))
    s=StockReferenceEvidence(tmp_path,p);now=datetime(2026,10,27,17,tzinfo=TZ)
    await s.corporate(now);await s.corporate(now)
    assert p.fetch_stock_research_reference.await_count==2
    p.fetch_stock_research_reference.side_effect=RuntimeError('private-text')
    await s.corporate(datetime(2026,10,28,17,tzinfo=TZ))
    assert not (s.folder/'corporate'/'2026-10-28.json').exists()
    assert 'private-text' not in (s.folder/'status.json').read_text()


def test_standard_cost_is_dated_and_discloses_assumptions():
    from stock_research_runs import StockResearchService
    from stock_execution_research import checked_cost
    from pathlib import Path
    values=json.loads((Path(__file__).parents[1]/'research_costs'/'stock_standard_2026.json').read_text(encoding='utf-8'))['versions']
    cost=next(iter(values.values()));assert checked_cost(cost,'2026-10-27')['lot_shares']==1000
    assert '未套個人折扣' in cost['assumptions']
    with pytest.raises(ValueError):checked_cost(cost,'2027-01-01')
