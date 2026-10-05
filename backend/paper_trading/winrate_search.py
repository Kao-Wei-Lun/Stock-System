"""Bounded, retrospective research. No database, bot management or order API."""
from __future__ import annotations

from paper_trading.strategy_engine import StrategyConfig

POLICY_VERSION = "minute-winrate-grid-v1"
TRAIN_MIN_TRADES = 60
VALIDATION_MIN_TRADES = 20
SHORTLIST_SIZE = 6


def candidate_grid() -> list[dict]:
    candidates = []
    for family in ("tmf_auto_kd_psar_5m", "tmf_pullback_breakout", "tmf_psar_flip"):
        for shorts in (False, True):
            for stop, target in ((1.0, 1.0), (1.0, 1.5), (1.5, 1.0), (2.0, 1.0)):
                config = StrategyConfig.from_dict({
                    "strategy_type": family,
                    "indicator_entry_timeframe_minutes": 5,
                    "indicator_trend_timeframe_minutes": 5,
                    "indicator_longs_enabled": True,
                    "indicator_shorts_enabled": shorts,
                    "indicator_atr_stop_mult": stop,
                    "indicator_atr_target_mult": target,
                })
                candidates.append({"candidate_id": f"{family}_{'both' if shorts else 'long'}_s{stop:g}_t{target:g}",
                                   "strategy_config": config.to_dict()})
    return candidates


def ranked(rows: list[dict], minimum_trades: int = 0) -> list[dict]:
    # Rank net winning trades, including losses/zero trades in the denominator.
    # Profitability is intentionally NOT an eligibility rule for the hit-rate table.
    eligible = [r for r in rows if r["assessment"]["sample_size"] >= minimum_trades
                and r["assessment"]["win_rate_pct"] is not None]
    return sorted(eligible, key=lambda r: (
        -r["assessment"]["win_rate_pct"], -r["assessment"]["sample_size"],
        -r["assessment"]["expectancy_net"], r["assessment"]["max_drawdown_pct"], r["candidate_id"]))


def balanced_eligible(row: dict) -> bool:
    a = row["assessment"]
    # No losing trades is not an infinite, reliable profit factor.
    return (a["expectancy_net"] is not None and a["expectancy_net"] > 0
            and a["profit_factor"] is not None and a["profit_factor"] >= 1.1
            and a["max_drawdown_pct"] < 6)


def select_candidates(training: list[dict], validation: list[dict]) -> dict:
    shortlist = ranked(training, TRAIN_MIN_TRADES)[:SHORTLIST_SIZE]
    ids = {r["candidate_id"] for r in shortlist}
    if len({r["candidate_id"] for r in validation}) != len(validation):
        raise ValueError("Duplicate selection results")
    if {r["candidate_id"] for r in validation} != ids:
        raise ValueError("Selection must contain exactly the frozen training shortlist")
    eligible = ranked(validation, VALIDATION_MIN_TRADES)
    train_by_id = {r["candidate_id"]: r for r in shortlist}
    balanced = [r for r in eligible if balanced_eligible(r) and balanced_eligible(train_by_id[r["candidate_id"]])]
    return {"policy_version": POLICY_VERSION, "shortlist": sorted(ids),
            "highest_winrate_id": eligible[0]["candidate_id"] if eligible else None,
            "balanced_id": balanced[0]["candidate_id"] if balanced else None,
            "selection_ranking": [r["candidate_id"] for r in eligible],
            "selection_reason": "最高成本後勝率；訓練至少60筆、選擇至少20筆；虧損不從勝率榜排除",
            "auto_activation": False, "historical_test_previously_seen": True}


def run_search(evaluate_phase, persist) -> dict:
    """Injected evaluator enables testing boundaries without fast/approximate fills.

    A phase is completed and saved before the next phase is constructed. Selection
    accepts only train/validation results; historical-test outcomes cannot rank it.
    """
    grid = candidate_grid()
    training = evaluate_phase("train", grid, "base")
    persist("training", training)
    train_ranking = ranked(training)
    shortlist = ranked(training, TRAIN_MIN_TRADES)[:SHORTLIST_SIZE]
    by_id = {c["candidate_id"]: c for c in grid}
    validation = evaluate_phase("validation", [by_id[r["candidate_id"]] for r in shortlist], "base")
    persist("validation", validation)
    selection = select_candidates(training, validation)
    selected_ids = sorted({value for key, value in selection.items()
                           if key in ("highest_winrate_id", "balanced_id") and value is not None})
    selected = [by_id[cid] for cid in selected_ids]
    selection["selected_configurations"] = selected
    persist("selection", selection)  # Must precede all final historical tests.
    historical = evaluate_phase("holdout", selected, "base")
    persist("historical_test", historical)
    stress = {}
    for segment in ("train", "validation", "holdout"):
        stress[segment] = evaluate_phase(segment, selected, "double_slippage")
        persist(f"stress_{segment}", stress[segment])
    result = {"policy_version": POLICY_VERSION, "selection": selection,
              "training_ranking": [r["candidate_id"] for r in train_ranking],
              "training": training, "validation": validation,
              "historical_test": historical, "stress": stress,
              "warning": "有限網格的歷史研究；最後區間曾被檢視，非全新樣本外資料。不得自動啟用交易。"}
    persist("results", result)
    return result
