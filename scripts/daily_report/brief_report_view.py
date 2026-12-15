"""Render the short delivery body from the frozen cash-market report evidence."""

from __future__ import annotations

from datetime import date, datetime
from html import escape, unescape
import re
from zoneinfo import ZoneInfo

from .evidence import breadth_summary, minute_scope_summary, research_progress_summary
from .security_names import security_label
from .trade_plans import valid_long_thresholds


_TAIPEI = ZoneInfo("Asia/Taipei")
_HORIZONS = ("1", "3", "5", "10")
_CASH_STOCK = re.compile(r"(?!00)\d{4}[A-Z]?\.TW(?:O)?\Z", re.ASCII)
_RISK_NOTICE = "風險提醒：研究清單僅供觀察。缺資料或條件未確認時不追價。留意跳空、流動性與交易成本。"
_ATTACHMENT = "請開啟本信的完整報告 HTML 附件。"
_ATTACHMENT_DETAILS = "附有個股、ETF、基金與 REIT 明細、事件來源與資料診斷。"


def _day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _date_labels(context):
    day = _day(context.get("report_date"))
    weekdays = "一二三四五六日"
    date_label = f"{day:%Y/%m/%d}（{weekdays[day.weekday()]}）" if day else "交易日期待核對"
    evidence = context.get("evidence_contract") or {}
    cutoff_label = "分析截止待核對"
    try:
        cutoff = datetime.fromisoformat(evidence.get("analysis_cutoff") or "")
        if cutoff.tzinfo is not None:
            cutoff = cutoff.astimezone(_TAIPEI)
            if cutoff.date() == day:
                cutoff_label = f"分析截止 {cutoff:%H:%M}（台北）"
    except (TypeError, ValueError):
        pass
    research = context.get("afterhours_research_context") or {}
    targets = set()
    for plan in research.get("watch_plans") or []:
        if not day or not isinstance(plan, dict) or plan.get("report_date") != day.isoformat():
            continue
        target = _day(plan.get("target_session"))
        if target and target > day:
            targets.add(target)
    next_session = f"{next(iter(targets)):%m/%d}" if len(targets) == 1 else "下一交易日"
    return date_label, f"{cutoff_label} · 供 {next_session} 現貨觀察"


def _market_summary(context, markdown):
    readings = []
    if markdown:
        from .full_report_view import cash_index_reading

        quote = cash_index_reading(markdown)
        if quote:
            close, change_pct = quote
            percent = f"{change_pct:+.2f}%".replace("-", "−")
            readings.append(f"加權指數 {percent}（{close:,.2f} 點）。")
    market = context.get("market_context") or {}
    regime = {
        "mixed": "盤勢多空分歧",
        "neutral": "盤勢偏中性",
        "trend_supportive": "盤勢偏向支持既有趨勢",
        "risk_off": "風險模型偏防守",
    }.get(market.get("regime"))
    risk = {"low": "風險偏低", "medium": "風險中等", "high": "風險偏高"}.get(market.get("overall_risk"))
    status = "，".join(word for word in (regime, risk) if word)
    if status:
        readings.append(f"{status}。")
    elif market.get('risk_input_status') in {'partial', 'unavailable'}:
        readings.append('整體風險待核對。')
    return " ".join(readings) or "大盤現貨與市場風險資料待核對。"


def _data_summary(context):
    quality = context.get("data_quality") or {}
    price_status = next((
        row for row in context.get("source_completeness") or []
        if (isinstance(row, dict) and row.get("name") in ("日K", "日 K")
            and row.get("target_date") == context.get("report_date")
            and row.get("status") in ("available", "partial"))
    ), {})
    valid, expected = _count(price_status.get("valid")), _count(price_status.get("expected"))
    if expected and valid is not None and valid <= expected:
        suffix = "檔普通股就緒" if valid == expected and quality.get("degraded") is False else "檔普通股有效"
        daily = f"日 K {valid:,}／{expected:,} {suffix}。"
    else:
        daily = "普通股日 K 就緒狀態待核對。"
    minutes = minute_scope_summary(context)
    return [daily, minutes] if minutes else [daily]


def qualified_observation_plans(context: dict) -> list[dict] | None:
    """Return de-duplicated eligible stock plans, or None when scope is unverified."""
    plans = context.get("observation_plans")
    quality = context.get("data_quality") or {}
    report_date = context.get("report_date")
    if (not isinstance(plans, list) or not plans or quality.get("degraded") is not False
            or not _day(report_date) or not all(isinstance(plan, dict) for plan in plans)):
        return None

    current_plans = [plan for plan in plans if plan.get("signal_date") == report_date]
    if not current_plans:
        return None
    eligible = {}
    for plan in current_plans:
        ticker = plan.get("ticker")
        if (isinstance(ticker, str) and _CASH_STOCK.fullmatch(ticker)
                and plan.get("instrument_type") in (None, "個股", "stock", "common_stock")
                and plan.get("plan_id") and plan.get("execution_status") == "pending_trigger"
                and valid_long_thresholds(plan.get("stop_price"), plan.get("entry_trigger"), plan.get("max_entry_price"))):
            eligible.setdefault(ticker, plan)
    return list(eligible.values())


def _watch_summary(context):
    eligible = qualified_observation_plans(context)
    if eligible is None:
        lines = ["日 K 研究資料待核對，合格計畫不可判定。"]
    elif eligible:
        labels = [unescape(security_label(plan, context)) for plan in eligible[:3]]
        listing = "前 3 檔：" if len(eligible) > 3 else ""
        lines = [f"日 K 研究符合觀察條件 {len(eligible):,} 檔。{listing}{'、'.join(labels)}。"]
        first = eligible[0]
        if len(eligible) == 1:
            lines.append(f"計畫觸發價 {first['entry_trigger']:,.2f}，追價上限 {first['max_entry_price']:,.2f}，"
                         f"計畫失效價 {first['stop_price']:,.2f}。")
    else:
        lines = ["日 K 研究尚無合格計畫（0 檔）。"]
    progress = (context.get("afterhours_research_context") or {}).get("observation_progress") or {}
    research = research_progress_summary(context)
    if research:
        reasons = {
            "daily_price_basis_unverified": "日 K 價格基準待核對",
            "minute_dataset_incomplete": "分鐘資料不齊",
            "sector_cohort_unverified": "產業樣本待核對",
            "daily_source_unverified": "日 K 來源待核對",
            "benchmark_missing": "比較指數不足",
            "baseline_features_unavailable": "策略對照證據不足",
        }
        blocked = [
            (_count(value) or 0, reasons[key])
            for key, value in (progress.get("blocked_reasons") or {}).items()
            if key in reasons
        ]
        leading = [name for count, name in sorted(blocked, reverse=True) if count > 0][:2]
        if leading:
            research += f"常見卡關原因為{'、'.join(leading)}。"
        lines.append(research)
    return lines


def _theme_summary(context):
    for theme in context.get("theme_rotation") or []:
        if not isinstance(theme, dict):
            continue
        label = theme.get("theme")
        count, volume, breakout = (_count(theme.get(field)) for field in ("count", "volume_count", "breakout_count"))
        if not label or not count or count < 2 or not volume or not breakout or volume > count or breakout > count:
            continue
        label = str(label).replace("/", "／")
        if volume == breakout == count:
            return f"{label} 量能放大。主題雷達的 {count:,} 檔樣本均出現量能放大及突破或轉強型態，保留在研究清單。"
        return f"{label}的 {count:,} 檔雷達樣本中，{volume:,} 檔量能放大、{breakout:,} 檔出現突破或轉強型態。"
    return "本次封存未呈現可摘要的主題量價證據。"


def _validation_summary(context):
    summary = context.get("signal_backtest_summary") or {}
    samples = summary.get("horizon_samples") or {}
    mature = [_count((samples.get(day) or {}).get("mature")) for day in _HORIZONS]
    if any(value is None for value in mature):
        return "1／3／5／10 日訊號的已成熟樣本數待核對。"
    days = _count(summary.get("lookback_signal_days"))
    scope = f"近 {days:,} 個訊號交易日中，" if days else ""
    counts = "／".join(f"{value:,}" for value in mature)
    return f"{scope}1／3／5／10 日各有 {counts} 筆已可驗證收盤後價格表現。"


def render_report_brief(*, title: str, context: dict, markdown: str = "") -> tuple[str, str]:
    """Return plain and HTML body text. The full report is a separate HTML attachment."""
    date_label, subtitle = _date_labels(context)
    breadth = breadth_summary(context)
    changes = [breadth] if breadth else []
    changes.append(_theme_summary(context))
    sections = (
        ("今晚結論", [_market_summary(context, markdown), *_data_summary(context)]),
        ("明日優先觀察", _watch_summary(context)),
        ("盤面與族群", changes),
        ("後續驗證", [_validation_summary(context)]),
    )
    plain = "\n\n".join((
        f"{title}\n{date_label}\n{subtitle}",
        *("\n".join((heading, *lines)) for heading, lines in sections),
        f"{_ATTACHMENT}\n{_ATTACHMENT_DETAILS}",
        _RISK_NOTICE,
    ))
    blocks = []
    for index, (heading, lines) in enumerate(sections):
        style = "margin:0 0 16px"
        if index == 1:
            style += ";padding:13px 14px;background:#f0f7f5;border-left:4px solid #367567;border-radius:8px"
        paragraphs = []
        for line_index, line in enumerate(lines):
            text = escape(line)
            if index == 1 and not line_index:
                text = f"<strong>{text}</strong>"
            size = 14 if line_index or index == 3 else 15
            paragraphs.append(f'<p style="margin:{6 if line_index else 0}px 0 0;color:#405965;font-size:{size}px">{text}</p>')
        blocks.append(
            f'<section style="{style}"><h2 style="margin:0 0 4px;font-size:19px;line-height:1.4">{heading}</h2>'
            f'{"".join(paragraphs)}</section>'
        )
    html = f"""<!doctype html>
<html lang="zh-Hant">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title></head>
<body style="margin:0;background:#eef3f5;color:#182d39;font-family:'Microsoft JhengHei','PingFang TC',sans-serif;font-size:15px;line-height:1.65">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#eef3f5">
<tr><td align="center" style="padding:16px 12px 24px">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:620px;background:#fff;border:1px solid #d9e3e8;border-radius:12px;text-align:left">
<tr><td style="background:#122c3d;color:#fff;padding:21px 20px 17px;border-radius:11px 11px 0 0">
<p style="margin:0;color:#c7dce5;font-size:13px">{escape(date_label)}</p>
<h1 style="margin:3px 0 2px;font-size:28px;line-height:1.25">台股盤後摘要</h1>
<p style="margin:0;color:#c7dce5;font-size:13px">{escape(subtitle)}</p>
</td></tr>
<tr><td style="padding:18px 20px">
{"".join(blocks)}
<p style="margin:12px 0 2px;padding:12px 13px;color:#123e37;background:#f0f7f5;border-radius:8px"><strong>{_ATTACHMENT}</strong></p>
<p style="margin:0;color:#405965;font-size:13px">{_ATTACHMENT_DETAILS}</p>
</td></tr>
<tr><td style="padding:10px 20px 12px;background:#f5f8f9;border-top:1px solid #dce6e9;border-radius:0 0 11px 11px;color:#405965;font-size:13px">{_RISK_NOTICE}</td></tr>
</table>
</td></tr></table>
</body></html>"""
    return plain, html
