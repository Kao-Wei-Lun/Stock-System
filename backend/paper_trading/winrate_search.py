"""Bounded, retrospective research. No database, bot management or order API."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from paper_trading.strategy_engine import StrategyConfig

POLICY_VERSION = "minute-winrate-grid-v1"
TRAIN_MIN_TRADES = 60
VALIDATION_MIN_TRADES = 20
SHORTLIST_SIZE = 6


@dataclass(frozen=True)
class SearchPolicy:
    version: str = POLICY_VERSION
    train_min_trades: int = TRAIN_MIN_TRADES
    validation_min_trades: int = VALIDATION_MIN_TRADES
    shortlist_size: int = SHORTLIST_SIZE
    required_dataset_sha256: str | None = None
    evaluate_all_candidates: bool = False

    def to_dict(self):
        return asdict(self)


DEFAULT_POLICY = SearchPolicy()
# Counts are ceil(1.25 * previous frozen winner's 143 / 65 trades).
# This policy is bound to the SAME snapshot, not portable thresholds for new dates.
HIGH_FREQUENCY_POLICY = SearchPolicy("minute-frequency-grid-v1", 179, 82, 6,
    "15d2e7a99e91f28918c665523068c0a8d6bd82af524292256396b057f22035dc")
COST_REGIME_POLICY = SearchPolicy("minute-cost-regime-grid-v1", 60, 20, 12,
    HIGH_FREQUENCY_POLICY.required_dataset_sha256, True)


def candidate_grid(policy: SearchPolicy = DEFAULT_POLICY) -> list[dict]:
    if policy.version == COST_REGIME_POLICY.version:
        return cost_regime_grid()
    if policy.version == HIGH_FREQUENCY_POLICY.version:
        return frequency_grid()
    if policy.version != DEFAULT_POLICY.version:
        raise ValueError("Unknown research policy")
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


def frequency_grid() -> list[dict]:
    candidates = []
    for entry in ("kd_momentum", "pullback_breakout", "pullback_reclaim"):
        for minutes in (1, 3):
            for stop, target in ((1.0, .5), (1.0, 1.0), (2.0, .5), (2.0, 1.0)):
                config = StrategyConfig.from_dict({
                    "strategy_type": "tmf_pullback_breakout", "indicator_entry_type": entry,
                    "indicator_entry_timeframe_minutes": minutes, "indicator_trend_timeframe_minutes": 5,
                    "indicator_longs_enabled": True, "indicator_shorts_enabled": True,
                    "indicator_atr_stop_mult": stop, "indicator_atr_target_mult": target,
                    "indicator_cooldown_bars": 0, "indicator_min_hold_bars": 1,
                    "indicator_kd_long_max": 85, "indicator_kd_short_min": 15,
                    "indicator_trend_hist_min": 0, "indicator_entry_hist_min": 0,
                    "indicator_touch_atr_mult": .15, "indicator_require_psar_entry": False,
                    "indicator_trail_psar": True, "indicator_trail_after_bars": 1,
                })
                candidates.append({"candidate_id": f"hf_{entry}_{minutes}m_s{stop:g}_t{target:g}",
                                   "strategy_config": config.to_dict()})
    return candidates


def frequency_diagnostics(trades, bars) -> dict:
    """Use every data date, including dates with no trades or a risk halt.

    Gross P&L already includes adverse execution slippage. Gross hit rate excludes
    fees/tax and must not be shown as the net hit rate used by the search ranking.
    """
    dates = {str(b["time"])[:10] for b in bars}
    n = len(trades)
    holding = [(datetime.fromisoformat(t["exit_time"]) - datetime.fromisoformat(t["entry_time"])).total_seconds() / 60
               for t in trades]
    return {"data_calendar_dates": len(dates),
            "trades_per_data_date": n / len(dates) if dates else None,
            "active_entry_dates": len({t["entry_time"][:10] for t in trades}),
            "average_holding_minutes": sum(holding) / n if n else None,
            "gross_win_rate_pct": sum(t["gross_pnl"] > 0 for t in trades) / n * 100 if n else None,
            "net_win_rate_pct": sum(t["net_pnl"] > 0 for t in trades) / n * 100 if n else None,
            "gross_pnl_including_slippage": sum(t["gross_pnl"] for t in trades),
            "fees_and_tax": sum(t["fee_total"] for t in trades)}


def cost_regime_grid() -> list[dict]:
    anchors = {"hf_kd_momentum_3m_s2_t0.5", "hf_pullback_reclaim_3m_s2_t1"}
    candidates = []
    for base in frequency_grid():
        if base["candidate_id"] not in anchors:
            continue
        for ratio in (0, 2, 3):
            for regime in (False, True):
                config = {**base["strategy_config"],
                          "indicator_min_target_cost_ratio": float(ratio),
                          "indicator_min_trend_efficiency": .3 if regime else 0,
                          "indicator_max_chase_atr": 1.5 if regime else 0,
                          "indicator_max_tx_age_seconds": 60.0}
                candidates.append({"candidate_id": f"cr_{base['candidate_id']}_c{ratio}_r{int(regime)}",
                                   "anchor_id": base["candidate_id"], "strategy_config": config})
    return candidates


def validation_shortlist(training, policy):
    # Ablations must retain low-sample and losing controls for fair comparison.
    # Selection still requires BOTH minimum sample counts below.
    if policy.evaluate_all_candidates:
        return training
    return ranked(training, policy.train_min_trades)[:policy.shortlist_size]


def ranked(rows: list[dict], minimum_trades: int = 0) -> list[dict]:
    # Rank net winning trades, including losses/zero trades in the denominator.
    # Profitability is intentionally NOT an eligibility rule for the hit-rate table.
    eligible = [r for r in rows if r["assessment"]["sample_size"] >= minimum_trades
                and (not minimum_trades or r["assessment"].get("status") != "execution_unverified")
                and r["assessment"]["win_rate_pct"] is not None]
    return sorted(eligible, key=lambda r: (
        -r["assessment"]["win_rate_pct"], -r["assessment"]["sample_size"],
        -r["assessment"]["expectancy_net"], r["assessment"]["max_drawdown_pct"], r["candidate_id"]))


def balanced_eligible(row: dict) -> bool:
    a = row["assessment"]
    # No losing trades is not an infinite, reliable profit factor.
    return (a.get("status") != "execution_unverified" and a["expectancy_net"] is not None and a["expectancy_net"] > 0
            and a["profit_factor"] is not None and a["profit_factor"] >= 1.1
            and a["max_drawdown_pct"] < 6)


def select_candidates(training: list[dict], validation: list[dict], policy: SearchPolicy = DEFAULT_POLICY) -> dict:
    shortlist = validation_shortlist(training, policy)
    ids = {r["candidate_id"] for r in shortlist}
    if len({r["candidate_id"] for r in validation}) != len(validation):
        raise ValueError("Duplicate selection results")
    if {r["candidate_id"] for r in validation} != ids:
        raise ValueError("Selection must contain exactly the frozen training shortlist")
    train_by_id = {r["candidate_id"]: r for r in shortlist}
    eligible = [r for r in ranked(validation, policy.validation_min_trades)
                if train_by_id[r["candidate_id"]]["assessment"]["sample_size"] >= policy.train_min_trades
                and train_by_id[r["candidate_id"]]["assessment"].get("status") != "execution_unverified"]
    balanced = [r for r in eligible if balanced_eligible(r) and balanced_eligible(train_by_id[r["candidate_id"]])]
    return {"policy_version": policy.version, "shortlist": sorted(ids),
            "highest_winrate_id": eligible[0]["candidate_id"] if eligible else None,
            "balanced_id": balanced[0]["candidate_id"] if balanced else None,
            "selection_ranking": [r["candidate_id"] for r in eligible],
            "selection_reason": f"最高成本後勝率；訓練至少{policy.train_min_trades}筆、選擇至少{policy.validation_min_trades}筆；虧損不從勝率榜排除",
            "auto_activation": False, "historical_test_previously_seen": True}


def run_search(evaluate_phase, persist, policy: SearchPolicy = DEFAULT_POLICY) -> dict:
    """Injected evaluator enables testing boundaries without fast/approximate fills.

    A phase is completed and saved before the next phase is constructed. Selection
    accepts only train/validation results; historical-test outcomes cannot rank it.
    """
    grid = candidate_grid(policy)
    training = evaluate_phase("train", grid, "base")
    persist("training", training)
    train_ranking = ranked(training)
    shortlist = validation_shortlist(training, policy)
    by_id = {c["candidate_id"]: c for c in grid}
    validation = evaluate_phase("validation", [by_id[r["candidate_id"]] for r in shortlist], "base")
    persist("validation", validation)
    selection = select_candidates(training, validation, policy)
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
    result = {"policy_version": policy.version, "selection": selection,
              "training_ranking": [r["candidate_id"] for r in train_ranking],
              "training": training, "validation": validation,
              "historical_test": historical, "stress": stress,
              "warning": "有限網格的歷史研究；最後區間曾被檢視，非全新樣本外資料。不得自動啟用交易。"}
    persist("results", result)
    return result
