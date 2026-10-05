from datetime import datetime, timedelta

import pytest

from paper_trading.opening_range_strategy import OpeningRangeRetestStrategyEngine, STRATEGY_TYPE
from paper_trading.strategy_engine import SignalAction, StrategyConfig
from paper_trading.simulation_broker import Bar
from paper_trading.cost_model import OrderSide, SessionType, CostModel
from paper_trading.replay_engine import ReplayEngine


def bar(minute, *, close=2000, high=2050, low=1950, night=False):
    start = datetime(2026, 10, 5, 15, 0) if night else datetime(2026, 10, 5, 8, 45)
    return Bar(time=start + timedelta(minutes=minute), open=close, high=high, low=low, close=close, volume=100, symbol='TMFJ6')


def prime(*, skip=None, short=False, night=False, cost=None):
    engine = OpeningRangeRetestStrategyEngine(cost_model=cost)
    for i in range(15):
        if i == skip:
            continue
        tx = bar(i, close=2000 + (-i if short else i), night=night)
        engine.update_tx_bar(tx)
        assert engine.update_tmf_bar(bar(i, night=night), SessionType.NIGHT if night else SessionType.DAY) is None
    return engine


def test_routes_replay_to_new_engine():
    engine = ReplayEngine(strategy_config=StrategyConfig.from_dict({'strategy_type': STRATEGY_TYPE}))
    assert isinstance(engine._make_strategy(), OpeningRangeRetestStrategyEngine)


@pytest.mark.parametrize('night', [False, True])
def test_requires_later_retest_and_requests_one_contract(night):
    engine = prime(night=night)
    session = SessionType.NIGHT if night else SessionType.DAY
    breakout = bar(15, close=2061, high=2065, low=2050, night=night)
    engine.update_tx_bar(breakout)
    assert engine.update_tmf_bar(breakout, session) is None
    retest = bar(16, close=2055, high=2060, low=2050, night=night)
    engine.update_tx_bar(retest)
    signal = engine.update_tmf_bar(retest, session)
    assert signal.action == SignalAction.BUY and signal.qty == 1
    assert engine.get_effective_stop_distances(retest, session, None).initial_stop == 30
    engine.set_position_info(2056, OrderSide.BUY)
    # Both target and stop hit: adverse stop signal wins; actual fill is next bar.
    exit_bar = bar(17, close=2040, low=2020, high=2200, night=night)
    signal = engine.update_tmf_bar(exit_bar, session, has_position=True, position_side=OrderSide.BUY, position_qty=1)
    assert signal.action == SignalAction.CLOSE_LONG and 'stop_signal' in signal.reason


@pytest.mark.parametrize('problem', ['missing_open', 'gap', 'future_tx', 'cost'])
def test_rejects_unreliable_entries(problem):
    engine = prime(skip=0 if problem == 'missing_open' else 8 if problem == 'gap' else None,
                   cost=CostModel(broker_fee_per_side=1000) if problem == 'cost' else None)
    breakout = bar(15, close=2061, high=2065, low=2050)
    engine.update_tx_bar(breakout)
    assert engine.update_tmf_bar(breakout, SessionType.DAY) is None
    retest = bar(16, close=2055, high=2060, low=2050)
    engine.update_tx_bar(bar(17) if problem == 'future_tx' else retest)
    assert engine.update_tmf_bar(retest, SessionType.DAY) is None


def test_short_rule_is_symmetric():
    engine = prime(short=True)
    breakout = bar(15, close=1939, low=1935, high=1950)
    engine.update_tx_bar(breakout)
    assert engine.update_tmf_bar(breakout, SessionType.DAY) is None
    retest = bar(16, close=1945, low=1940, high=1950)
    engine.update_tx_bar(retest)
    assert engine.update_tmf_bar(retest, SessionType.DAY).action == SignalAction.SELL


def test_capabilities_mark_strategy_replay_only(client):
    result = client.get('/api/paper-trading/research/strategies').json()
    assert STRATEGY_TYPE in result['replay_only']
