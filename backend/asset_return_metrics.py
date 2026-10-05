"""Cash-flow-aware research returns using existing dated portfolio valuations."""
from datetime import date
import math


def cash_flow_adjusted_metrics(series):
    result = {"twr_pct": None, "twr_max_drawdown_pct": None, "mwr_period_pct": None,
              "mwr_annualized_pct": None, "benchmark_total_return_pct": None,
              "return_method": "valuation_interval_end_cashflow_v1", "return_warnings": []}
    warnings = result["return_warnings"]
    warnings.append("以估值日末發生外部現金流近似計算；缺少流入流出當下估值，非精確日內TWR。")
    warnings.append("尚未提供含息基準序列，不能判斷超額報酬。")
    if len(series) < 2:
        warnings.append("估值樣本不足。")
        return result
    try:
        dates = [date.fromisoformat(p['date']) for p in series]
        values = [float(p['total_asset_value_base']) for p in series]
        flows = [float(p['net_flow_base']) for p in series]
        if dates != sorted(set(dates)) or any(not math.isfinite(v) for v in values + flows):
            raise ValueError()
        if any(p.get('quote_gap_count', 0) for p in series):
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        warnings.append("日期、估值或現金流資料無效／缺漏，停止計算調整報酬。")
        return result
    unit_value = peak = 1.0
    max_drawdown = 0.0
    valid_twr = True
    dated_flows = [(dates[0], -values[0])]
    for i in range(1, len(series)):
        flow = flows[i] - flows[i - 1]
        dated_flows.append((dates[i], -flow))
        if values[i - 1] <= 0 or values[i] - flow < 0:
            valid_twr = False
        if valid_twr:
            unit_value *= (values[i] - flow) / values[i - 1]
            peak = max(peak, unit_value)
            max_drawdown = min(max_drawdown, unit_value / peak - 1)
    if valid_twr and math.isfinite(unit_value):
        result.update(twr_pct=round((unit_value - 1) * 100, 4),
                      twr_max_drawdown_pct=round(max_drawdown * 100, 4))
    else:
        warnings.append("期間存在零／負基期資產，無法連乘時間加權報酬。")
    dated_flows.append((dates[-1], values[-1]))
    # Consolidate same-day flows before sign checks; multiple sign changes may
    # imply multiple IRRs. Report unavailable rather than selecting one root.
    grouped = {}
    for day, cash in dated_flows:
        grouped[day] = grouped.get(day, 0) + cash
    cashflows = [(day, cash) for day, cash in sorted(grouped.items()) if abs(cash) > 1e-10]
    signs = [1 if cash > 0 else -1 for _, cash in cashflows]
    changes = sum(a != b for a, b in zip(signs, signs[1:]))
    days = (dates[-1] - dates[0]).days
    if changes != 1 or not cashflows or cashflows[0][1] >= 0 or cashflows[-1][1] <= 0 or days <= 0:
        warnings.append("資金流缺少可解條件或可能多重解，MWR不提供數值。")
        return result
    # Solve in log growth over the whole period, not annual rates; this avoids
    # unstable annualization for short histories. Bounds are deliberately finite.
    def npv(log_growth):
        return sum(cash * math.exp(-log_growth * (day - dates[0]).days / days) for day, cash in cashflows)
    low, high = -20.0, 20.0
    if npv(low) * npv(high) > 0:
        warnings.append("MWR在合理數值範圍內無解。")
        return result
    for _ in range(120):
        mid = (low + high) / 2
        if npv(mid) > 0:
            low = mid
        else:
            high = mid
    growth = (low + high) / 2
    result['mwr_period_pct'] = round(math.expm1(growth) * 100, 4)
    if days >= 365:
        result['mwr_annualized_pct'] = round(math.expm1(growth * 365 / days) * 100, 4)
    else:
        warnings.append("觀測未滿365日，顯示期間MWR，不外推年化報酬。")
    return result
