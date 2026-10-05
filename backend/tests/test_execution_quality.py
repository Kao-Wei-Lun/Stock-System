from datetime import datetime

import pytest

import backtest_engine
from paper_trading.cost_model import CostModel, OrderSide, TMF_SPEC, TX_SPEC
from paper_trading.simulation_broker import Bar, SimulationBroker
from paper_trading.paper_account import PaperAccount
from paper_trading.risk_engine import risk_day_key
from paper_trading.futures_risk_sizing import FuturesPositionSizingInput, calculate_futures_position_sizing


def test_notional_tax_and_explicit_legacy_model():
    cost = CostModel()
    assert cost.fee_per_side(20000, TMF_SPEC) == 26
    assert cost.fee_per_side(20000, TX_SPEC) == 102
    assert CostModel.from_dict({}).cost_model_version == "v2.0"
    assert CostModel.from_dict({"cost_model_version": "v1.0"}).fee_per_side(20000) == 22


@pytest.mark.parametrize("side,open_,high,low,expected", [
    (OrderSide.SELL, 90, 92, 88, 89), (OrderSide.BUY, 110, 112, 108, 111)])
def test_stop_gap_fills_at_open_plus_adverse_slippage(side, open_, high, low, expected):
    broker = SimulationBroker()
    broker.create_stop_order("TMF", side, 1, 100)
    fills = broker.process_bar(Bar(datetime(2026, 9, 1, 9), open_, high, low, open_, 10, "TMF"))
    assert fills[0].fill_price == expected


def test_stock_gap_stop_cannot_fill_above_bar_high():
    result = backtest_engine._evaluate_risk_exit({"entry_price": 100},
        {"open": 80, "high": 85, "low": 75, "close": 82}, .1, None, 0)
    assert result["price"] == 80


def test_entry_day_stop_and_no_retroactive_reentry(monkeypatch):
    rows = [{"date": str(i), "open": 100, "high": 101, "low": 80, "close": 100} for i in range(60)]
    monkeypatch.setattr(backtest_engine, "_filter_rows", lambda *args: rows)
    monkeypatch.setattr(backtest_engine, "_strategy_signal", lambda *args: "buy")
    result = backtest_engine.run_backtest(rows, {"strategy": "ma_cross", "capital": 100000, "stop_loss_pct": .1})
    assert result["trades"][0]["entry_date"] == result["trades"][0]["exit_date"] == "1"
    assert len(result["trades"]) == 59


def test_night_risk_window_and_mark_to_market_reset():
    assert risk_day_key(datetime(2026, 9, 1, 23, 59)) == risk_day_key(datetime(2026, 9, 2, 0, 1))
    assert risk_day_key(datetime(2026, 9, 2, 9)) == "2026-09-01"
    assert risk_day_key(datetime(2026, 9, 2, 15)) == "2026-09-02"
    account, broker = PaperAccount(), SimulationBroker()
    broker.create_market_order("TMF", OrderSide.BUY, 1)
    bar = Bar(datetime(2026, 9, 1, 16), 20000, 20010, 19990, 20000, 10, "TMF")
    account.on_fill(broker.process_bar(bar)[0])
    account.on_bar(20100)
    account.reset_daily()
    assert account.daily_total_pnl == 0
    account.on_bar(20090)
    state = account.get_account_state()
    assert state.daily_realized_pnl + state.daily_unrealized_pnl == -100


def test_costs_can_make_one_contract_unaffordable():
    result = calculate_futures_position_sizing(FuturesPositionSizingInput(
        futures_capital=100000, point_value=10, initial_margin=1000, stop_loss_points=100,
        single_trade_risk_pct=.01, total_position_risk_pct=1, estimated_cost_per_contract=60))
    assert result.suggested_contracts == 0
def test_new_runs_upgrade_stored_legacy_costs_without_rewriting_history():
    from paper_trading.cost_model import CostModel
    stored = {'cost_model_version': 'v1.0', 'broker_fee_per_side': 15, 'futures_tax_per_side': 0}
    model = CostModel.for_new_run(stored)
    assert model.cost_model_version == 'v2.0'
    assert model.fee_per_side(25000) == 22  # fee17 + notional tax5
    assert stored['cost_model_version'] == 'v1.0'
    assert CostModel.for_new_run(stored, {'cost_model_version': 'v1.0'}).fee_per_side(25000) == 17
