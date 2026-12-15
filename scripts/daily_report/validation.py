"""Structured signal persistence and 1/3/5/10-day validation orchestration."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Callable

from .classification import SIGNAL_STATUS_ORDER, signal_status_label


@dataclass(frozen=True)
class SignalValidationArtifacts:
    signal_file: Path | None
    signal_store_error: str | None
    backtest_error: str | None
    summary: dict
    latest_by_ticker: dict[str, dict]
    hit_rates_by_status: dict[str, dict]


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int = 60) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def persist_and_validate_signals(
    *,
    signal_module: Any,
    log_dir: Path,
    report_date: str,
    daily_signals: list[dict],
    base_url: str,
    fetch_price_rows: Callable[[str], list[dict]],
) -> SignalValidationArtifacts:
    signal_file: Path | None = None
    signal_store_error: str | None = None
    try:
        signal_file = signal_module.save_daily_signals(
            log_dir,
            report_date,
            daily_signals,
            meta={"source": "ai_daily_report_tw", "base_url": base_url},
        )
    except Exception as exc:  # noqa: BLE001 - report still renders with an explicit warning
        signal_store_error = str(exc)

    summary = {
        "today_signal_count": len(daily_signals),
        "lookback_signal_days": 0,
        "evaluated_signal_count": 0,
        "avg_hit_1d": None,
        "avg_hit_3d": None,
        "avg_hit_5d": None,
        "avg_hit_10d": None,
        "confirmed_uptrend_avg_return": None,
        "failed_breakout_ratio": None,
    }
    backtest_error: str | None = None
    latest_by_ticker: dict[str, dict] = {}
    hit_rates_by_status: dict[str, dict] = {}
    try:
        lookback_days = _env_int("DAILY_REPORT_SIGNAL_VALIDATION_LOOKBACK_DAYS", 20, minimum=1, maximum=60)
        fetch_limit = _env_int("DAILY_REPORT_SIGNAL_BACKTEST_FETCH_LIMIT", 240, minimum=1, maximum=1000)
        # load_signal_payloads prefers structured daily JSON and only falls back
        # to legacy Markdown for dates without a JSON artifact.
        payloads = signal_module.load_signal_payloads(
            log_dir,
            before_or_on=report_date,
            limit=lookback_days,
        )
        if fetch_limit:
            # Budget unique price fetches, not signal rows: a repeated ticker's
            # history is fetched once and all its observation dates stay usable.
            selected_tickers: set[str] = set()
            limited_payloads: list[dict] = []
            omitted = 0
            for payload in reversed(payloads):
                signals = payload.get("signals") or []
                if not isinstance(signals, list):
                    limited_payloads.append(payload)
                    continue
                limited_signals = []
                for signal in signals:
                    ticker = str(signal.get("ticker") or "").upper()
                    if ticker in selected_tickers or len(selected_tickers) < fetch_limit:
                        selected_tickers.add(ticker)
                        limited_signals.append(signal)
                    else:
                        omitted += 1
                limited_payload = dict(payload)
                limited_payload["signals"] = limited_signals
                limited_payloads.append(limited_payload)
            payloads = list(reversed(limited_payloads))
        backtests = signal_module.compute_backtests(
            payloads,
            fetch_price_rows,
            as_of_date=report_date,
        )
        summary = signal_module.summarize_backtests(
            backtests,
            today_count=len(daily_signals),
            lookback_days=lookback_days,
        )
        summary["omitted_signal_count"] = omitted if fetch_limit else 0
        latest_by_ticker = signal_module.latest_backtest_by_ticker(backtests)
        hit_rates_by_status = signal_module.hit_rate_by_status(backtests, hit_key="hit_5d")
    except Exception as exc:  # noqa: BLE001 - keep daily report generation available
        backtest_error = str(exc)

    return SignalValidationArtifacts(
        signal_file=signal_file,
        signal_store_error=signal_store_error,
        backtest_error=backtest_error,
        summary=summary,
        latest_by_ticker=latest_by_ticker,
        hit_rates_by_status=hit_rates_by_status,
    )


def performance_summary_lines(title: str, summary: dict, *, error: str | None = None) -> list[str]:
    if error:
        message = " ".join(str(error).split())[:120]
        return [title, f"- 訊號後價格驗證暫時無法計算（{message}）。", ""]

    def percentage(value):
        return f"{value:.2f}%" if isinstance(value, (int, float)) else "—"

    lines = [
        title,
        "",
        "### 按日報紀錄追蹤後續價格",
        f"- 今日候選 {summary.get('today_signal_count', 0)} 筆。近 {summary.get('lookback_signal_days', 0)} "
        f"個訊號交易日中，有 {summary.get('evaluated_signal_count', 0)} 筆具備起算價格的每日紀錄。",
        "- 以訊號日收盤價為基準，觀察後續收盤是否上漲。重複訊號可分日出現，費用、滑價及實際成交條件未計入。",
        "",
        "| 觀察期間 | 已成熟 | 尚未成熟／缺資料 | 收盤上漲占比 |",
        "|---|---:|---:|---:|",
    ]
    for days in (1, 3, 5, 10):
        samples = (summary.get("horizon_samples") or {}).get(str(days), {})
        lines.append(
            f"| {days} 日 | {samples.get('mature', '—')} | {samples.get('pending', '—')} | "
            f"{percentage(summary.get(f'avg_hit_{days}d'))} |"
        )

    invalidation = summary.get("signal_invalidation") or {}
    ratio = percentage(summary.get("failed_breakout_ratio"))
    lines.append("")
    if invalidation.get("evaluable"):
        lines.append(
            f"- 後續 10 根日 K 內收破原訊號低點或 MA20 的價格觀察比例 {ratio}"
            f"（{invalidation['reached']}／{invalidation['evaluable']} 筆可判定）。"
            f"尚待判定 {invalidation['pending']} 筆。"
        )
    elif ratio != "—":
        lines.append(f"- 舊報告的價格失效比例 {ratio}，可判定樣本數未保存。")
    if summary.get("confirmed_uptrend_avg_return") is not None:
        lines.append(f"- 已確認上升趨勢的成熟樣本，5 日平均收盤變化 {percentage(summary['confirmed_uptrend_avg_return'])}。")
    if summary.get("omitted_signal_count"):
        lines.append(f"- 本次查詢預算外有 {summary['omitted_signal_count']} 筆，統計範圍不含這些紀錄。")

    status_cohorts = summary.get("status_cohorts") or {}
    if status_cohorts:
        lines += [
            "", "#### 依當時訊號狀態分組的 5 日價格觀察", "",
            "- 每組合計歷史上標記相同訊號狀態的每日紀錄，商品類型可不同。",
            "",
            "| 訊號狀態 | 已成熟 | 尚未成熟／缺資料 | 收盤上漲占比 |",
            "|---|---:|---:|---:|",
        ]
        for status in sorted(status_cohorts, key=lambda value: (SIGNAL_STATUS_ORDER.get(value, 9), value)):
            label = signal_status_label(status) if status in SIGNAL_STATUS_ORDER else "未標記"
            outcome = status_cohorts[status].get("5", {})
            lines.append(
                f"| {label} | {outcome.get('mature', '—')} | {outcome.get('pending', '—')} | "
                f"{percentage(outcome.get('positive_price_return_pct'))} |"
            )

    independent = summary.get("independent_events")
    if isinstance(independent, dict):
        lines += [
            "", "### 可辨識的獨立型態", "",
            f"- 資料窗內首次出現 {independent.get('count', 0)} 筆，另有重複型態 {independent.get('duplicates', 0)} 筆。"
            f"無法辨識型態的 {independent.get('unknown_identity', 0)} 筆只計入每日價格觀察。",
        ]
        groups = independent.get("groups") or {}
        if groups:
            lines += [
                "- 各欄為收盤上漲占比（已成熟／尚未成熟或缺資料），統計以獨立型態為單位。",
                "",
                "| 商品／策略／盤勢 | 1 日 | 3 日 | 5 日 | 10 日 |",
                "|---|---:|---:|---:|---:|",
            ]
            labels = {
                "stock_compression_breakout": "收斂突破",
                "stock_trend_pullback": "趨勢拉回",
                "risk_off": "風險趨避",
                "risk_on": "風險偏好",
                "unknown": "未標記",
                "legacy_unknown": "未標記",
            }
            for group, horizons in sorted(groups.items()):
                label = "／".join(labels.get(part, part) for part in group.split(" / "))
                cells = [" ".join(label.split()).replace("|", "｜")]
                for days in (1, 3, 5, 10):
                    outcome = horizons.get(str(days), {})
                    share = percentage(outcome.get("positive_price_return_pct"))
                    cells.append(f"{share}（{outcome.get('mature', '—')}／{outcome.get('pending', '—')}）")
                lines.append("| " + " | ".join(cells) + " |")
    return lines + [""]
