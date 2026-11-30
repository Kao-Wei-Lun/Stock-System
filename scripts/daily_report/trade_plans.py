"""Deterministic stock research plans; never places orders or predicts returns."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

try:
    from report_validation import valid_long_thresholds
except ModuleNotFoundError:  # pragma: no cover - standalone package import
    from backend.report_validation import valid_long_thresholds

PLAN_VERSION = "stock-observation-v1"


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def build_stock_plan(signal: dict, bars: list[dict], report_date: str) -> dict:
    """Fixed research defaults are versioned; missing evidence blocks eligibility."""
    rows = sorted([r for r in bars if str(r.get("date", ""))[:10] <= report_date], key=lambda r: str(r.get("date")))
    base = {"ticker": signal.get("ticker"), "signal_date": report_date,
            "sector": signal.get("sector") or signal.get("industry") or "未分類",
            "strategy_version": PLAN_VERSION, "execution_status": "not_eligible",
            "watchlist_only": True, "reasons": [], "signal_status": signal.get("signal_status")}
    if signal.get("instrument_type") not in ("個股", "stock", "common_stock"):
        return {**base, "reasons": ["商品需使用獨立策略與費稅模型"]}
    if len(rows) < 21 or str(rows[-1].get("date"))[:10] != report_date:
        return {**base, "reasons": ["缺少當日或至少21根日K，暫不產生進場計畫"]}
    rows = rows[-21:]
    if any(any(number(r.get(k)) is None or number(r.get(k)) <= 0 for k in ("open", "high", "low", "close")) for r in rows):
        return {**base, "reasons": ["價格資料無效"]}
    last, prior = rows[-1], rows[:-1]
    close = float(last["close"])
    volumes = [number(r.get("volume")) for r in prior]
    if any(v is None or v <= 0 for v in volumes) or not number(last.get("volume")):
        return {**base, "reasons": ["缺少有效成交量"]}
    volume_ratio = float(last["volume"]) / (sum(volumes) / 20)
    # This threshold is a disclosed research default, not a fitted profitability claim.
    turnover = sum(float(r["close"]) * float(r["volume"]) for r in prior) / 20
    if turnover < 10_000_000:
        return {**base, "reasons": ["20日平均成交金額低於研究門檻1,000萬元"]}
    ma5 = sum(float(r["close"]) for r in rows[-5:]) / 5
    ma20 = sum(float(r["close"]) for r in rows[-20:]) / 20
    high20 = max(float(r["high"]) for r in prior)
    low20 = min(float(r["low"]) for r in prior)
    breakout = close > high20 and (high20 / low20 - 1) <= .22 and volume_ratio >= 1.5
    pullback = (signal.get("signal_status") == "confirmed_uptrend" and close > ma5 > ma20
                and min(float(r["low"]) for r in rows[-3:-1]) <= ma5 * 1.01
                and close > float(prior[-1]["high"]))
    if not (breakout or pullback) or signal.get("signal_status") in ("invalidated", "failed_breakout"):
        return {**base, "reasons": ["未符合收斂突破或趨勢拉回再轉強條件"]}
    strategy = "stock_compression_breakout" if breakout else "stock_trend_pullback"
    trigger = float(last["high"])
    stop = min(float(r["low"]) for r in rows[-3:])
    cap = round(min(trigger * 1.015, trigger + .5 * (trigger - stop)), 4)
    if not valid_long_thresholds(stop, trigger, cap):
        return {**base, "reasons": ["無法建立有效風險距離"]}
    identity = f"{signal.get('ticker')}:{strategy}:{PLAN_VERSION}:{report_date}"
    return {**base, "plan_id": hashlib.sha256(identity.encode()).hexdigest()[:20],
            "setup_id": hashlib.sha256(f"{signal.get('ticker')}:{strategy}:{high20}:{low20}".encode()).hexdigest()[:20],
            "strategy_id": strategy, "execution_status": "pending_trigger",
            "entry_trigger": trigger, "max_entry_price": cap,
            "stop_price": stop, "expiry_trading_bars": 3, "max_holding_bars": 10,
            "target_r_multiple": 2.0, "target_basis": "固定2R出場研究假設，非預測目標價",
            "fee_rate_per_side": .001425, "sell_tax_rate": .003, "slippage_rate": .001,
            "cost_basis": "一般股票費稅與滑價研究假設，可在版本中調整；未套用當沖優惠",
            "risk_per_share_before_cost": round(trigger - stop, 4), "volume_ratio": round(volume_ratio, 3)}


def evaluate_plan(plan: dict, bars: list[dict], as_of_date: str) -> dict:
    result = {"plan_id": plan.get("plan_id"), "setup_id": plan.get("setup_id"),
              "strategy_id": plan.get("strategy_id"), "as_of_date": as_of_date,
              "execution_status": "pending_trigger", "net_return_pct": None}
    if not plan.get("plan_id"):
        return {**result, "execution_status": "not_eligible"}
    future = sorted([r for r in bars if plan["signal_date"] < str(r.get("date", ""))[:10] <= as_of_date], key=lambda r: str(r.get("date")))
    entry = None
    fee, tax, slip = plan["fee_rate_per_side"], plan["sell_tax_rate"], plan["slippage_rate"]
    for i, bar in enumerate(future):
        if any(number(bar.get(k)) is None or number(bar.get(k)) <= 0 for k in ("open", "high", "low", "close")):
            return {**result, "execution_status": "data_unavailable"}
        o, h, low, c = (float(bar[k]) for k in ("open", "high", "low", "close"))
        if not number(bar.get("volume")) or h == low:
            return {**result, "execution_status": "unfillable", "reason": "無量或單一價位，無法假設成交"}
        if entry is None:
            if i >= plan["expiry_trading_bars"]:
                return {**result, "execution_status": "expired"}
            if o <= plan["stop_price"]:
                return {**result, "execution_status": "cancelled", "reason": "觸發前已失效"}
            if o > plan["max_entry_price"]:
                return {**result, "execution_status": "cancelled", "reason": "跳空超過追價上限"}
            if h < plan["entry_trigger"]:
                if low <= plan["stop_price"]:
                    return {**result, "execution_status": "cancelled", "reason": "觸發前已失效"}
                continue
            if o < plan["entry_trigger"] and low <= plan["stop_price"]:
                return {**result, "execution_status": "ambiguous", "reason": "日K無法判斷進場與失效先後"}
            entry = max(o, plan["entry_trigger"]) * (1 + slip)
            if entry > plan["max_entry_price"]:
                return {**result, "execution_status": "cancelled", "reason": "滑價後超過追價上限"}
            entry_index = i
            target = entry + plan["target_r_multiple"] * (entry - plan["stop_price"])
            result.update(execution_status="open", entry_date=bar["date"], entry_price=entry)
        exit_price = None
        # If both levels are touched, use the adverse order, never the best path.
        if low <= plan["stop_price"]:
            exit_price, reason = min(o, plan["stop_price"]), "stop_loss"
        elif h >= target:
            exit_price, reason = target, "research_target"
        elif i - entry_index + 1 >= plan["max_holding_bars"]:
            exit_price, reason = c, "time_exit"
        if exit_price is not None:
            exit_price *= 1 - slip
            net = exit_price * (1 - fee - tax) - entry * (1 + fee)
            return {**result, "execution_status": "closed", "exit_date": bar["date"], "exit_price": exit_price,
                    "exit_reason": reason, "net_pnl_per_share": round(net, 6),
                    "net_return_pct": round(net / (entry * (1 + fee)) * 100, 4)}
    if entry is None and len(future) >= plan["expiry_trading_bars"]:
        result["execution_status"] = "expired"
    return result


def persist_plans(log_dir: Path, report_date: str, plans: list[dict]) -> Path:
    directory = log_dir / "trade_plans"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"plans_{report_date}.json"
    payload = {"schema_version": 1, "report_date": report_date, "strategy_version": PLAN_VERSION, "plans": plans}
    # Frozen daily research plans cannot be overwritten after observing outcomes.
    if not path.exists():
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def validate_prior_plans(log_dir: Path, report_date: str, fetch_rows) -> list[dict]:
    results, cache, seen = [], {}, set()
    for path in sorted((log_dir / "trade_plans").glob("plans_*.json"))[-30:]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["report_date"] >= report_date:
            continue
        for plan in payload["plans"]:
            if not plan.get("plan_id") or plan["plan_id"] in seen:
                continue
            seen.add(plan["plan_id"])
            ticker = plan["ticker"]
            try:
                if ticker not in cache:
                    cache[ticker] = fetch_rows(ticker)
                evaluation = evaluate_plan(plan, cache[ticker], report_date)
            except Exception as exc:
                evaluation = {"plan_id": plan["plan_id"], "execution_status": "data_unavailable", "error": type(exc).__name__}
            results.append({**evaluation, "ticker": ticker, "signal_date": plan["signal_date"]})
    return results
