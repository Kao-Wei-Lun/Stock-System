import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from history_diagnostics import failure_details, history_context, safe_context, sanitize_event
from fubon_history_pool import StockCandleBudget, FubonHistoryPool
from fubon_provider import FubonSDKManager
from history_quota_monitor import HistoryQuotaMonitor


@pytest.mark.parametrize('error,category,status', [
    (RuntimeError('Status: 404 SECRET'), 'not_found', 404),
    (RuntimeError('{"statusCode":401,"token":"SECRET"}'), 'authentication', 401),
    (RuntimeError('HTTP 429 SECRET'), 'rate_limited', 429),
    (RuntimeError('Status: 403'), 'permission', 403),
    (RuntimeError('Status: 400'), 'invalid_request', 400),
    (RuntimeError('Status: 503'), 'server_error', 503),
    (TimeoutError(), 'timeout', None),
    (ConnectionError('SECRET'), 'network', None),
    (RuntimeError('some private error SECRET'), 'unknown', None),
])
def test_error_details_are_safe_enums(error, category, status):
    assert failure_details(error) == {'error_category': category, 'http_status': status}
    assert 'SECRET' not in json.dumps(failure_details(error))


def test_nested_response_status_and_context_restore():
    error=RuntimeError('SECRET');error.response=SimpleNamespace(status_code=429)
    assert failure_details(error)['error_category']=='rate_limited'
    original=safe_context()
    with history_context(caller='daily_gap_sync',symbol='2330',parameters={'secret':'SECRET'}):
        first=safe_context()
        assert first['caller']=='daily_gap_sync' and len(first['request_id'])==16
        with history_context(caller='untrusted SECRET'):
            assert safe_context()['caller']=='unspecified'
        assert safe_context()==first
    assert safe_context()==original and 'SECRET' not in json.dumps(first)


def test_monitor_drops_unapproved_fields_and_keeps_404_as_failure(tmp_path):
    pool=FubonHistoryPool(lambda:{},StockCandleBudget())
    monitor=HistoryQuotaMonitor(pool,tmp_path/'history_quota')
    monitor.record({'account_id':4,'started':1,'elapsed_seconds':.1,'outcome':'error','factor':1,
                    'error_category':'not_found','http_status':404,'caller':'daily_gap_sync',
                    'operation':'stock historical candles','message':'SECRET','api_key':'SECRET',
                    'request_id':'SECRET','phase':'SECRET'})
    files=''.join(p.read_text(encoding='utf-8') for p in (tmp_path/'history_quota').glob('*'))
    assert 'SECRET' not in files
    assert monitor.last_failure
    assert monitor.status()['recent_failures'][0]['http_status']==404
    assert monitor.budget.factor==1


@pytest.mark.anyio
async def test_auth_recovery_attempts_share_anonymous_request_id(monkeypatch):
    manager=FubonSDKManager()
    events=[]
    manager.stock_candle_budget.observer=events.append
    async def ready(**kwargs):return True
    async def recover(*args,**kwargs):return True
    calls=[]
    def candles(**kwargs):
        calls.append(1)
        if len(calls)==1:raise RuntimeError('Status: 401 token=SECRET')
        return {'data':[]}
    monkeypatch.setattr(manager,'ensure_marketdata_ready',ready)
    monkeypatch.setattr(manager,'_recover_marketdata_session',recover)
    monkeypatch.setattr(manager,'get_rest_stock',lambda:SimpleNamespace(historical=SimpleNamespace(candles=candles)))
    with history_context(caller='daily_gap_sync'):
        await manager.fetch_stock_historical_candles('2330',timeframe='D')
    assert [e['error_category'] for e in events]==['authentication','none']
    assert events[0]['request_id']==events[1]['request_id']
    assert events[0]['caller']=='daily_gap_sync'
    assert 'SECRET' not in json.dumps(events)
