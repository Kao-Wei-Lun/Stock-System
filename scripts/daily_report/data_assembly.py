"""Network data assembly for the Taiwan daily report."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from typing import Any, Callable
from .evidence import RUN, is_frozen_response, report_query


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
    run = RUN.get()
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
        coverage['report_date_coverage'] = ({**dated, 'observed_at': datetime.now(timezone.utc).isoformat(),
                                             'observed_basis': 'generation_time_sync_status'}
                                            if isinstance(dated, dict) and dated else {})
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
    if run and not screener.get('source_error') and not _screen_matches_cutoff(screener, run):
        screener = {'items': [], 'source_error': '選股來源未證實符合本次報告截止時間。'}
    momentum_screener: dict = {}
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
        if isinstance(momentum_value, dict) and (not run or _screen_matches_cutoff(momentum_value, run)):
            momentum_screener = momentum_value
    except Exception:  # noqa: BLE001 - optional momentum pool
        pass

    taifex: dict | None = None  # Legacy field now holds stock-index cards only.
    try:
        spot_path = (f'/api/reports/daily-tw/spot-reference?{report_query(run)}' if run
                     else f'/api/market/spot-reference?date={report_date}')
        taifex_value = http_json(
            base_url + spot_path,
            timeout=15,
        )
        if isinstance(taifex_value, dict) and (not run or is_frozen_response(taifex_value, run)):
            taifex = taifex_value
    except Exception:  # noqa: BLE001 - the report can render without the spot reference
        taifex = None

    # Use the same point-in-time response for the cash index and risk score.
    # Legacy snapshots can still render the index, but cannot establish its
    # contribution to the macro score without the verified reference.
    source_context = (taifex or {}).get('market_context') if run else screener.get('market_context')
    market_context = source_context if isinstance(source_context, dict) else {}
    if run and _market_inputs_changed(screener, market_context):
        screener = {'items': [], 'source_error': '選股與大盤風險的封存資料版本不同，候選待核對。'}
    if run and _market_inputs_changed(momentum_screener, market_context):
        momentum_screener = {}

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
        momentum_candidates_raw=list(momentum_screener.get('items') or []),
        market_context=market_context,
        taifex=taifex,
        structured=structured,
    )


def _screen_matches_cutoff(payload, run):
    metadata = payload.get('point_in_time') or {}
    filters = payload.get('filters') or {}
    return is_frozen_response({'report_date': filters.get('report_date'), 'cutoff': metadata.get('cutoff')}, run)


def _market_inputs_changed(screen, market_context):
    screened = screen.get('market_context') or {}
    if not isinstance(screened, dict) or 'index_references' not in screened or 'index_references' not in market_context:
        return False
    return any(screened.get(key) != market_context.get(key)
               for key in ('index_references', 'regime', 'overall_risk', 'trade_posture'))
