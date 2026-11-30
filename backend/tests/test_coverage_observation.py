from copy import deepcopy
from datetime import timedelta
import json

import pytest

from market_breadth import build_market_breadth
from market_coverage import build_coverage, save_coverage, VERSION, LEGACY_VERSION
from coverage_audit import audit_coverage
from test_market_breadth import fixture, NOW
from test_coverage_audit import write_day, START


def test_quiet_quotes_are_observed_without_promoting_trading_context():
    universe, snapshots = fixture()
    snapshots['TSE']['data'][0]['quote_timestamp'] = (NOW-timedelta(minutes=10)).isoformat()
    snapshots['TSE']['data'][1]['volume'] = 0
    breadth = build_market_breadth(universe, snapshots, NOW)
    market = breadth['markets'][0]
    assert market['valid_count'] == 0
    assert market['observation_count'] == 2
    assert market['observation_counts'] == {'older_quote': 1, 'zero_volume': 1}
    value = build_coverage({}, breadth, {}, NOW)['markets'][0]
    assert value['quote_coverage_pct'] == 0
    assert value['received_coverage_pct'] == value['observation_coverage_pct'] == 100


@pytest.mark.parametrize('update,reason', [
    ({'is_trial': True}, 'trial'), ({'volume': -1}, 'invalid_quote'),
    ({'price': None, 'volume': 0}, 'invalid_quote'),
    ({'change_pct': float('nan')}, 'invalid_quote'),
    ({'quote_timestamp': None}, 'invalid_timestamp'),
    ({'quote_timestamp': '2026-10-08T13:30:00+08:00'}, 'quote_session'),
    ({'quote_timestamp': '2026-10-12T10:00:01+08:00'}, 'future_quote'),
    ({'type': 'INDEX'}, 'invalid_quote'),
])
def test_bad_records_do_not_become_observable(update, reason):
    universe, snapshots = fixture()
    snapshots['TSE']['data'][0].update(update)
    result = build_market_breadth(universe, snapshots, NOW)['markets'][0]
    assert result['observation_count'] == 1
    assert result['observation_exclusions'] == {reason: 1}


@pytest.mark.parametrize('fields,expected', [
    ({'price': None, 'volume': 0, 'trade_value': 0}, 'zero_trade_reported'),
    ({'price': None, 'volume': 0, 'trade_value': 1}, 'invalid_quote'),
    ({'price': None, 'volume': 0, 'trade_value': 0, 'quote_timestamp': None}, 'invalid_quote'),
    ({'price': None, 'volume': 0, 'trade_value': 0, 'is_trial': True}, 'trial'),
])
def test_zero_trade_without_price_is_diagnostic_only(fields, expected):
    universe, snapshots = fixture()
    snapshots['TSE']['data'][0].update(fields)
    market = build_market_breadth(universe, snapshots, NOW)['markets'][0]
    assert market['observation_exclusions'] == {expected: 1}
    assert market['universe_count'] == 2 and market['observation_count'] == 1


@pytest.mark.parametrize('clock', ['095659', '100001', None])
def test_stale_future_or_missing_snapshot_cannot_validate_quiet_stocks(clock):
    universe, snapshots = fixture()
    snapshots['TSE']['time'] = clock
    result = build_market_breadth(universe, snapshots, NOW)['markets'][0]
    assert result['observation_count'] == 0
    assert result['observation_exclusions'] == {'snapshot_stale': 2}


def test_duplicate_conflict_and_invalid_roster_still_rejected():
    universe, snapshots = fixture()
    snapshots['TSE']['data'].append({**snapshots['TSE']['data'][0], 'price': 120})
    universe[1]['latest_snapshot_date'] = '2026-10-01'
    result = build_market_breadth(universe, snapshots, NOW)['markets'][0]
    assert result['observation_count'] == 0
    assert result['observation_exclusions'] == {'duplicate_conflict': 1, 'universe_stale': 1}


def test_v2_audit_reports_new_metric_and_legacy_quality_separately(tmp_path):
    def mutate(value, i):
        value['version'] = VERSION
        for market in value['markets']:
            market.update(observation_coverage_pct=99, quote_coverage_pct=60)
    write_day(tmp_path, mutate=mutate)
    result = audit_coverage(tmp_path, '2026-10-21', START.replace(hour=14))
    assert result['status'] == 'passed'
    assert result['valid_samples'] == 250
    assert result['recent_quote_qualified_samples'] == 0
    assert result['sample_versions'] == {VERSION: 250}
    path = tmp_path/'market_coverage'/'2026-10-21'/'1000.json'
    value = json.loads(path.read_text()); value['version'] = LEGACY_VERSION
    path.write_text(json.dumps(value))
    result = audit_coverage(tmp_path, '2026-10-21', START.replace(hour=14))
    assert result['status'] == 'failed' and result['mixed_versions']


def test_v2_missing_new_metric_or_source_errors_cannot_pass(tmp_path):
    def mutate(value, i):
        value['version'] = VERSION
        value['source_errors'] = [{'component': 'OTC', 'error_type': 'TimeoutError'}]
    write_day(tmp_path, mutate=mutate)
    result = audit_coverage(tmp_path, '2026-10-21', START.replace(hour=14))
    assert result['status'] == 'failed' and result['valid_samples'] == 0
    assert result['failure_sample_counts']['採樣來源或名冊檢查失敗'] == 250


def test_attempts_and_diagnostics_preserved_without_extra_minute_slots(tmp_path):
    universe, snapshots = fixture()
    breadth = build_market_breadth(universe, snapshots, NOW)
    breadth['collection'] = {'received_at': {'TSE': NOW.isoformat()}}
    breadth['source_errors'] = [{'component': 'OTC', 'error_type': 'TimeoutError'}]
    value = build_coverage({'source_errors': ['OTC']}, breadth, {}, NOW)
    save_coverage(tmp_path, value)
    value = deepcopy(value);value['as_of'] = (NOW+timedelta(seconds=1)).isoformat()
    save_coverage(tmp_path, value)
    folder = tmp_path/'market_coverage'/str(NOW.date())
    assert len(list(folder.glob('*.json'))) == 1
    assert len(list((folder/'attempts').glob('*.json'))) == 2
    assert value['flow_source_errors'] == ['OTC']
    assert value['source_errors'] == breadth['source_errors']
    assert value['collection'] == breadth['collection']
