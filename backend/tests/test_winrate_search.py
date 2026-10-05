from copy import deepcopy
from datetime import date, timedelta
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from paper_trading.strategy_engine import StrategyConfig
from paper_trading.winrate_search import candidate_grid, ranked, run_search, select_candidates
from paper_trading.winrate_search import HIGH_FREQUENCY_POLICY, frequency_diagnostics
from paper_trading.winrate_search import COST_REGIME_POLICY


def row(cid, rate=60, n=100, expectancy=10, pf=1.2, dd=3):
    return {"candidate_id": cid, "assessment": {"sample_size": n, "win_rate_pct": rate,
            "expectancy_net": expectancy, "profit_factor": pf, "max_drawdown_pct": dd}}


def test_high_hit_rate_loss_is_reported_but_not_balanced():
    train = [row("losing", 90, expectancy=-10, pf=.5), row("positive", 60)]
    selection = select_candidates(train, train)
    assert selection["highest_winrate_id"] == "losing"
    assert selection["balanced_id"] == "positive"


def test_lucky_single_trade_and_zero_trades_do_not_qualify():
    rows = [row("one", 100, 1), row("enough", 60), row("none", None, 0, None, None)]
    assert ranked(rows)[0]["candidate_id"] == "one"
    assert ranked(rows, 60)[0]["candidate_id"] == "enough"
    selection = select_candidates(rows, [row("enough", 80, 19)])
    assert selection["highest_winrate_id"] is None


def test_balanced_requires_both_periods_and_strict_drawdown_limit():
    train = [row("a", expectancy=-1), row("b", dd=6), row("c", pf=None)]
    assert select_candidates(train, [row("a"), row("b"), row("c")])["balanced_id"] is None


def test_selection_refuses_extra_missing_or_duplicate_candidates():
    for validation in ([row("b")], [], [row("a"), row("a")]):
        with pytest.raises(ValueError):
            select_candidates([row("a")], validation)


def test_ranking_is_deterministic_regardless_of_worker_completion_order():
    rows = [row("b"), row("a"), row("more", n=101), row("pnl", expectancy=11)]
    assert ranked(rows) == ranked(list(reversed(rows)))
    assert [r["candidate_id"] for r in ranked(rows)] == ["more", "pnl", "a", "b"]


def test_grid_has_exactly_24_reproducible_distinct_configs():
    grid = candidate_grid()
    assert len(grid) == len({c["candidate_id"] for c in grid}) == 24
    assert len({json.dumps(c["strategy_config"], sort_keys=True) for c in grid}) == 24
    for candidate in grid:
        config = candidate["strategy_config"]
        assert StrategyConfig.from_dict(config).to_dict() == config
        assert config["indicator_entry_timeframe_minutes"] == 5
        assert config["indicator_trend_timeframe_minutes"] == 5


def test_final_period_cannot_change_frozen_selection():
    saved, calls = {}, []

    def persist(name, value):
        assert name not in saved
        saved[name] = deepcopy(value)

    def evaluate(segment, candidates, scenario):
        calls.append((segment, len(candidates), scenario))
        if segment == "holdout":
            assert "selection" in saved
        return [row(c["candidate_id"], rate=10 if segment == "holdout" else 60,
                    expectancy=-100 if segment == "holdout" else 10) for c in candidates]

    result = run_search(evaluate, persist)
    assert calls[:3] == [("train", 24, "base"), ("validation", 6, "base"), ("holdout", 1, "base")]
    assert calls[3:] == [(s, 1, "double_slippage") for s in ("train", "validation", "holdout")]
    assert result["selection"] == saved["selection"]
    assert result["selection"]["auto_activation"] is False
    assert result["historical_test"][0]["assessment"]["expectancy_net"] < 0


def test_no_qualified_candidate_does_not_force_a_winner():
    def evaluate(segment, candidates, scenario):
        return [row(c["candidate_id"], n=1) for c in candidates]
    result = run_search(evaluate, lambda *args: None)
    assert result["selection"]["highest_winrate_id"] is None
    assert result["historical_test"] == []


@pytest.fixture
def cli(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("search_cli", scripts / "search_futures_winrate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_worker_input_is_hash_checked_and_partitioned_without_future_bars(cli, tmp_path):
    bars = [{"time": (date(2026, 1, 1) + timedelta(days=i)).isoformat()} for i in range(100)]
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"tx_bars": bars, "product_bars": bars}), encoding="utf-8")
    parts = cli.chronological_partitions(bars)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    cli.initialize_worker(path, digest, parts)
    for segment in ("train", "validation", "holdout"):
        tx, product = cli._SEGMENTS[segment]
        assert {b["time"] for b in product} == set(parts[segment])
        assert tx == product
    with pytest.raises(ValueError, match="Data changed"):
        cli.initialize_worker(path, "wrong-hash", parts)


def test_results_cannot_overwrite_prior_trials(cli, tmp_path):
    path = tmp_path / "selection.json"
    cli.save_json(path, {"winner": "a"})
    with pytest.raises(FileExistsError):
        cli.save_json(path, {"winner": "b"})
    assert json.loads(path.read_text()) == {"winner": "a"}


def test_higher_frequency_grid_is_distinct_and_preserves_risk_controls():
    grid = candidate_grid(HIGH_FREQUENCY_POLICY)
    assert len(grid) == len({c["candidate_id"] for c in grid}) == 24
    assert {c["strategy_config"]["indicator_entry_timeframe_minutes"] for c in grid} == {1, 3}
    for candidate in grid:
        config = candidate["strategy_config"]
        assert StrategyConfig.from_dict(config).to_dict() == config
        assert config["indicator_shorts_enabled"] and config["indicator_longs_enabled"]
        assert config["indicator_cooldown_bars"] == 0
        assert config["indicator_min_hold_bars"] == 1
        assert config["indicator_atr_stop_mult"] > 0
        assert config["indicator_atr_target_mult"] in (.5, 1)
        assert config["indicator_trend_timeframe_minutes"] == 5


def test_frequency_gate_does_not_trade_away_required_number_of_opportunities():
    policy = HIGH_FREQUENCY_POLICY
    training = [row("too_few", rate=99, n=178), row("enough", rate=55, n=179)]
    rejected = select_candidates(training, [row("enough", rate=60, n=81)], policy)
    assert rejected["shortlist"] == ["enough"]
    assert rejected["highest_winrate_id"] is None
    accepted = select_candidates(training, [row("enough", rate=60, n=82, expectancy=-10)], policy)
    assert accepted["highest_winrate_id"] == "enough"
    assert accepted["balanced_id"] is None


def test_frequency_diagnostics_count_quiet_dates_and_separate_gross_from_net():
    bars = [{"time": f"2026-01-0{day}T10:00:00+08:00"} for day in (1, 1, 2, 3)]
    trades = [dict(entry_time="2026-01-01T23:59:00+08:00", exit_time="2026-01-02T00:02:00+08:00",
                   gross_pnl=20, net_pnl=-40, fee_total=60),
              dict(entry_time="2026-01-01T10:00:00+08:00", exit_time="2026-01-01T10:01:00+08:00",
                   gross_pnl=100, net_pnl=40, fee_total=60)]
    result = frequency_diagnostics(trades, bars)
    assert result["data_calendar_dates"] == 3 and result["active_entry_dates"] == 1
    assert result["trades_per_data_date"] == pytest.approx(2/3)
    assert result["gross_win_rate_pct"] == 100 and result["net_win_rate_pct"] == 50
    assert result["average_holding_minutes"] == 2
    assert result["fees_and_tax"] == 120
    assert frequency_diagnostics([], bars)["net_win_rate_pct"] is None


def test_frequency_pipeline_freezes_selection_before_last_period():
    saved = {}
    def evaluate(segment, candidates, scenario):
        if segment == "holdout":
            assert "selection" in saved
        return [row(c["candidate_id"], n=200 if segment == "train" else 100) for c in candidates]
    result = run_search(evaluate, lambda name, value: saved.update({name: deepcopy(value)}), HIGH_FREQUENCY_POLICY)
    assert result["policy_version"] == HIGH_FREQUENCY_POLICY.version
    assert len(result["training"]) == 24 and len(result["validation"]) == 6
    assert result["selection"] == saved["selection"]


def test_frequency_policy_rejects_different_data_before_creating_output(cli, tmp_path, monkeypatch):
    import sys
    bars = [{"time": (date(2026, 1, 1) + timedelta(days=i)).isoformat(),
             "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1} for i in range(100)]
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"tx_bars": bars, "product_bars": bars}))
    output = tmp_path / "experiment"
    monkeypatch.setattr(sys, "argv", ["search", str(path), "--policy", "higher-frequency", "--out-dir", str(output)])
    # pytest capture streams do not have TextIOWrapper.reconfigure.
    monkeypatch.setattr(sys, "stdout", type("Output", (), {"reconfigure": lambda *a, **kw: None})())
    with pytest.raises(ValueError, match="preregistered snapshot"):
        cli.main()
    assert not output.exists()


def test_cost_regime_grid_has_paired_controls_and_roundtrips():
    grid = candidate_grid(COST_REGIME_POLICY)
    assert len(grid) == len({c["candidate_id"] for c in grid}) == 12
    for anchor in {c["anchor_id"] for c in grid}:
        settings = [c["strategy_config"] for c in grid if c["anchor_id"] == anchor]
        assert {(c["indicator_min_target_cost_ratio"], c["indicator_min_trend_efficiency"]) for c in settings} == {
            (cost, regime) for cost in (0, 2, 3) for regime in (0, .3)}
    for c in grid:
        assert StrategyConfig.from_dict(c["strategy_config"]).to_dict() == c["strategy_config"]
        assert c["strategy_config"]["indicator_max_tx_age_seconds"] == 60


def test_ablations_evaluate_small_controls_but_cannot_select_them():
    saved, calls = {}, []
    def evaluate(segment, candidates, scenario):
        calls.append((segment, len(candidates), scenario))
        if segment == "holdout":
            assert "selection" in saved
        return [row(c["candidate_id"], n=59 if segment == "train" else 100) for c in candidates]
    result = run_search(evaluate, lambda name, value: saved.update({name: deepcopy(value)}), COST_REGIME_POLICY)
    assert calls[:2] == [("train", 12, "base"), ("validation", 12, "base")]
    assert result["selection"]["highest_winrate_id"] is None
    assert result["historical_test"] == []
