from test_market_breadth import fixture, NOW
from market_breadth import build_market_breadth
from market_coverage import build_coverage


def test_missing_fields_and_trial_remain_in_denominator_with_names():
    universe, snapshots = fixture()
    universe[0]['name'] = '台積電'
    snapshots['TSE']['data'][0].update(price=None, volume=0, change_pct=None)
    snapshots['TSE']['data'][1]['is_trial'] = True
    breadth = build_market_breadth(universe, snapshots, NOW)
    coverage = build_coverage({}, breadth, {}, NOW)
    market = coverage['markets'][0]
    assert market['expected_stocks'] == 2 and market['observable_quotes'] == 0
    assert market['received_stocks'] == 2
    rows = {r['ticker']:r for r in market['diagnostics']}
    assert rows['2330.TW']['name'] == '台積電'
    assert rows['2330.TW']['invalid_fields'] == ['price', 'change_pct']
    assert rows['2330.TW']['zero_volume_reported']
    assert not rows['2330.TW']['denominator_excluded']
    assert rows['2317.TW']['reason'] == 'trial'


def test_zero_volume_observable_is_not_strict_trading_evidence():
    universe, snapshots = fixture()
    snapshots['TSE']['data'][0]['volume'] = 0
    market = build_market_breadth(universe, snapshots, NOW)['markets'][0]
    assert market['observation_count'] == 2 and market['valid_count'] == 1
    assert market['diagnostics'][0]['reason'] is None
    assert market['diagnostics'][0]['strict_reason'] == 'invalid_quote'
