"""Read-only strategy diagnostics and chronological research replay utilities."""
from __future__ import annotations

from datetime import datetime
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path


def trade_stability_breakdown(trades):
    """Realized-only diagnostics, not a mark-to-market monthly return series."""
    groups = {'month': {}, 'side': {}, 'entry_session': {}}
    streak = longest = 0
    for trade in trades:
        pnl = float(trade.get('net_pnl', 0))
        streak = streak + 1 if pnl < 0 else 0
        longest = max(longest, streak)
        entry = datetime.fromisoformat(str(trade['entry_time']))
        session = 'day' if 8 <= entry.hour < 14 else 'night'
        for key, label in [('month', str(trade['exit_time'])[:7]), ('side', trade.get('side', 'unknown')), ('entry_session', session)]:
            item = groups[key].setdefault(label, {'trades': 0, 'net_pnl': 0.0})
            item['trades'] += 1
            item['net_pnl'] += pnl
    return {'realized_groups': groups, 'max_consecutive_losses': longest,
            'worst_trade': min((float(t['net_pnl']) for t in trades), default=None)}


def strategy_family(strategy_type: str) -> str:
    return "反轉研究" if strategy_type.startswith("tmf_kd_macd_ma") else "趨勢研究"


def assess_strategy(trades: list[dict], *, max_drawdown_pct: float = 0, cost_model_version: str = "unknown") -> dict:
    pnls = [float(t["net_pnl"]) for t in trades if t.get("net_pnl") is not None and math.isfinite(float(t["net_pnl"]))]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p < 0]
    n = len(pnls)
    pf = sum(wins) / abs(sum(losses)) if losses else None
    expectancy = sum(pnls) / n if n else None
    reasons = []
    # Research gates are deliberately conservative, versioned and never proof
    # of profitability. Correlated trades still require regime/time validation.
    if cost_model_version != "v2.0":
        reasons.append("成本模型尚未採用v2，需重算")
    if n < 100:
        reasons.append("成熟交易少於100筆，樣本不足")
    if n and expectancy <= 0:
        reasons.append("成本後每筆期望值非正")
    if max_drawdown_pct >= 10:
        reasons.append("模擬最大回撤已達研究檢查門檻10%")
    status = "insufficient_evidence"
    if n >= 20 and (expectancy <= 0 or max_drawdown_pct >= 10):
        status = "review_required"
    elif n >= 100 and pf is not None and pf >= 1.2 and not reasons:
        status = "candidate_for_forward_validation"
    elif n >= 100:
        status = "research_only"
    return {"policy_version": "research-gates-v1", "status": status, "reasons": reasons,
            "sample_size": n, "expectancy_net": expectancy, "profit_factor": pf,
            "total_net_pnl": sum(pnls), "max_drawdown_pct": max_drawdown_pct,
            "win_rate_pct": len(wins) / n * 100 if n else None,
            "average_win": sum(wins) / len(wins) if wins else None,
            "average_loss": sum(losses) / len(losses) if losses else None,
            "cost_model_version": cost_model_version, "live_trading_authorized": False}


def chronological_partitions(bars: list[dict], *, min_days: int = 60, embargo_days: int = 1) -> dict:
    """Split whole calendar dates, never random bars. Boundaries stay reproducible."""
    timestamps = [str(b.get("time", b.get("date", ""))) for b in bars]
    if embargo_days < 1:
        raise ValueError("驗證區間至少隔離一個資料日")
    if timestamps != sorted(set(timestamps)):
        raise ValueError("研究資料必須時間遞增且不得重複")
    for value in timestamps:
        datetime.fromisoformat(value)
    dates = sorted({value[:10] for value in timestamps})
    if len(dates) < min_days:
        raise ValueError(f"研究需至少{min_days}個有資料日期，目前{len(dates)}；不將短樣本包裝為樣本外驗證")
    first, second = int(len(dates) * .6), int(len(dates) * .8)
    if first + embargo_days >= second or second + embargo_days >= len(dates):
        raise ValueError("隔離區間過長，驗證資料不足")
    return {"train": dates[:first], "validation": dates[first + embargo_days:second],
            "holdout": dates[second + embargo_days:], "embargo_days": embargo_days}


def evaluate_chronological(tx_bars, product_bars, *, risk_config, strategy_config, cost_model, product):
    from paper_trading.replay_engine import ReplayEngine
    partitions = chronological_partitions(product_bars)
    chronological_partitions(tx_bars)
    if getattr(risk_config.holding_policy, "value", "") != "day_only":
        raise ValueError("研究切分目前僅支援不留倉策略，避免持倉跨驗證邊界")
    result = {"partitions": partitions, "segments": {}, "method": "frozen_config_chronological_60_20_20",
              "warning": "不自動調參；holdout看過後不得當作未使用測試集。跨盤勢與前向驗證仍必要。"}
    manifest = {"strategy": strategy_config.to_dict(), "risk": risk_config.to_dict(),
                "cost": cost_model.to_dict(), "product": str(product),
                "data": product_bars, "direction_data": tx_bars}
    source_dir = Path(__file__).parent
    manifest['engine_source_hashes'] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                      for path in sorted(source_dir.glob('*.py'))}
    result['configuration'] = {key: value for key, value in manifest.items() if key not in ('data', 'direction_data')}
    result["experiment_id"] = hashlib.sha256(json.dumps(manifest, sort_keys=True, default=str).encode()).hexdigest()
    for segment in ("train", "validation", "holdout"):
        days = set(partitions[segment])
        tx = [b for b in tx_bars if str(b.get("time", b.get("date", "")))[:10] in days]
        bars = [b for b in product_bars if str(b.get("time", b.get("date", "")))[:10] in days]
        result["segments"][segment] = {}
        for label, cost in (("base", cost_model), ("double_slippage", replace(cost_model,
                slippage_ticks_day=cost_model.slippage_ticks_day * 2,
                slippage_ticks_night=cost_model.slippage_ticks_night * 2))):
            replay = ReplayEngine(risk_config, strategy_config, cost, product).run(tx, bars)
            if replay.error:
                raise ValueError(replay.error)
            result["segments"][segment][label] = {"summary": replay.summary,
                "stability": trade_stability_breakdown(replay.trades),
                "assessment": assess_strategy(replay.trades, max_drawdown_pct=replay.summary.get("max_drawdown_pct", 0),
                                              cost_model_version=cost.cost_model_version)}
    return result


def independent_experiment_summary(states: list[dict]) -> dict:
    """Expose independent capital explicitly; do not fabricate portfolio equity."""
    items = []
    for state in states:
        account = state.get("account") or {}
        items.append({"bot_id": state.get("bot_id"), "strategy_type": state.get("strategy_config", {}).get("strategy_type"),
                      "family": strategy_family(state.get("strategy_config", {}).get("strategy_type", "")),
                      "starting_equity": account.get("starting_equity"), "equity": account.get("equity"),
                      "assessment": state.get("research_assessment")})
    return {"capital_mode": "independent_experiments", "portfolio_equity": None, "items": items,
            "notice": "各Bot使用獨立模擬資金，不可加總為單一帳戶績效；尚未配置共用資金組合。"}
