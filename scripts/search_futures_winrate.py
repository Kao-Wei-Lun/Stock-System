"""Run the preregistered 24-candidate search against an immutable local snapshot."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from compare_futures_strategy import validate_data
from paper_trading.cost_model import CostModel, TMF_SPEC
from paper_trading.replay_engine import ReplayEngine
from paper_trading.research import assess_strategy, chronological_partitions, trade_stability_breakdown
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import StrategyConfig
from paper_trading.winrate_search import (DEFAULT_POLICY, HIGH_FREQUENCY_POLICY, COST_REGIME_POLICY,
                                        candidate_grid, frequency_diagnostics, run_search)

_SEGMENTS = {}


def research_risk():
    return RiskConfig(starting_equity=250000, max_contracts_hard=1, max_margin_usage_pct=.3,
                      risk_per_trade_pct=.005, daily_loss_limit_pct=.02, max_drawdown_pct=.08)


def save_json(path, value):
    # Exclusive creation preserves the full history, including failed trials.
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)


def initialize_worker(snapshot, expected_hash, partitions):
    raw = Path(snapshot).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ValueError("Data changed after registration")
    data = json.loads(raw)
    for segment in ("train", "validation", "holdout"):
        dates = set(partitions[segment])
        _SEGMENTS[segment] = tuple([b for b in data[key] if b["time"][:10] in dates]
                                   for key in ("tx_bars", "product_bars"))


def evaluate_one(segment, candidate, scenario):
    cost = CostModel()
    if scenario == "double_slippage":
        cost = replace(cost, slippage_ticks_day=cost.slippage_ticks_day * 2,
                       slippage_ticks_night=cost.slippage_ticks_night * 2)
    config = StrategyConfig.from_dict(candidate["strategy_config"])
    replay = ReplayEngine(research_risk(), config, cost, TMF_SPEC).run(*_SEGMENTS[segment])
    if replay.error:
        raise ValueError(replay.error)
    assessment = assess_strategy(replay.trades, max_drawdown_pct=replay.summary.get("max_drawdown_pct", 0),
                                 cost_model_version=cost.cost_model_version)
    average_win, average_loss = assessment["average_win"], assessment["average_loss"]
    return {**candidate, "segment": segment, "scenario": scenario,
            "summary": replay.summary, "assessment": assessment,
            "payoff_ratio": average_win / abs(average_loss) if average_win is not None and average_loss else None,
            "stability": trade_stability_breakdown(replay.trades), "trades": replay.trades,
            "bar_count": replay.bar_count, "cost": cost.to_dict(),
            "frequency": frequency_diagnostics(replay.trades, _SEGMENTS[segment][1])}


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    policies = {"original": DEFAULT_POLICY, "higher-frequency": HIGH_FREQUENCY_POLICY, "cost-regime": COST_REGIME_POLICY}
    parser.add_argument("--policy", choices=policies, default="original")
    args = parser.parse_args()
    policy = policies[args.policy]
    raw = args.input.read_bytes()
    data = json.loads(raw)
    quality = validate_data(data)
    partitions = chronological_partitions(data["product_bars"])
    chronological_partitions(data["tx_bars"])
    dataset_hash = hashlib.sha256(raw).hexdigest()
    if policy.required_dataset_sha256 and dataset_hash != policy.required_dataset_sha256:
        raise ValueError("Research baseline requires the preregistered snapshot; register a new policy for other data")
    sources = sorted((ROOT / "backend" / "paper_trading").glob("*.py")) + [Path(__file__).resolve(),
                ROOT / "scripts" / "compare_futures_strategy.py"]
    manifest = {"policy_version": policy.version, "policy": policy.to_dict(),
                "registered_at": datetime.now(timezone.utc).isoformat(),
                "dataset_sha256": dataset_hash, "partitions": partitions, "data_quality": quality,
                "risk": research_risk().to_dict(), "cost": CostModel().to_dict(), "product": str(TMF_SPEC),
                "candidates": candidate_grid(policy), "source_sha256": {
                    str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                "historical_test_previously_seen": True, "auto_activation": False}
    # Refuse reusing a directory: no overwritten trials, ambiguous resumes or retuning.
    args.out_dir.mkdir(parents=True, exist_ok=False)
    save_json(args.out_dir / "manifest.json", manifest)
    del data, raw
    with ProcessPoolExecutor(max_workers=args.workers, initializer=initialize_worker,
            initargs=(str(args.input.resolve()), dataset_hash, partitions)) as pool:
        def phase(segment, candidates, scenario):
            futures = {pool.submit(evaluate_one, segment, candidate, scenario): candidate for candidate in candidates}
            rows = []
            for future in as_completed(futures):
                candidate = futures[future]
                name = f"{segment}_{scenario}_{candidate['candidate_id']}"
                try:
                    row = future.result()
                except Exception as exc:
                    save_json(args.out_dir / f"{name}_error.json", {"error": str(exc), **candidate})
                    raise
                save_json(args.out_dir / f"{name}.json", row)
                rows.append(row)
                a = row["assessment"]
                print(json.dumps({"phase": segment, "scenario": scenario, "completed": len(rows),
                      "total": len(candidates), "id": row["candidate_id"], "n": a["sample_size"],
                      "win_pct": a["win_rate_pct"], "net_pnl": a["total_net_pnl"]}), flush=True)
            return sorted(rows, key=lambda r: r["candidate_id"])

        run_search(phase, lambda name, value: save_json(args.out_dir / f"{name}.json", value), policy)
    print(json.dumps({"status": "complete", "directory": str(args.out_dir)}), flush=True)


if __name__ == "__main__":
    main()
