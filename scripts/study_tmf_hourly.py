"""微台日盤多週期回放。分開比較回檔週期、分鐘確認與加倍滑價。"""
import argparse
from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from paper_trading.cost_model import CostModel
from paper_trading.hourly_pullback_strategy import HourlyReplay, FLAT, HOLD, LAST_FILL
from paper_trading.opening_drift_strategy import research_days
from paper_trading.research import trade_stability_breakdown
if __package__:
    from .study_tmf_regimes import PERIODS, RISK, block_interval
else:
    from study_tmf_regimes import PERIODS, RISK, block_interval


def prepare(data):
    def checked(row):
        bar = HourlyReplay._parse_bar(row)
        if bar is None:
            raise ValueError("分鐘資料格式錯誤")
        return bar

    for rows in (data["tx_bars"], data["product_bars"]):
        previous = None
        for row in rows:
            stamp = checked(row).time
            if previous and stamp <= previous:
                raise ValueError("時間必須遞增且不得重複")
            previous = stamp
    return research_days(data["tx_bars"], data["product_bars"], checked, end_minute=13 * 60 + 44)


def replay(pair, minutes, mode):
    engine = HourlyReplay(minutes, mode != "direct", RISK,
                          CostModel(slippage_ticks_day=2 if mode == "stress" else 1))
    result = engine.run(*pair)
    if result.error or not result.execution_quality["valid_for_research"]:
        raise ValueError(result.error or result.execution_quality)
    seen = set()
    for t in result.trades:
        start, end = (datetime.fromisoformat(t[k]) for k in ("entry_time", "exit_time"))
        day = start.date().isoformat()
        signal = datetime.fromisoformat(engine.trace[day]["signal_bar"])
        if (day in seen or start != signal + timedelta(minutes=1) or start.date() != end.date()
                or start.hour * 60 + start.minute > LAST_FILL or end.hour * 60 + end.minute > FLAT
                or not timedelta() <= end - start <= timedelta(minutes=HOLD) or t["qty"] != 1):
            raise ValueError(f"{day} 成交順序、持有時間或口數異常")
        seen.add(day)
        t.pop("holding_bars", None)
        t["holding_minutes"] = int((end - start).total_seconds() / 60)
    summary = result.summary
    assessment = summary["research_assessment"]
    assessment["raw_status"] = assessment["status"]
    assessment["status"] = "research_only"
    assessment["reasons"].append("已檢視歷史樣本，僅供研究。")
    pnl = sorted((t["net_pnl"] for t in result.trades), reverse=True)
    summary.update(without_top3=sum(pnl) - sum(max(p, 0) for p in pnl[:3]),
                   median_trade=median(pnl) if pnl else None,
                   risk_counts=dict(Counter(e["event_type"] for e in result.risk_events)),
                   stability=trade_stability_breakdown(result.trades),
                   loss_above_initial_budget=sum(p < -RISK.starting_equity * RISK.risk_per_trade_pct for p in pnl))
    return {"summary": summary, "trades": result.trades, "trace": engine.trace,
            "risk_events": result.risk_events}, result.signals


def difference(dates, a, b):
    # 同一日配對，沒成交記零，保留「確認條件改變了交易日期」的影響。
    x, y = ({t["entry_time"][:10]: t["net_pnl"] for t in run["trades"]} for run in (a, b))
    diff = [{"entry_time": day, "net_pnl": x.get(day, 0) - y.get(day, 0)} for day in dates]
    return {"both_days": len(x.keys() & y.keys()), "net_difference": sum(x.values()) - sum(y.values()),
            "daily_net_difference_interval": block_interval(dates, diff)}


def setup_comparison(confirm, direct):
    """按事後是否等到同一根回檔切分，僅用於歸因，不得回填成進場條件。"""
    x, y = ({t["entry_time"][:10]: t["net_pnl"] for t in run["trades"]} for run in (confirm, direct))
    groups = {}
    for day in sorted(x.keys() | y.keys()):
        if day not in x:
            key = "direct_only"
        elif day not in y:
            key = "confirm_only"
        elif confirm["trace"][day]["setup_last_bar"] == direct["trace"][day]["setup_last_bar"]:
            key = "same_setup"
        else:
            key = "different_setup"
        group = groups.setdefault(key, {"days": 0, "confirm_net": 0, "direct_net": 0})
        group["days"] += 1
        group["confirm_net"] += x.get(day, 0)
        group["direct_net"] += y.get(day, 0)
    return groups


def study(path, output):
    if output.exists():
        raise FileExistsError("請使用新目錄，保留既有研究")
    raw = path.read_bytes()
    days, excluded = prepare(json.loads(raw))
    report = {"input_sha256": hashlib.sha256(raw).hexdigest(), "risk": RISK.to_dict(),
              "cost": CostModel().to_dict(), "periods": PERIODS, "exclusions": excluded, "samples": {},
              "warning": "歷史模擬，各組帳戶獨立，不可加總。實際損失可能超過停損，禁止實單。"}
    daily = {}
    for period, (first, last) in PERIODS.items():
        dates = [d for d in days if first <= d <= last]
        if not dates:
            continue
        pair = [[r for d in dates for r in days[d][i]] for i in (0, 1)]
        block = report["samples"][period] = {"dates": dates, "runs": {}}
        runs = block["runs"]
        for d in dates:
            daily.setdefault(d, {})[period] = {}
        for minutes in (15, 5):
            for mode in ("confirm", "direct", "stress"):
                name = f"{minutes}m_{mode}"
                run, signals = replay(pair, minutes, mode)
                runs[name] = run
                if period == "continuous":
                    run["daily_net_interval"] = block_interval(dates, run["trades"])
                for signal in signals:
                    day = signal["bar_time"][:10]
                    record = daily[day][period].setdefault(name, {"trace": run["trace"][day], "signals": []})
                    record["signals"].append(signal)
                print(period, name, len(run["trades"]), run["summary"]["total_pnl"], flush=True)
        if period == "continuous":
            block["setup_comparison"] = {
                m: setup_comparison(runs[m + "_confirm"], runs[m + "_direct"]) for m in ("5m", "15m")}
            block["comparisons"] = {a + "_minus_" + b: difference(dates, runs[a], runs[b])
                                    for a, b in (("15m_confirm", "5m_confirm"), ("5m_confirm", "5m_direct"),
                                                 ("15m_confirm", "15m_direct"))}
    if not daily:
        raise ValueError("沒有完整且通過合約檢查的日盤")
    output.mkdir(parents=True)
    for day, records in daily.items():
        (output / f"signals_{day}.json").write_text(
            json.dumps({"date": day, "paper_only": True, "periods": records},
                       ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    (output / "study.json").write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2),
                                        encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="含 TXF 和 TMF 的期貨分鐘匯出檔")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    study(args.input, args.out)
