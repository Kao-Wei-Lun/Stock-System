from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from paper_trading.cost_model import CostModel, OrderSide, SessionType, TMF_SPEC
from paper_trading.indicator_combo_strategy import IndicatorComboStrategyEngine
from paper_trading.simulation_broker import Bar
from paper_trading.strategy_engine import SignalAction, StrategyConfig


def bar(price=30000, offset=0):
    return Bar(time=datetime(2026, 4, 24, 10, 0) + timedelta(minutes=offset),
               open=price, high=price+1, low=price-1, close=price, volume=100, symbol="TMF")


def engine(**settings):
    result = IndicatorComboStrategyEngine(StrategyConfig.from_dict({"strategy_type": "tmf_pullback_breakout", **settings}))
    result._entry_snapshot = {"atr14": 20, "ema20": 30000}
    result._last_tx_time = bar().time
    return result


def test_disabled_gates_preserve_legacy_entry_even_without_direction_timestamp():
    strategy = engine()
    strategy._last_tx_time = None
    assert strategy._entry_gates_pass(bar(), SessionType.DAY)
    assert not strategy.filter_counts


def test_cost_boundary_uses_target_not_stop_and_current_run_slippage():
    strategy = engine(indicator_min_target_cost_ratio=2, indicator_atr_target_mult=1,
                      indicator_atr_stop_mult=100)
    cost = strategy.cost_model.total_estimated_cost(1, SessionType.DAY, TMF_SPEC, bar().close)
    strategy._entry_snapshot["atr14"] = 2 * cost / TMF_SPEC.point_value
    assert strategy._entry_gates_pass(bar(), SessionType.DAY)
    assert not strategy._entry_gates_pass(bar(), SessionType.NIGHT)
    strategy.cost_model = replace(strategy.cost_model, slippage_ticks_day=2)
    assert not strategy._entry_gates_pass(bar(), SessionType.DAY)
    strategy.cost_model = CostModel()
    strategy._entry_snapshot["atr14"] -= .001
    assert not strategy._entry_gates_pass(bar(), SessionType.DAY)
    assert strategy.filter_counts["target_cost_ratio"] == 3


@pytest.mark.parametrize("seconds,allowed", [(0, True), (60, True), (61, False), (-1, False)])
def test_stale_or_future_direction_cannot_open(seconds, allowed):
    strategy = engine(indicator_max_tx_age_seconds=60)
    strategy._last_tx_time = bar().time - timedelta(seconds=seconds)
    assert strategy._entry_gates_pass(bar(), SessionType.DAY) is allowed


def test_regime_requires_completed_history_and_rejects_chop():
    strategy = engine(indicator_min_trend_efficiency=.3)
    assert not strategy._entry_gates_pass(bar(), SessionType.DAY)
    strategy._trend_bars = [bar(30000 + (i % 2), i) for i in range(21)]
    assert not strategy._entry_gates_pass(bar(), SessionType.DAY)
    strategy._trend_bars = [bar(30000+i, i) for i in range(21)]
    assert strategy._entry_gates_pass(bar(), SessionType.DAY)
    strategy._trend_bars = [bar(30000, i) for i in range(21)]
    assert not strategy._entry_gates_pass(bar(), SessionType.DAY)


def test_chase_boundary():
    strategy = engine(indicator_max_chase_atr=1.5)
    strategy._entry_snapshot = {"atr14": 10, "ema20": 29985}
    assert strategy._entry_gates_pass(bar(), SessionType.DAY)
    strategy._entry_snapshot["ema20"] -= .001
    assert not strategy._entry_gates_pass(bar(), SessionType.DAY)


@pytest.mark.parametrize("value", [-1, float("inf"), float("nan")])
def test_invalid_gate_values_fail_closed(value):
    with pytest.raises(ValueError):
        engine(indicator_min_target_cost_ratio=value)
    with pytest.raises(ValueError):
        engine(indicator_min_trend_efficiency=1.01)


def test_entry_filters_never_block_position_exit(monkeypatch):
    strategy = engine(indicator_min_target_cost_ratio=1000, indicator_max_tx_age_seconds=60)
    strategy._last_tx_time = None
    strategy.set_position_info(30000, OrderSide.BUY)
    monkeypatch.setattr(strategy, "_append_entry_bar", lambda b: None)
    signal = strategy.update_tmf_bar(bar(29000), SessionType.DAY, has_position=True,
                                    position_side=OrderSide.BUY, position_entry_price=30000, position_qty=1)
    assert signal.action == SignalAction.CLOSE_LONG
    assert not strategy.filter_counts


def test_cost_filter_blocks_real_entry_trigger_without_changing_disabled_preset():
    from paper_trading.strategy_engine import SignalDirection
    plain, filtered = engine(), engine(indicator_min_target_cost_ratio=10000)
    for strategy in (plain, filtered):
        strategy._trend_snapshot = {"close": 200, "ema20": 190, "ema60": 180, "ema20_slope3": 5, "hist": 1}
        strategy._current_direction = SignalDirection.LONG
    prices = [100 + i * .5 for i in range(70)] + [132, 130, 131, 134, 137, 140]
    plain_signals = []
    for i, price in enumerate(prices):
        candle = bar(price, i)
        if i == len(prices) - 3:
            candle.low = price - 6
        signal = plain.update_tmf_bar(candle, SessionType.DAY)
        if signal:
            plain_signals.append(signal)
        assert filtered.update_tmf_bar(candle, SessionType.DAY) is None
    assert plain_signals and filtered.filter_counts["target_cost_ratio"] > 0


def test_bot_and_replay_inject_the_actual_cost_model(monkeypatch):
    from paper_trading.bot_runner import PaperTradingBot
    from paper_trading.replay_engine import ReplayEngine
    config = StrategyConfig.from_dict({"strategy_type": "tmf_pullback_breakout", "indicator_min_target_cost_ratio": 3})
    cost = CostModel(slippage_ticks_day=5)
    bot = PaperTradingBot(bot_id=99999, strategy_config=config, cost_model=cost)
    assert bot.strategy.cost_model is bot.cost_model
    assert bot.strategy.product is bot.product
    seen = []
    def factory(cfg, injected_cost, product):
        seen.append((injected_cost, product))
        return IndicatorComboStrategyEngine(cfg, injected_cost, product)
    monkeypatch.setattr("paper_trading.indicator_combo_strategy.IndicatorComboStrategyEngine", factory)
    raw = dict(time=bar().time.isoformat(), open=30000, high=30001, low=29999, close=30000, volume=100)
    assert not ReplayEngine(strategy_config=config, cost_model=cost).run([raw], [raw]).error
    assert seen == [(cost, TMF_SPEC)]
