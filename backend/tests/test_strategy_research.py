from datetime import date, timedelta

import pytest

from paper_trading.research import assess_strategy, chronological_partitions, independent_experiment_summary
from paper_trading.paper_account import PaperAccount


def test_single_winner_does_not_qualify_strategy():
    result = assess_strategy([{"net_pnl": 1000}], cost_model_version="v2.0")
    assert result["status"] == "insufficient_evidence"
    assert result["profit_factor"] is None
    assert result["live_trading_authorized"] is False


def test_negative_expectancy_requires_review_even_if_most_trades_win():
    trades = [{"net_pnl": 10}] * 90 + [{"net_pnl": -100}] * 10
    result = assess_strategy(trades, cost_model_version="v2.0")
    assert result["status"] == "review_required"
    assert result["expectancy_net"] == -1


def test_chronological_partitions_have_gap_and_require_long_enough_data():
    with pytest.raises(ValueError):
        chronological_partitions([{"time": "2026-01-01"}])
    bars = [{"time": (date(2026, 1, 1) + timedelta(days=i)).isoformat()} for i in range(100)]
    parts = chronological_partitions(bars)
    assert max(parts["train"]) < min(parts["validation"]) < min(parts["holdout"])
    assert len(parts["train"]) == 60 and len(parts["validation"]) == 19 and len(parts["holdout"]) == 19


def test_independent_bots_do_not_fabricate_combined_portfolio_equity():
    states = [{"bot_id": i, "account": {"starting_equity": 250000, "equity": 250100}} for i in (1, 2)]
    result = independent_experiment_summary(states)
    assert result["portfolio_equity"] is None
    assert len(result["items"]) == 2


def test_max_drawdown_survives_recovery():
    account = PaperAccount(100000)
    account.cash = 90000
    account.on_bar(100)
    account.cash = 105000
    account.on_bar(100)
    assert account.current_drawdown_pct == 0
    assert account.max_drawdown_pct == .1


def test_research_runs_frozen_splits_with_cost_stress(monkeypatch):
    from types import SimpleNamespace
    from paper_trading.research import evaluate_chronological
    from paper_trading.cost_model import CostModel, TMF_SPEC
    from paper_trading.risk_engine import RiskConfig
    from paper_trading.strategy_engine import StrategyConfig
    calls = []
    class FakeReplay:
        def __init__(self, risk, strategy, cost, product):
            self.cost = cost
        def run(self, tx, bars):
            calls.append((bars, self.cost.slippage_ticks_day))
            return SimpleNamespace(error=None, summary={"research_assessment": {
                "status": "execution_unverified"}}, trades=[])
    monkeypatch.setattr('paper_trading.replay_engine.ReplayEngine', FakeReplay)
    bars = [{'time': (date(2026, 1, 1) + timedelta(days=i)).isoformat()} for i in range(100)]
    result = evaluate_chronological(bars, bars, risk_config=RiskConfig(),
        strategy_config=StrategyConfig(), cost_model=CostModel(), product=TMF_SPEC)
    assert len(calls) == 6
    assert calls[1][1] == calls[0][1] * 2
    assert calls[0][0][-1]['time'] < calls[2][0][0]['time']
    assert calls[2][0][-1]['time'] < calls[4][0][0]['time']
    assert result['segments']['holdout']['base']['assessment']['status'] == 'execution_unverified'


@pytest.mark.parametrize('bars', [[{'time': 'bad'}], [{'time': '2026-01-02'}, {'time': '2026-01-01'}]])
def test_research_rejects_invalid_or_out_of_order_dates(bars):
    with pytest.raises(ValueError):
        chronological_partitions(bars)
