import copy
from datetime import datetime

import pytest

from market_breadth import build_market_breadth

NOW = datetime.fromisoformat('2026-10-12T10:00:00+08:00')


def fixture():
    universe, snapshots = [], {}
    for market, symbols, suffix in [('TSE', ['2330', '2317'], '.TW'), ('OTC', ['5483'], '.TWO')]:
        rows = []
        for index, symbol in enumerate(symbols):
            identity = dict(ticker=symbol + suffix, symbol=symbol, market=market, name=symbol, sector='電子')
            universe.append(dict(**identity, security_type='EQUITY', is_active=1, is_etf=0, latest_snapshot_date='2026-10-08'))
            rows.append(dict(**identity, type='EQUITY', price=100, volume=10, change_pct=1 if index == 0 else -1,
                             quote_timestamp='2026-10-12T01:59:00+00:00'))
        snapshots[market] = dict(market=market, date='2026-10-12', time='100000', data=rows)
    return universe, snapshots


def test_denominators_market_sector_and_identical_dedup():
    u, s = fixture()
    u.append(copy.deepcopy(u[0]))
    s['TSE']['data'].append(copy.deepcopy(s['TSE']['data'][0]))
    r = build_market_breadth(u, s, NOW)
    assert r['status'] == 'available'
    assert (r['up'], r['down'], r['unchanged'], r['universe_count']) == (2, 1, 0, 3)
    assert r['observed_up_pct'] == 66.67 and r['coverage_pct'] == 100
    assert r['sectors'][0]['valid_count'] == 3
    assert r['markets'][0]['universe_dates'] == ['2026-10-08']


@pytest.mark.parametrize('updates', [dict(symbol='0050', is_etf=1), dict(symbol='006208'),
    dict(symbol='IX0001', security_type='INDEX'), dict(symbol='1234', sector='REIT'),
    dict(symbol='1234', name='測試基金'), dict(symbol='1234', name='測試特別股'),
    dict(symbol='9103', sector='存託憑證'),
    dict(symbol='1234', security_type='UNKNOWN'), dict(symbol='1234', is_active=0)])
def test_instrument_filters(updates):
    u, s = fixture()
    extra = {**u[0], **updates}
    extra['ticker'] = extra['symbol'] + '.TW'
    u.append(extra)
    r = build_market_breadth(u, s, NOW)
    assert r['universe_count'] == 3


@pytest.mark.parametrize('updates,reason', [
    ({'change_pct': None}, 'invalid_quote'), ({'change_pct': float('nan')}, 'invalid_quote'),
    ({'change_pct': float('inf')}, 'invalid_quote'), ({'volume': 0}, 'invalid_quote'),
    ({'price': -1}, 'invalid_quote'), ({'quote_timestamp': None}, 'invalid_timestamp'),
    ({'quote_timestamp': '2026-10-12T09:59:00'}, 'invalid_timestamp'),
    ({'quote_timestamp': '2026-10-08T13:30:00+08:00'}, 'quote_session'),
    ({'quote_timestamp': '2026-10-12T08:59:00+08:00'}, 'quote_session'),
    ({'quote_timestamp': '2026-10-12T10:00:01+08:00'}, 'future_quote'),
    ({'quote_timestamp': '2026-10-12T09:56:59+08:00'}, 'stale_quote'),
])
def test_bad_quotes_never_become_unchanged(updates, reason):
    u, s = fixture()
    s['TSE']['data'][0].update(updates)
    r = build_market_breadth(u, s, NOW)
    assert r['status'] == 'partial' and r['valid_count'] == 2 and r['unchanged'] == 0
    assert r['exclusions'] == [dict(code=reason, reason=r['exclusions'][0]['reason'], count=1)]


def test_only_explicit_zero_is_unchanged_and_boundary_freshness():
    u, s = fixture()
    s['TSE']['data'][0].update(change_pct=0, quote_timestamp='2026-10-12T09:57:00+08:00')
    r = build_market_breadth(u, s, NOW)
    assert r['unchanged'] == 1 and r['valid_count'] == 3


@pytest.mark.parametrize('mutation,reason', [
    ('missing', 'missing_quote'), ('conflicting_quote', 'duplicate_conflict'),
    ('conflicting_universe', 'universe_conflict'), ('old_universe', 'universe_stale'),
    ('future_universe', 'universe_stale')])
def test_incomplete_or_conflicting_data(mutation, reason):
    u, s = fixture()
    if mutation == 'missing': s['TSE']['data'].pop(0)
    if mutation == 'conflicting_quote': s['TSE']['data'].append({**s['TSE']['data'][0], 'change_pct': -10})
    if mutation == 'conflicting_universe': u.append({**u[0], 'sector': '另一產業'})
    if mutation == 'old_universe': u[0]['latest_snapshot_date'] = '2026-10-07'
    if mutation == 'future_universe': u[0]['latest_snapshot_date'] = '2026-10-13'
    r = build_market_breadth(u, s, NOW)
    assert r['valid_count'] == 2 and r['coverage_pct'] == 66.67
    assert r['exclusions'][0]['code'] == reason


def test_unknown_stock_and_missing_market_cannot_claim_full_coverage():
    u, s = fixture()
    s['TSE']['data'].append({**s['TSE']['data'][0], 'symbol': '1234', 'ticker': '1234.TW'})
    r = build_market_breadth(u, s, NOW)
    assert r['status'] == 'partial' and r['markets'][0]['unregistered_stock_count'] == 1
    r = build_market_breadth(u[:2], s, NOW)
    assert r['coverage_pct'] is None and r['status'] == 'partial'
    r = build_market_breadth(u, {'TSE': s['TSE']}, NOW)
    assert r['coverage_pct'] == 66.67 and r['markets'][1]['status'] == 'unavailable'


def test_snapshot_cross_date_wrong_market_and_empty_universe():
    u, s = fixture()
    s['TSE']['date'] = '2026-10-08'
    s['OTC']['market'] = 'TSE'
    r = build_market_breadth(u, s, NOW)
    assert r['status'] == 'unavailable' and r['observed_up_pct'] is None
    assert {v['code'] for v in r['exclusions']} == {'snapshot_date', 'snapshot_market'}
    r = build_market_breadth(None, s, NOW)
    assert r['coverage_pct'] is None


def test_close_reference_holiday_and_no_mutation():
    u, s = fixture()
    for payload in s.values():
        for row in payload['data']: row['quote_timestamp'] = '2026-10-12T13:30:00+08:00'
    before = copy.deepcopy((u, s))
    r = build_market_breadth(u, s, datetime.fromisoformat('2026-10-12T13:35:00+08:00'))
    assert r['status'] == 'available'
    for moment in ['2026-10-12T08:59:00+08:00', '2026-10-09T10:00:00+08:00', '2027-01-04T10:00:00+08:00']:
        r = build_market_breadth(u, s, datetime.fromisoformat(moment))
        assert r['valid_count'] == 0
    assert before == (u, s)
