from datetime import datetime
import json

import pytest

from portfolio_budget import StockRiskProfile, allocate_stock_budget, read_profile, save_profile

NOW = datetime.fromisoformat('2026-10-12T10:00:00+08:00')


def profile(**changes):
    return dict(as_of='2026-10-12', holdings_complete=True, cash=100000,
                total_risk_pct=2, trade_risk_pct=1, ticker_limit_pct=40, sector_limit_pct=50,
                buy_cost_pct=.2, sell_cost_pct=.5, lot_size=1, positions=[], **changes)


def plan(ticker='2330.TW', **changes):
    return {**dict(plan_id=ticker, ticker=ticker, signal_date='2026-10-08', quality='current',
        execution_status='triggered', last_bar_time='2026-10-12T09:59:00+08:00',
        max_entry_price=100, stop_price=95, sector='電子'), **changes}


def test_one_pool_reservations_never_double_spend_and_sector_cap_binds():
    result = allocate_stock_budget(profile(), [plan(), plan('2317.TW'), plan('5483.TWO')], NOW)
    rows = result['allocations']
    assert result['status'] == 'available'
    assert sum(r['reserved_cash'] for r in rows) <= 100000
    assert sum(r['reserved_risk'] for r in rows) <= 2000
    assert sum(r['quantity'] for r in rows) * 100 <= 50000
    assert result['remaining_cash'] == pytest.approx(100000 - sum(r['reserved_cash'] for r in rows))
    duplicate = allocate_stock_budget(profile(), [plan(), plan(plan_id='later')], NOW)
    assert duplicate['allocations'][1]['quantity'] == 0


def test_existing_positions_consume_equity_risk_and_block_additions():
    p = profile()
    p['positions'] = [dict(ticker='2330.TW', sector='電子',quantity=100, market_price=100,stop_price=90)]
    r = allocate_stock_budget(p, [plan(), plan('2317.TW')], NOW)
    assert r['equity'] == 110000 and r['existing_stop_risk'] == 1050
    assert next(x for x in r['allocations'] if x['ticker']=='2330.TW')['quantity'] == 0
    assert sum(x['reserved_risk'] for x in r['allocations']) <= 1150
    p['positions'][0]['stop_price'] = None
    assert allocate_stock_budget(p, [plan()], NOW)['status'] == 'unavailable'


@pytest.mark.parametrize('changes', [dict(as_of='2026-10-08'),dict(as_of='2026-10-13'),
    dict(holdings_complete=False),dict(cash=float('nan')),dict(total_risk_pct=-1)])
def test_unknown_invalid_and_stale_profiles_never_allocate(changes):
    assert allocate_stock_budget({**profile(), **changes}, [plan()], NOW)['allocations'] == []
    assert allocate_stock_budget(None, [plan()], NOW)['status'] == 'unavailable'


@pytest.mark.parametrize('changes', [dict(quality='gap'),dict(sector='未分類'),dict(stop_price=101),
    dict(last_bar_time='2026-10-12T09:50:00+08:00'),dict(last_bar_time='2026-10-13T09:59:00+08:00'),
    dict(last_bar_time='2026-10-12T09:59:00'),dict(execution_status='invalidated'),dict(ticker='0050.TW')])
def test_bad_plan_gets_no_budget(changes):
    result = allocate_stock_budget(profile(), [plan(**changes)], NOW)
    assert result['allocations'][0]['quantity'] == 0


def test_profile_roundtrip_and_api_has_no_implicit_defaults(client, tmp_path, monkeypatch):
    import routers.alerts as route
    log = tmp_path / 'log'
    monkeypatch.setattr(route.opportunity_service, 'log_dir', log)
    assert read_profile(log) is None
    assert client.put('/api/opportunities/risk-profile', json={}).status_code == 422
    assert client.put('/api/opportunities/risk-profile', json=profile()).status_code == 200
    assert client.get('/api/opportunities/risk-profile').json()['profile']['cash'] == 100000
    save_profile(log, StockRiskProfile.model_validate(profile()))
    assert read_profile(log)['holdings_complete'] is True


def test_revised_event_blocks_budget_before_persistence(tmp_path):
    from opportunity_tracking import persist_snapshot
    item = plan(events=[])
    old = {'events':[dict(event_id='old',plan_id=item['plan_id'],price=100)]}
    snapshot = persist_snapshot(tmp_path / 'log', [item], NOW, previous=old, risk_profile=profile())
    assert snapshot['items'][0]['quality'] == 'revised'
    assert snapshot['portfolio_budget']['allocations'][0]['quantity'] == 0


def test_sector_and_lot_limits_apply_across_separate_stocks():
    p = {**profile(), 'sector_limit_pct':1, 'total_risk_pct':100, 'trade_risk_pct':100}
    result = allocate_stock_budget(p, [plan(), plan('2317.TW')], NOW)
    assert sum(r['quantity'] for r in result['allocations']) == 10
    p['lot_size'] = 1000
    assert allocate_stock_budget(p, [plan()], NOW)['allocations'][0]['quantity'] == 0
