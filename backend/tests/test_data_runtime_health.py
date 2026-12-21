from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from data_runtime_health import feed_checks, scheduler_data_health
from operational_incidents import OperationalIncidentService, read_incidents
from stock_bar_time import TZ


AT = datetime(2026, 12, 18, 10, tzinfo=TZ)


def evidence(at, rejected=False, pressure=True):
    stamp = at.isoformat()
    validation = {'as_of': stamp, 'accepted': ['TSE','OTC'], 'rejections': {}}
    if rejected:
        validation.update(accepted=[], rejections={
            m: {'reason': 'future_snapshot', 'source_minus_local_seconds': 4} for m in ('TSE','OTC')
        })
    recent = {'as_of': stamp, 'desired': 20, 'available': {'1': 3, '5': 2}, 'empty_since': {}}
    if not pressure:
        recent.update(available={'1': 0, '5': 0}, empty_since={
            w: (at - timedelta(minutes=8)).isoformat() for w in ('1', '5')
        })
    return {'jobs': {
        'opportunity-market': {'details': {'snapshot_validation': validation}},
        'stock-flow-maintenance': {'details': {'pressure': recent}},
    }}


def test_feed_checks_distinguish_clock_rejection_silence_and_warmup():
    summary = evidence(AT, rejected=True, pressure=False)
    checks = feed_checks(summary, AT)
    assert '4.00 秒' in checks['market_snapshot']['label']
    assert checks['buy_sell_pressure']['status'] == 'warning'
    pressure = summary['jobs']['stock-flow-maintenance']['details']['pressure']
    pressure['empty_since'] = {w: AT.isoformat() for w in ('1', '5')}
    assert 'buy_sell_pressure' not in feed_checks(summary, AT)
    assert '超過 3 分鐘' in feed_checks(summary, AT + timedelta(minutes=4))['market_snapshot']['label']
    assert not feed_checks(summary, AT.replace(hour=14))
    assert not feed_checks(summary, AT + timedelta(days=1))


@pytest.mark.anyio
async def test_feed_incidents_need_two_distinct_samples_and_verified_recovery(tmp_path):
    path = tmp_path / 'incidents.json'
    monitor = OperationalIncidentService(path, AsyncMock())
    failed = evidence(AT, rejected=True, pressure=False)
    await monitor.observe(failed, None, now=AT)
    await monitor.observe(failed, None, now=AT + timedelta(seconds=30))
    assert not read_incidents(path, now=AT)['active']
    later = AT + timedelta(minutes=1)
    await monitor.observe(evidence(later, rejected=True, pressure=False), None, now=later)
    assert len(read_incidents(path, now=later)['active']) == 2
    for minute in (2, 3):
        later = AT + timedelta(minutes=minute)
        await monitor.observe(evidence(later), None, now=later)
    assert not read_incidents(path, now=later)['active']
    assert len(read_incidents(path, now=later)['recent']) == 2


def test_alive_tasks_do_not_hide_collection_failure():
    summary={'active_count':28,'failed_count':0,'jobs':{
        'opportunity-market':{'details':{'market':{'status':'partial','source_errors':[{'component':'TSE'}]}}},
        'stock-flow-maintenance':{'details':{'subscriptions':{'desired_tickers':['2330.TW'],'ready':False}}}}}
    assert scheduler_data_health(summary)['status']=='partial'
    assert len(scheduler_data_health(summary)['warnings'])==2
    assert not scheduler_data_health({'jobs':{}})['warnings']


def test_partial_quality_is_not_reported_as_a_connection_failure():
    result=scheduler_data_health({'jobs':{'opportunity-market':{'details':{'market':{'status':'partial','source_errors':[]}}}}})
    assert result['warnings']==[] and result['notes']
