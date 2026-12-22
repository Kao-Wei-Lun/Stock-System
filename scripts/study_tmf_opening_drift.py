"""離線日盤研究。輸入 export_futures_research_data.py 產生的唯讀快照。"""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from paper_trading.cost_model import CostModel
from paper_trading.opening_drift_strategy import STRATEGY_TYPE, OpeningDriftStrategyEngine, research_days
from paper_trading.opening_range_strategy import STRATEGY_TYPE as RETEST
from paper_trading.replay_engine import ReplayEngine
from paper_trading.research import chronological_partitions, trade_stability_breakdown
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import StrategyConfig


class ImmediateReplay(ReplayEngine):
    """對照組只移除一分鐘等待，風控及撮合與主策略一致。"""
    def _make_strategy(self):
        return OpeningDriftStrategyEngine(wait_minute=False)


def recent_filter(dates, trades):
    """事後探索用。未進場日仍觀察原規則，不把當日損益放進當日判斷。"""
    pnl = {t["entry_time"][:10]: t["net_pnl"] for t in trades}
    history = []
    decisions = {}
    for day in dates:
        recent = [v for v in history[-5:] if v is not None]
        decisions[day] = {"prior_trades": len(recent), "prior_net": sum(recent),
                          "allow": len(history) >= 5 and len(recent) >= 3 and sum(recent) > 0}
        history.append(pnl.get(day))
    retained = [v for day, v in pnl.items() if decisions[day]["allow"]]
    return {"decisions": decisions, "count": len(retained), "net": sum(retained),
            "wins": sum(v > 0 for v in retained)}


def run_study(data, output):
    tx, tmf = data["tx_bars"], data["product_bars"]
    for rows in (tx, tmf):
        chronological_partitions(rows)
        if any(ReplayEngine._parse_bar(row) is None for row in rows):
            raise ValueError("原始行情格式或價格異常")
    # 先依所有日盤日期切分，再於各區間排除不可驗證的日期。舊策略需完整日盤。
    days, excluded = research_days(tx, tmf, ReplayEngine._parse_bar, end_minute=13 * 60 + 44)
    calendar = sorted(set(days) | set(excluded))
    split = chronological_partitions([{"time": day} for day in calendar])
    risk = RiskConfig(starting_equity=250000, max_contracts_hard=1, max_margin_usage_pct=.3,
                      risk_per_trade_pct=.005, daily_loss_limit_pct=.02, max_drawdown_pct=.08)
    results = {"partitions": split, "excluded": excluded, "risk": risk.to_dict(),
               "cost": CostModel().to_dict(), "segments": {},
               "warning": "僅供模擬研究。已檢視的保留期不可再當作全新測試，損失可能超過停損。"}
    daily = defaultdict(dict)
    for segment in ("train", "validation", "holdout", "full"):
        dates = calendar if segment == "full" else split[segment]
        selected = [day for day in dates if day in days]
        if not selected:
            raise ValueError(f"{segment} 沒有合格日盤可供比較")
        part = results["segments"][segment] = {"dates": selected}
        part["opening_range_median"] = median(
            max(r["high"] for r in days[d][1][:15]) - min(r["low"] for r in days[d][1][:15])
            for d in selected)
        for label, engine, kind, slip in [
            ("delayed", ReplayEngine, STRATEGY_TYPE, 1),
            ("double_slippage", ReplayEngine, STRATEGY_TYPE, 2),
            ("immediate", ImmediateReplay, STRATEGY_TYPE, 1),
            ("retest", ReplayEngine, RETEST, 1),
        ]:
            # 各版本及各分段均獨立起算，另以完整期間連續回放檢查累計回撤。
            limit = None if kind == RETEST else 46
            bars = [[r for day in selected for r in days[day][i][:limit]] for i in (0, 1)]
            config = StrategyConfig.from_dict({"strategy_type": kind})
            replay = engine(risk, config, CostModel(slippage_ticks_day=slip)).run(*bars)
            if replay.error or not replay.execution_quality["valid_for_research"]:
                raise ValueError(replay.error or replay.execution_quality)
            if any(t["entry_time"][:10] != t["exit_time"][:10] or t["qty"] != 1 for t in replay.trades):
                raise ValueError("單口日內條件未通過")
            for trade in replay.trades:
                # 舊帳戶的 holding_bars 為成交計數，研究明細改用實際成交時間差。
                trade.pop("holding_bars", None)
                duration = datetime.fromisoformat(trade["exit_time"]) - datetime.fromisoformat(trade["entry_time"])
                trade["holding_minutes"] = int(duration.total_seconds() / 60)
            part[label] = {"summary": replay.summary,
                           "stability": trade_stability_breakdown(replay.trades),
                           "trades": replay.trades, "risk_events": replay.risk_events}
            for signal in replay.signals:
                day = signal["bar_time"][:10]
                daily[day].setdefault(segment, {}).setdefault(label, []).append(signal)
        if segment != "full" and not part["delayed"]["risk_events"]:
            # 僅比較原交易的子集，不將回撤停機後缺少的成交當作零報酬。
            trades = part["delayed"]["trades"]
            part["exploratory_prior_5"] = recent_filter(selected, trades)
            for day, decision in part["exploratory_prior_5"]["decisions"].items():
                daily[day].setdefault(segment, {})["exploratory_prior_5"] = decision
            # 拆開方向與出場效果，僅作價格診斷，不能當成可成交的無停損策略。
            moves = []
            for trade in trades:
                bars = days[trade["entry_time"][:10]][1]
                moves.append((bars[45]["open"] - bars[16]["open"]) *
                             (1 if trade["side"] == "buy" else -1))
            part["mean_directional_points_0901_0930"] = sum(moves) / len(moves) if moves else None
    output.mkdir(parents=True, exist_ok=False)
    for day, signals in daily.items():
        (output / f"signals_{day}.json").write_text(
            json.dumps({"date": day, "paper_only": True, "runs": signals}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    results = run_study(json.loads(raw), args.out)
    results["dataset_sha256"] = hashlib.sha256(raw).hexdigest()
    (args.out / "study.json").write_text(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False),
                                         encoding="utf-8")
    for segment, part in results["segments"].items():
        for label in ("delayed", "double_slippage", "immediate", "retest"):
            summary = part[label]["summary"]
            print(segment, label, len(part["dates"]), *(summary[k] for k in
                  ("trade_count", "total_pnl", "win_rate", "profit_factor", "max_drawdown_pct", "max_loss")))
