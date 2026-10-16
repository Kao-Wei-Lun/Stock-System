"""Network data assembly for the Taiwan daily report."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import os
from typing import Any, Callable
from .evidence import RUN


@dataclass(frozen=True)
class DailyReportSourceData:
    coverage: dict
    history_status: dict
    status_counts: Counter
    screener: dict
    momentum_candidates_raw: list
    market_context: dict
    taifex: dict | None
    structured: dict


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int = 500) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def assemble_source_data(
    *,
    base_url: str,
    report_date: str,
    http_json: Callable[..., object],
) -> DailyReportSourceData:
    """Fetch required sources fail-fast and optional sources independently."""
    screener_limit = _env_int("DAILY_REPORT_SCREENER_LIMIT", 200, minimum=20, maximum=500)
    momentum_limit = _env_int("DAILY_REPORT_MOMENTUM_SCREENER_LIMIT", 350, minimum=20, maximum=500)
    coverage_value = http_json(f"{base_url}/api/tw/universe/coverage?interval=1d", timeout=30)
    history_value = http_json(
        f"{base_url}/api/tw/history/status?interval=1d&limit=5000",
        timeout=60,
    )
    coverage = coverage_value if isinstance(coverage_value, dict) else {}
    try:
        dated = http_json(f"{base_url}/api/tw/universe/analysis-coverage?interval=1d&date={report_date}", timeout=30)
        coverage['report_date_coverage'] = dated if isinstance(dated, dict) else {}
    except Exception:
        coverage['report_date_coverage'] = {}
    history_status = history_value if isinstance(history_value, dict) else {}
    status_counts = Counter(
        item.get("status")
        for item in history_status.get("items") or []
        if isinstance(item, dict) and item.get("status") is not None
    )

    try:
        screener_value = http_json(
            f"{base_url}/api/screener/run",
            method="POST",
            json_body={
                "filters": {
                    'report_date':report_date,
                    'analysis_cutoff':(RUN.get() or {}).get('analysis_cutoff',report_date+'T19:30:00+08:00'),
                    "market": "TW",
                    "setup_type": "accumulation",
                    "sort_by": "accumulation_score",
                    "limit": screener_limit,
                }
            },
            timeout=180,
        )
    except Exception as exc:
        # Preserve the report schema, but never replace failed screening with
        # an unrelated scoring formula or describe an empty scan as success.
        screener_value = {"items": [], "source_error": f"選股來源不可用：{type(exc).__name__}"}
    screener = screener_value if isinstance(screener_value, dict) else {}
    market_context = screener.get("market_context")
    if not isinstance(market_context, dict):
        market_context = {}

    momentum_candidates_raw: list = []
    try:
        momentum_value = http_json(
            f"{base_url}/api/screener/run",
            method="POST",
            json_body={
                "filters": {
                    'report_date':report_date,
                    'analysis_cutoff':(RUN.get() or {}).get('analysis_cutoff',report_date+'T19:30:00+08:00'),
                    "market": "TW",
                    "setup_type": "any",
                    "sort_by": "score",
                    "limit": momentum_limit,
                }
            },
            timeout=180,
        )
        if isinstance(momentum_value, dict):
            momentum_candidates_raw = list(momentum_value.get("items") or [])
    except Exception:  # noqa: BLE001 - optional momentum pool
        momentum_candidates_raw = []

    taifex: dict | None = None  # Legacy field now holds stock-index cards only.
    try:
        taifex_value = http_json(
            f"{base_url}/api/market/spot-reference?date={report_date}",
            timeout=15,
        )
        taifex = taifex_value if isinstance(taifex_value, dict) else None
    except Exception:  # noqa: BLE001 - report can render without TAIFEX
        taifex = None

    structured: dict[str, Any] = {
        "futures": {"items": []},
        "options": {"items": []},
    }
    # Keep the source container compatible; daily reports no longer fetch derivatives.

    return DailyReportSourceData(
        coverage=coverage,
        history_status=history_status,
        status_counts=status_counts,
        screener=screener,
        momentum_candidates_raw=momentum_candidates_raw,
        market_context=market_context,
        taifex=taifex,
        structured=structured,
    )
