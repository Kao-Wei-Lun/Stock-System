from datetime import datetime, timedelta
import pytest
from paper_trading.regime_pullback_strategy import RegimePullbackStrategyEngine, efficiency_ratio
from paper_trading.cost_model import CostModel, OrderSide, SessionType
from paper_trading.simulation_broker import Bar
from paper_trading.strategy_engine import SignalAction, SignalDirection, StrategyConfig
from paper_trading.bot_runner import PaperTradingBot


def bar(time=None, close=1010, low=999, high=1012, volume=1000):
    return Bar(time=time or datetime(2026, 9, 1, 10, 4), open=1000, close=close,
               low=low, high=high, volume=volume, symbol='TMF')


def primed():
    strategy = RegimePullbackStrategyEngine()
    current = bar()
    strategy._last_tx_time = current.time
    strategy._current_direction = SignalDirection.LONG
    strategy._trend_bars = [bar(close=1000 + i) for i in range(22)]
    strategy._trend_snapshot = {'ready': True}
    strategy._entry_bars = [bar(close=1000, low=990, high=1007) for _ in range(20)] + [current]
    for item in strategy._entry_bars:
        for field in ('open', 'high', 'low', 'close'):
            setattr(item, field, getattr(item, field) + 49000)
    strategy._entry_snapshot = {'atr14': 30., 'ema20': 50000.}
    return strategy, current


def test_research_strategy_routes_to_dedicated_engine():
    bot = PaperTradingBot(1, strategy_config=StrategyConfig.from_dict({'strategy_type': 'tmf_regime_pullback_v1'}))
    assert isinstance(bot.strategy, RegimePullbackStrategyEngine)


def test_balanced_setup_requests_one_contract_and_limits_session_attempts():
    strategy, current = primed()
    for _ in range(3):
        signal = strategy._check_entry(current, SessionType.DAY)
        assert signal.action == SignalAction.BUY and signal.qty == 1
    assert strategy._check_entry(current, SessionType.DAY) is None
    assert strategy.filter_counts['session_signal_cap'] == 1


@pytest.mark.parametrize('condition', ['stale', 'range', 'cost', 'chase', 'volume', 'early'])
def test_research_filters_unfavorable_conditions(condition):
    strategy, current = primed()
    if condition == 'stale': strategy._last_tx_time -= timedelta(minutes=2)
    elif condition == 'range': strategy._trend_bars = [bar(close=1000 + i % 2) for i in range(22)]
    elif condition == 'cost': strategy.cost_model = CostModel(broker_fee_per_side=200)
    elif condition == 'chase': current.close = 50100
    elif condition == 'volume': current.volume = 10
    elif condition == 'early':
        current.time = datetime(2026, 9, 1, 8, 54)
        strategy._last_tx_time = current.time
    assert strategy._check_entry(current, SessionType.DAY) is None


def test_exit_protection_runs_on_one_minute_not_only_five_minute_close():
    strategy, current = primed()
    strategy._pending_atr = 20
    strategy.set_position_info(1000, OrderSide.BUY)
    # 10:01 is not the end of the 5m bucket and direction is stale.
    minute = bar(datetime(2026, 9, 1, 10, 1), low=960, high=1010)
    result = strategy.update_tmf_bar(minute, SessionType.DAY, has_position=True,
        position_side=OrderSide.BUY, position_entry_price=1000, position_qty=1)
    assert result.action == SignalAction.CLOSE_LONG
    assert 'stop_signal' in result.reason
    assert strategy.update_tmf_bar(minute, SessionType.DAY, has_position=True, position_side=OrderSide.BUY) is None


def test_exit_starts_time_based_cooldown():
    strategy, current = primed()
    strategy._last_entry_time = current.time
    strategy._pending_atr = 20
    strategy.set_position_info(1000, OrderSide.BUY)
    strategy.clear_position_info()
    assert strategy._check_entry(current, SessionType.DAY) is None
    assert strategy.filter_counts['cooldown'] == 1


def test_efficiency_ratio_uses_only_the_supplied_past_window():
    trending = [bar(close=1000 + i) for i in range(21)]
    assert efficiency_ratio(trending) == 1
    assert efficiency_ratio([bar(close=1000) for _ in range(21)]) == 0
    assert efficiency_ratio(trending[:10]) is None


def test_short_setup_is_symmetric_and_future_direction_data_is_rejected():
    strategy, current = primed()
    strategy._current_direction = SignalDirection.SHORT
    strategy._trend_bars = [bar(close=51000 - i) for i in range(22)]
    prior = strategy._entry_bars[-2]
    prior.high, prior.low = 50010, 49993
    current.close, current.high, current.low = 49990, 50001, 49988
    result = strategy._check_entry(current, SessionType.DAY)
    assert result.action == SignalAction.SELL
    strategy._last_tx_time = current.time + timedelta(minutes=1)
    assert strategy._check_entry(current, SessionType.DAY) is None


def test_partial_five_minute_bar_never_generates_entry():
    strategy, _ = primed()
    for minute in range(4):
        current = bar(datetime(2026, 9, 1, 10, minute))
        strategy._last_tx_time = current.time
        assert strategy.update_tmf_bar(current, SessionType.DAY) is None
