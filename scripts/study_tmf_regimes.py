"""離線比較微台指三個時段，沿用首輪日期邊界，不在已看過的資料上最佳化。"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from paper_trading.cost_model import CostModel
from paper_trading.opening_regime_research import WINDOWS, VARIANTS, RegimeReplay, prepare_windows
from paper_trading.research import trade_stability_breakdown
from paper_trading.risk_engine import RiskConfig


PERIODS = {
    "early": ("2026-04-24", "2026-09-02"),
    "middle": ("2026-09-04", "2026-10-21"),
    "late": ("2026-10-27", "2026-12-04"),
    "continuous": ("2026-04-24", "2026-12-04"),
    "process_check": ("2026-12-07", "2026-12-07"),
    "subsequent": ("2026-12-08", "2027-12-31"),
}
RISK = RiskConfig(starting_equity=250000, max_contracts_hard=1, max_margin_usage_pct=.3,
                  risk_per_trade_pct=.005, daily_loss_limit_pct=.02, max_drawdown_pct=.08)


def matched_stops(runs):
    """比較同日同向交易。另列因風控或預算差異而未成交的部分。"""
    fixed, atr = ({(t["entry_time"], t["side"]): t["net_pnl"] for t in runs[k]["trades"]}
                  for k in ("trend_fixed", "trend_atr"))
    common = fixed.keys() & atr.keys()
    return {"matched": len(common), "fixed_net": sum(fixed[k] for k in common),
            "atr_net": sum(atr[k] for k in common),
            "fixed_only_net": sum(fixed[k] for k in fixed.keys() - atr.keys()),
            "atr_only_net": sum(atr[k] for k in atr.keys() - fixed.keys())}


def block_interval(dates, trades):
    """固定種子的五日循環區塊重抽樣。保留無交易日，僅描述原始每日已實現損益的不確定性。"""
    pnl = {t["entry_time"][:10]: t["net_pnl"] for t in trades}
    values = [pnl.get(d, 0) for d in dates]
    n = len(values)
    rng = Random(1207)
    means = []
    for _ in range(5000):
        total = 0
        for i in range(0, n, 5):
            start = rng.randrange(n)
            total += sum(values[(start + j) % n] for j in range(min(5, n - i)))
        means.append(total / n)
    means.sort()
    return [round(means[125], 2), round(means[4874], 2)]


def replay(selected, window, variant, side, slip):
    cost = CostModel(slippage_ticks_day=slip, slippage_ticks_night=2 * slip)
    engine = RegimeReplay(window, variant, selected, RISK, cost, side)
    data = [[row for item in selected.values() for row in item["bars"][i]] for i in (0, 1)]
    result = engine.run(*data)
    if result.error or not result.execution_quality["valid_for_research"]:
        raise ValueError(result.error or result.execution_quality)
    for t in result.trades:
        entry, exit_at = (datetime.fromisoformat(t[k]) for k in ("entry_time", "exit_time"))
        item = selected[entry.date().isoformat()]
        if (entry.date() != exit_at.date() or entry.hour * 60 + entry.minute != item["start"] + 16
                or exit_at.hour * 60 + exit_at.minute > item["start"] + 45 or t["qty"] != 1):
            raise ValueError("成交時段或口數異常")
        t.pop("holding_bars", None)
        t["holding_minutes"] = int((exit_at - entry).total_seconds() / 60)
        t["regime"] = item["features"]["regime"]
        t["stop_points"] = 100 if variant in ("fixed", "trend_fixed") else item["features"]["stop_points"]
    summary = result.summary
    # 不能以全期績效蓋過已知的樣本外失敗，另保留系統原始評分。
    assessment = summary["research_assessment"]
    assessment["raw_status"] = assessment["status"]
    assessment["status"] = "research_only"
    assessment["reasons"].append("已檢視歷史樣本，後續獨立驗證不足，僅供研究。")
    summary["without_best"] = summary["total_pnl"] - max(0, summary["max_win"])
    profits = sorted((t["net_pnl"] for t in result.trades if t["net_pnl"] > 0), reverse=True)
    summary["without_top3"] = summary["total_pnl"] - sum(profits[:3])
    summary["median_trade"] = median(t["net_pnl"] for t in result.trades) if result.trades else None
    summary["risk_counts"] = dict(Counter(e["event_type"] for e in result.risk_events))
    summary["stability"] = trade_stability_breakdown(result.trades)
    summary["loss_above_initial_budget"] = sum(
        t["net_pnl"] < -RISK.starting_equity * RISK.risk_per_trade_pct for t in result.trades)
    events = [{"type": e["event_type"], "details": e["details"]} for e in result.risk_events]
    return {"summary": summary, "trades": result.trades, "events": events}, result.signals


def study(data, output, hashes):
    if output.exists():
        raise FileExistsError("請使用新目錄，保留既有研究")
    samples, exclusions = prepare_windows(data)
    report = {"input_sha256": hashes, "periods": PERIODS, "risk": RISK.to_dict(),
              "cost": CostModel().to_dict(), "exclusions": exclusions, "windows": {},
              "warning": "歷史探索。不同時段、分段與策略皆為獨立模擬帳戶，不可加總。禁止實單。"}
    daily = defaultdict(dict)
    for w in WINDOWS:
        window = report["windows"][w] = {}
        for day, item in samples[w].items():
            daily[day][w] = {"start_minute": item["start"], "features": item["features"], "runs": {}}
        for period, (a, b) in PERIODS.items():
            selected = {d: item for d, item in samples[w].items() if a <= d <= b}
            if not selected:
                continue
            block = window[period] = {"dates": list(selected), "runs": {},
                "regimes": dict(Counter(v["features"]["regime"] for v in selected.values()))}
            scenarios = [(v, "both", 1) for v in VARIANTS]
            scenarios += [("trend_fixed", "both", 2), ("trend_atr", "both", 2), ("range_fade", "both", 2),
                          ("trend_atr", "buy", 1), ("trend_atr", "sell", 1)]
            for variant, side, slip in scenarios:
                key = variant + ("_stress" if slip == 2 else "") + ("" if side == "both" else "_" + side)
                run, signals = replay(selected, w, variant, side, slip)
                if period == "continuous" and key in ("trend_fixed", "trend_atr"):
                    run["daily_net_block_interval"] = block_interval(block["dates"], run["trades"])
                block["runs"][key] = run
                for signal in signals:
                    runs = daily[signal["bar_time"][:10]][w]["runs"]
                    runs.setdefault(period, {}).setdefault(key, []).append(signal)
            block["matched_stops"] = matched_stops(block["runs"])
            print(w, period, len(selected), {k: (v["summary"]["trade_count"], v["summary"]["total_pnl"])
                                             for k, v in block["runs"].items()}, flush=True)
    if not daily:
        raise ValueError("沒有通過合約、時段及資料完整性檢查的樣本")
    output.mkdir(parents=True)
    for day, windows in daily.items():
        (output / f"signals_{day}.json").write_text(
            json.dumps({"date": day, "paper_only": True, "windows": windows},
                       indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    (output / "study.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False),
                                        encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="按時間排列且不重疊的期貨匯出檔")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data, hashes = {"tx_bars": [], "product_bars": []}, []
    for path in args.inputs:
        raw = path.read_bytes()
        hashes.append(hashlib.sha256(raw).hexdigest())
        snapshot = json.loads(raw)
        for key in data:
            data[key].extend(snapshot[key])
    study(data, args.out, hashes)
