from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
import os
import re
import socket
import smtplib
import sys
import time
from email.message import EmailMessage
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from ai_daily_report_tw import (
    _http_json,
    _now_tw,
    _sanitize_codex_analysis_text,
    build_report,
    check_api,
)
try:
    from daily_report.delivery import build_delivery_bodies
    from daily_report.afterhours import report_memo, uses_evidence_memo
    from daily_report.decision import snapshot_id
except ImportError:  # pragma: no cover - supports importing as scripts.send_daily_tw_report_email
    from scripts.daily_report.delivery import build_delivery_bodies
    from scripts.daily_report.afterhours import report_memo, uses_evidence_memo
    from scripts.daily_report.decision import snapshot_id
from email_delivery import (
    build_message as _shared_build_message,
    load_smtp_config as _shared_smtp_config,
    send_with_smtp as _shared_send_with_smtp,
    smtp_attempts as _shared_smtp_attempts,
    smtp_failure_message as _shared_smtp_failure_message,
    socket_probe as _shared_socket_probe,
)
from tw_trading_calendar import calendar, skip_closed_report
from report_validation import validate_daily_tw_report_sections
from report_delivery_state import (
    ReportBusy, claim_delivery, content_hash, delivery_status, mark_sent, report_run_guard,
)


def _snapshot_manifest(report_date):
    return PROJECT_ROOT / 'log' / f'report_snapshot_{report_date}.json'


def _context_path(report_date: str) -> Path:
    return PROJECT_ROOT / 'log' / f'codex_report_context_{report_date}.json'


def _freeze_snapshot(report_date, preview):
    context_text = _context_path(report_date).read_text(encoding='utf-8')
    context = json.loads(context_text)
    if not context.get('snapshot_id'):
        raise RuntimeError('資料快照未建立，不能交給AI產製正式報告。')
    if context.get('report_date') != report_date or context['snapshot_id'] not in preview:
        raise RuntimeError('新預覽與資料快照不同步，不能沿用舊快照。')
    _write_text(_context_preview_path(report_date), preview)
    manifest = {'snapshot_id': context['snapshot_id'], 'context_sha256': content_hash(context_text),
                'preview_sha256': content_hash(preview), 'report_date': report_date,
                'analysis_cutoff': (context.get('evidence_contract') or {}).get('analysis_cutoff')}
    _write_text(_snapshot_manifest(report_date), json.dumps(manifest, ensure_ascii=False, indent=2))


def _read_verified_snapshot(report_date, *, preview=None):
    manifest = json.loads(_snapshot_manifest(report_date).read_text(encoding='utf-8'))
    context_text = _context_path(report_date).read_text(encoding='utf-8')
    if content_hash(context_text) != manifest['context_sha256']:
        raise RuntimeError('AI資料快照已變更，請重新產製分析。')
    if preview is None:
        preview = _context_preview_path(report_date).read_text(encoding='utf-8')
    if content_hash(preview) != manifest['preview_sha256']:
        raise RuntimeError('預覽報告與資料快照不一致。')
    context = json.loads(context_text)
    if (manifest.get('report_date') != report_date or context.get('report_date') != report_date
            or context.get('snapshot_id') != manifest['snapshot_id']):
        raise RuntimeError('快照日期或識別碼不符，拒絕混用不同資料版本。')
    return context


def _verify_snapshot(report_date, analysis, *, preview=None):
    context = _read_verified_snapshot(report_date, preview=preview)
    if analysis.partition('\n')[0] != f"<!-- snapshot_id: {context['snapshot_id']} -->":
        raise RuntimeError('AI分析缺少正確snapshot_id，拒絕混用不同資料版本。')
    return context


def _prior_frozen_cutoff(report_date):
    path = _snapshot_manifest(report_date)
    if not path.exists():
        return None
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if manifest.get('report_date') != report_date:
        raise RuntimeError('已凍結報告的日期不符，請先核對快照紀錄。')
    if manifest.get('analysis_cutoff'):
        return manifest['analysis_cutoff']
    context_path = _context_path(report_date)
    if context_path.exists():
        frozen = context_path.read_text(encoding='utf-8')
        if content_hash(frozen) == manifest.get('context_sha256'):
            cutoff = (json.loads(frozen).get('evidence_contract') or {}).get('analysis_cutoff')
            if cutoff:
                return cutoff
    return report_date + 'T19:30:00+08:00'


def _configure_console_encoding() -> None:
    """Keep Windows console logging from failing on Traditional Chinese text."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


_configure_console_encoding()


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _bool_env(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _float_env(name: str, default: float) -> float:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


@dataclass
class DataReadiness:
    ready: bool
    timed_out: bool
    expected_date: str
    checked_at: str
    api_ok: bool
    running_count: int | None
    pending_count: int | None
    taifex_resolved_date: str | None
    kline_newest_latest_date: str | None
    chip_resolved_date: str | None
    stock_kline_ready_pct: float
    stock_kline_latest_covered_count: int
    stock_kline_universe_count: int
    reasons: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    stock_kline_raw_ready_pct: float | None = None
    stock_kline_no_trade_count: int = 0
    stock_kline_required_count: int = 0
    stock_kline_exclusion_counts: dict = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"ready={self.ready} expected={self.expected_date} api_ok={self.api_ok} "
            f"kline={self.kline_newest_latest_date} chip={self.chip_resolved_date} "
            f"taifex={self.taifex_resolved_date} running={self.running_count} "
            f"pending={self.pending_count} stock_kline={self.stock_kline_ready_pct:.2f}% "
            f"verified_no_trade={self.stock_kline_no_trade_count} exclusions={self.stock_kline_exclusion_counts}"
        )


def _expected_latest_date(report_date: str) -> str:
    return calendar.previous_or_same(report_date)


def _items_count(payload: object) -> int | None:
    if not isinstance(payload, dict):
        return None
    items = payload.get("items")
    if isinstance(items, list):
        return len(items)
    total = payload.get("count")
    try:
        return int(total)
    except (TypeError, ValueError):
        return None


def _as_date_text(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    match = re.match(r"^\d{4}-\d{2}-\d{2}", text)
    return match.group(0) if match else text


def _as_float(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _as_int(value: object) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _fetch_json(base_url: str, path: str, errors: list[str]) -> object | None:
    try:
        return _http_json(f"{base_url}{path}", timeout=30)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{path}: {type(exc).__name__}: {exc}")
        return None


def _fetch_analysis_coverage_direct(interval: str, errors: list[str], target_date: str) -> object | None:
    """Fallback used when a stale running API still has a broken readiness route."""
    backend_dir = PROJECT_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))

    async def _load() -> object:
        from database import Database  # Do not share a pool across asyncio.run calls.

        db = Database()
        try:
            # A stalled fallback must not bypass the report wait deadline forever.
            async with asyncio.timeout(45):
                await db.connect()
                return await db.get_tw_analysis_kline_coverage(interval, target_date=target_date)
        finally:
            await asyncio.wait_for(db.close(), timeout=5)

    try:
        return asyncio.run(_load())
    except Exception as exc:  # noqa: BLE001
        errors.append(f"direct analysis coverage fallback: {type(exc).__name__}: {exc}")
        return None


def check_data_readiness(
    *,
    base_url: str,
    report_date: str,
    min_stock_kline_ready_pct: float,
) -> DataReadiness:
    base = base_url.rstrip("/")
    expected_date = _expected_latest_date(report_date)
    checked_at = _now_tw().isoformat()
    errors: list[str] = []
    reasons: list[str] = []

    health = _fetch_json(base, "/api/health", errors)
    analysis_errors: list[str] = []
    analysis_coverage = _fetch_json(base, f"/api/tw/universe/analysis-coverage?interval=1d&date={expected_date}", analysis_errors)
    if not isinstance(analysis_coverage, dict) or analysis_coverage.get('coverage_basis') != 'validated_target_date':
        analysis_coverage = _fetch_analysis_coverage_direct("1d", analysis_errors, expected_date)
    if not isinstance(analysis_coverage, dict):
        errors.extend(analysis_errors)
    diagnostic_errors = []
    running = _fetch_json(base, "/api/tw/history/status?interval=1d&status=running&limit=5000", diagnostic_errors)
    pending = _fetch_json(base, "/api/tw/history/status?interval=1d&status=pending&limit=5000", diagnostic_errors)
    chips = _fetch_json(base, f"/api/tw/chips/coverage?date={expected_date}", errors)

    api_ok = isinstance(health, dict) and str(health.get("status") or "").lower() == "ok"
    running_count = _items_count(running)
    pending_count = _items_count(pending)
    analysis_payload = analysis_coverage if isinstance(analysis_coverage, dict) else {}
    kline_newest = _as_date_text(analysis_payload.get("newest_latest_date") if isinstance(analysis_coverage, dict) else None)
    taifex_date = None  # Legacy result field retained; stock reports do not wait on derivatives.
    chip_raw_date = None
    if isinstance(chips, dict):
        chip_raw_date = chips.get("resolved_date") or chips.get("latest_date")
    chip_date = _as_date_text(chip_raw_date)
    stock_pct = 0.0
    stock_latest_count = 0
    stock_universe_count = 0
    if isinstance(analysis_coverage, dict):
        stock_pct = _as_float(analysis_coverage.get("report_ready_coverage_pct", analysis_coverage.get("latest_coverage_pct")))
        stock_latest_count = _as_int(
            analysis_coverage.get("latest_covered_count")
        )
        stock_universe_count = _as_int(analysis_coverage.get("universe_count"))

    if not api_ok:
        reasons.append("API health is not ok")
    # Historical jobs (including ETFs) are diagnostic, not evidence about this report date.
    if not isinstance(analysis_coverage, dict) or analysis_coverage.get('target_date') != expected_date or analysis_coverage.get('coverage_basis') != 'validated_target_date':
        reasons.append(f"Kline coverage is not verified for report date {expected_date}")
    if chip_date != expected_date:
        reasons.append(f"Chip date is {chip_date}, expected {expected_date}")
    if isinstance(chips, dict):
        sources = chips.get('source_counts') or {}
        if not all(_as_int(sources.get(source)) > 0 for source in ('twse_t86', 'tpex_3itrade_hedge')):
            reasons.append('Chip data must include both TWSE and TPEX official sources')
    if stock_universe_count <= 0:
        reasons.append('Analysis stock universe is empty')
    if analysis_payload.get('status_conflicts'):
        reasons.append('Official trading status conflicts with valid daily prices; review required')
    if stock_pct < min_stock_kline_ready_pct:
        reasons.append(f"Analysis stock Kline coverage is {stock_pct:.2f}%, expected >= {min_stock_kline_ready_pct:.2f}%")

    return DataReadiness(
        ready=not reasons and not errors,
        timed_out=False,
        expected_date=expected_date,
        checked_at=checked_at,
        api_ok=api_ok,
        running_count=running_count,
        pending_count=pending_count,
        taifex_resolved_date=taifex_date,
        kline_newest_latest_date=kline_newest,
        chip_resolved_date=chip_date,
        stock_kline_ready_pct=stock_pct,
        stock_kline_latest_covered_count=stock_latest_count,
        stock_kline_universe_count=stock_universe_count,
        stock_kline_raw_ready_pct=_as_float(analysis_payload.get('latest_coverage_pct')),
        stock_kline_no_trade_count=_as_int(analysis_payload.get('verified_no_trade_count')),
        stock_kline_required_count=_as_int(analysis_payload.get('required_traded_count', stock_universe_count)),
        stock_kline_exclusion_counts=analysis_payload.get('exclusion_counts') or {},
        reasons=reasons,
        errors=errors,
    )


def wait_for_data_ready(
    *,
    base_url: str,
    report_date: str,
    timeout_minutes: float,
    check_interval_seconds: float,
    min_stock_kline_ready_pct: float,
    progress_path: Path | None = None,
) -> DataReadiness:
    deadline = time.monotonic() + max(0.0, timeout_minutes) * 60.0
    interval = max(1.0, check_interval_seconds)

    while True:
        print(f"Checking report data for {report_date}...", flush=True)
        readiness = check_data_readiness(
            base_url=base_url,
            report_date=report_date,
            min_stock_kline_ready_pct=min_stock_kline_ready_pct,
        )
        if progress_path is not None:
            _write_text(progress_path, json.dumps(asdict(readiness), ensure_ascii=False, indent=2))
        print(f"Data readiness check: {readiness.summary()}", flush=True)
        if readiness.ready:
            print("Data readiness satisfied; generating report.")
            return readiness

        if readiness.reasons:
            print("Not ready: " + "; ".join(readiness.reasons))
        if readiness.errors:
            print("Readiness check errors: " + "; ".join(readiness.errors))

        remaining = deadline - time.monotonic()
        if timeout_minutes <= 0 or remaining <= 0:
            print("Data readiness wait timed out; formal report generation must stop.")
            return replace(readiness, timed_out=True)

        sleep_seconds = min(interval, max(1.0, remaining))
        print(f"Waiting {sleep_seconds:.0f}s before next readiness check.", flush=True)
        time.sleep(sleep_seconds)


def _smtp_config() -> dict[str, object]:
    return _shared_smtp_config()


def _smtp_attempts(config: dict[str, object]) -> list[dict[str, object]]:
    return _shared_smtp_attempts(config)


def _socket_probe(host: str, port: int) -> str:
    return _shared_socket_probe(host, port)


def _send_with_smtp(message: EmailMessage, config: dict[str, object]) -> None:
    _shared_send_with_smtp(message, config)


def _smtp_failure_message(errors: list[tuple[dict[str, object], BaseException]]) -> str:
    return _shared_smtp_failure_message(errors)


def _build_message(*, sender: str, to: str, subject: str, plain_text: str, html_text: str,
                   html_attachment: tuple[str, str] | None = None) -> EmailMessage:
    return _shared_build_message(sender=sender, to=to, subject=subject, plain_text=plain_text,
                                 html_text=html_text, html_attachment=html_attachment)


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _publish_presentation(path: Path, payload: dict) -> None:
    """Publish both compact bodies as one unit, with the canonical archive hashes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _context_preview_path(report_date: str) -> Path:
    return PROJECT_ROOT / "log" / f"ai_daily_tw_report_{report_date}.context-preview.md"


def _codex_analysis_path(report_date: str) -> Path:
    return PROJECT_ROOT / "log" / f"codex_ai_analysis_{report_date}.md"


def _report_from_context_preview(
    report_date: str, *, require_snapshot=False
) -> tuple[str | None, str | None, dict | None]:
    """Reuse context-only output for the final automation send step."""

    preview_path = _context_preview_path(report_date)
    analysis_path = _codex_analysis_path(report_date)
    if not preview_path.exists() or not analysis_path.exists():
        if require_snapshot:
            raise RuntimeError('正式排程報告缺少預覽或AI分析，不可重新抓資料替代。')
        return None, None, None

    preview = preview_path.read_text(encoding="utf-8")
    raw_analysis = analysis_path.read_text(encoding="utf-8").strip()
    has_snapshot = require_snapshot or _snapshot_manifest(report_date).exists()
    if has_snapshot:
        report_context = _verify_snapshot(report_date, raw_analysis, preview=preview)
    else:
        context_path = _context_path(report_date)
        report_context = json.loads(context_path.read_text(encoding='utf-8')) if context_path.exists() else {}
    analysis_status = ''
    if uses_evidence_memo(report_context):
        selection = report_memo(raw_analysis, report_context)
        analysis = selection.render()
        analysis_status = f' | AI status={selection.status}, facts={len(selection.lines)}'
    else:
        analysis, _removed_sections = _sanitize_codex_analysis_text(raw_analysis)
    if not analysis:
        if has_snapshot:
            raise RuntimeError('AI分析內容為空，拒絕重新生成不同版本的報告。')
        return None, None, None

    start = preview.find("## 1A)")
    if start < 0:
        if require_snapshot:
            raise RuntimeError('固定預覽缺少AI章節。')
        return None, f"Context preview exists but section 1A was not found: {preview_path}", None
    next_heading = preview.find("\n## 1B)", start)
    if next_heading < 0:
        next_heading = preview.find("\n## 2)", start)
    if next_heading < 0:
        if require_snapshot:
            raise RuntimeError('固定預覽缺少AI後續章節。')
        return None, f"Context preview exists but section 1B/2 was not found after 1A: {preview_path}", None

    section = (
        "## 1A) Codex/AI 綜合分析\n"
        "- 來源：本次資料快照與 Codex 自動化分析。\n\n"
        + analysis
        + "\n\n"
    )
    report = preview[:start] + section + preview[next_heading + 1 :]
    return report, f"Reused context preview: {preview_path}{analysis_status}", report_context if has_snapshot else None


def _context_for_generated_report(report_date: str, markdown: str) -> dict | None:
    """Use a generated context only when this report carries its exact identity."""
    match = re.search(r'^- 資料日期：[^\n]+；快照：`([0-9a-f]{64})`。$', markdown, re.MULTILINE)
    if not match:
        return None
    context = json.loads(_context_path(report_date).read_text(encoding="utf-8"))
    if (context.get("report_date") != report_date or context.get("snapshot_id") != match[1]
            or snapshot_id(context) != match[1]):
        raise RuntimeError("報告與新產製的資料快照不一致。")
    return context


def _recipient_list(to: str) -> list[str]:
    return [part.strip() for part in to.replace(";", ",").split(",") if part.strip()]


def _backend_email_url(base_url: str) -> str:
    explicit = os.environ.get("DAILY_REPORT_BACKEND_EMAIL_URL", "").strip()
    if explicit:
        return explicit
    return f"{base_url.rstrip('/')}/api/reports/daily-tw/email"


def _send_via_backend_email_api(*, base_url: str, report_date: str, to: str, subject: str,
                                markdown: str, html: str) -> dict[str, object]:
    payload = {
        "report_date": report_date,
        "to": _recipient_list(to),
        "subject": subject,
        "markdown_sha256": content_hash(markdown),
        "html_sha256": content_hash(html),
    }
    if not payload["to"]:
        raise RuntimeError("Missing recipient. Set DAILY_REPORT_EMAIL_TO or pass --to.")

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        _backend_email_url(base_url),
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    token = os.environ.get("REPORT_EMAIL_API_TOKEN", "").strip()
    if token:
        request.add_header("X-Report-Email-Token", token)

    try:
        with urlopen(request, timeout=120) as response:
            text = response.read().decode("utf-8")
            result = json.loads(text) if text else {}
            if result.get('status') != 'sent':
                raise RuntimeError('後端未確認寄送成功。')
            return result
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Backend email API failed: HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Backend email API unavailable: {exc.reason}") from exc


def main() -> int:
    _load_dotenv(PROJECT_ROOT / ".env")

    parser = argparse.ArgumentParser(description="Generate and email the TW daily AI strategy report")
    # Match the supervisor's IPv4 bind; localhost may first wait on unavailable ::1.
    parser.add_argument("--base", default=os.environ.get("QV_API_BASE", "http://127.0.0.1:8001").rstrip("/"))
    parser.add_argument("--date", default=_now_tw().strftime("%Y-%m-%d"))
    parser.add_argument("--out", default="")
    parser.add_argument("--html-out", default="")
    parser.add_argument("--eml-out", default="")
    parser.add_argument("--to", default=os.environ.get("DAILY_REPORT_EMAIL_TO", "").strip())
    parser.add_argument("--subject", default="")
    parser.add_argument("--dry-run", action="store_true", help="Write .eml if requested but do not send")
    parser.add_argument('--check-data-only', action='store_true',
                        help='Check readiness once and exit; never generate a report or send mail')
    parser.add_argument(
        "--send-mode",
        choices=("auto", "backend", "direct"),
        default=os.environ.get("DAILY_REPORT_SEND_MODE", "auto").strip().lower() or "auto",
        help="auto/backend use the backend API; uncertain failures never trigger another delivery. direct uses SMTP.",
    )
    parser.add_argument(
        "--context-only",
        action="store_true",
        help="Build the report context JSON/preview files and exit without requiring recipients or SMTP",
    )
    parser.add_argument('--require-snapshot', action='store_true', help='Require matching context, preview and AI snapshot ID')
    parser.add_argument('--scheduled-fallback', action='store_true',
                        help='Generate today’s verified stock report from fixed facts without AI and send via backend')
    parser.add_argument(
        "--wait-for-data-ready",
        dest="wait_for_data_ready",
        action="store_true",
        default=_bool_env("DAILY_REPORT_WAIT_FOR_DATA_READY", True),
        help="Poll market-data readiness before generating the report",
    )
    parser.add_argument(
        "--skip-data-ready-wait",
        dest="wait_for_data_ready",
        action="store_false",
        help="Generate immediately without readiness polling",
    )
    parser.add_argument(
        "--data-ready-timeout-minutes",
        type=float,
        default=_float_env("DAILY_REPORT_DATA_READY_TIMEOUT_MINUTES", 180.0),
    )
    parser.add_argument(
        "--data-ready-check-interval-seconds",
        type=float,
        default=_float_env("DAILY_REPORT_DATA_READY_CHECK_INTERVAL_SECONDS", 300.0),
    )
    parser.add_argument(
        "--min-stock-kline-ready-pct",
        type=float,
        default=_float_env("DAILY_REPORT_MIN_STOCK_KLINE_READY_PCT", 99.0),
    )
    args = parser.parse_args()

    report_date = args.date
    if skip_closed_report(report_date):
        return 0
    if args.scheduled_fallback:
        if args.context_only or args.check_data_only or args.require_snapshot:
            parser.error("--scheduled-fallback must generate its own fresh report")
        if report_date != _now_tw().date().isoformat():
            raise RuntimeError("後端備援僅處理台北當日報告。")
        if not _recipient_list(args.to):
            raise RuntimeError("後端備援缺少收件人設定。")
        # The scheduler controls the retry window. Never block other senders
        # with a second polling loop or inherit an opt-out from local settings.
        args.send_mode = "backend"
        args.wait_for_data_ready = True
        args.data_ready_timeout_minutes = 0
        args.min_stock_kline_ready_pct = max(99.0, args.min_stock_kline_ready_pct)

    directory = PROJECT_ROOT / "log" / "report_deliveries"
    try:
        with report_run_guard(directory, report_date):
            recipients = _recipient_list(args.to)
            # A delayed primary job must not overwrite the fallback snapshot
            # or archived files while another sender is active or has sent.
            if recipients and not args.check_data_only:
                status = delivery_status(directory, report_date, recipients)
                if status == "sent":
                    print("本日報告已完成寄送，略過重複作業。")
                    return 0
                if status != "absent":
                    print("本日寄送結果或範圍待核對，停止自動產製與寄送。")
                    return 3
            return _run_report(args)
    except ReportBusy:
        print("本日報告已有作業執行中。")
        return 75


def _run_report(args) -> int:
    report_date = args.date
    md_path = Path(args.out) if args.out else PROJECT_ROOT / "log" / f"ai_daily_tw_report_{report_date}.md"
    html_path = Path(args.html_out) if args.html_out else PROJECT_ROOT / "log" / f"ai_daily_tw_report_{report_date}.html"
    eml_path = Path(args.eml_out) if args.eml_out else PROJECT_ROOT / "log" / f"ai_daily_tw_report_{report_date}.eml"
    if not md_path.is_absolute():
        md_path = PROJECT_ROOT / md_path
    if not html_path.is_absolute():
        html_path = PROJECT_ROOT / html_path
    if not eml_path.is_absolute():
        eml_path = PROJECT_ROOT / eml_path

    readiness = None
    if args.wait_for_data_ready or args.check_data_only:
        readiness_path = PROJECT_ROOT / 'log' / f'report_readiness_{report_date}.json'
        # Replace stale success before starting potentially slow network calls.
        # The automation must also require this command's successful exit.
        _write_text(readiness_path, json.dumps({'ready': False, 'status': 'checking',
                    'expected_date': report_date, 'checked_at': _now_tw().isoformat()}, ensure_ascii=False))
        readiness = wait_for_data_ready(
            base_url=args.base,
            report_date=report_date,
            timeout_minutes=0 if args.check_data_only else args.data_ready_timeout_minutes,
            check_interval_seconds=args.data_ready_check_interval_seconds,
            min_stock_kline_ready_pct=args.min_stock_kline_ready_pct,
            progress_path=readiness_path,
        )
        _write_text(PROJECT_ROOT / 'log' / f'report_readiness_{report_date}.json',
                    json.dumps(asdict(readiness), ensure_ascii=False, indent=2))
        if not readiness.ready or readiness.expected_date != report_date:
            print('資料尚未就緒，已記錄缺漏原因；停止產製與寄送正式報告。')
            return 2

    if args.check_data_only:
        return 0

    if args.context_only:
        os.environ["DAILY_REPORT_AI_ANALYSIS_ENABLED"] = "false"

    report = None
    reuse_note = None
    presentation_context = None
    if not args.context_only and not args.scheduled_fallback:
        report, reuse_note, presentation_context = _report_from_context_preview(
            report_date, require_snapshot=args.require_snapshot
        )

    api = None if report is not None else check_api(args.base)
    if report is not None:
        pass
    elif api is not None and not api.ok:
        report = (
            f"# 每日盤後 AI 交易策略報告（台股）｜{report_date}\n\n"
            "## API 連線失敗\n"
            f"- API Base: {args.base}\n"
            f"- 錯誤：{api.error}\n"
        )
    else:
        options = {}
        if readiness and readiness.expected_date == report_date:
            options['readiness_checked_at'] = readiness.checked_at
        prior_cutoff = _prior_frozen_cutoff(report_date)
        if prior_cutoff:
            options['frozen_cutoff'] = prior_cutoff
        if args.scheduled_fallback:
            options['backend_fallback'] = True
        report = build_report(base_url=args.base, report_date=report_date, **options)
        if not args.context_only:
            presentation_context = _context_for_generated_report(report_date, report)

    if not args.context_only:
        validate_daily_tw_report_sections(report)
    if args.scheduled_fallback:
        if not presentation_context or presentation_context.get('report_mode') != 'backend_fallback':
            raise RuntimeError("後端備援缺少本次已核對的報告快照。")
        _freeze_snapshot(report_date, report)
        presentation_context = _read_verified_snapshot(report_date)
    title = (f"台股每日盤後交易策略報告（後端備援）｜{report_date}" if args.scheduled_fallback
             else f"每日盤後 AI 交易策略報告｜{report_date}")
    delivery_bodies = build_delivery_bodies(
        report,
        title=title,
        context=presentation_context,
    )
    html_text = delivery_bodies.html_text
    plain_text = delivery_bodies.plain_text
    archive_html = delivery_bodies.full_html_text or html_text
    html_attachment = None
    if delivery_bodies.full_html_text is not None:
        html_attachment = (html_path.name, archive_html)
        _publish_presentation(html_path.with_suffix(".presentation.json"), {
            "version": 1,
            "report_date": report_date,
            "markdown_sha256": content_hash(report),
            "html_sha256": content_hash(archive_html),
            "plain_text": plain_text,
            "html_text": html_text,
        })
    _write_text(md_path, report)
    _write_text(html_path, archive_html)

    if args.context_only:
        _freeze_snapshot(report_date, report)
        print(f"Context-only preview written to: {md_path}")
        print(f"HTML preview written to: {html_path}")
        print(f"Codex context should be available at: {PROJECT_ROOT / 'log' / f'codex_report_context_{report_date}.json'}")
        print(f"Codex analysis target path: {PROJECT_ROOT / 'log' / f'codex_ai_analysis_{report_date}.md'}")
        return 0

    subject = title if args.scheduled_fallback else (args.subject or f"台股每日盤後 AI 交易策略報告｜{report_date}")
    if reuse_note:
        print(reuse_note)

    to = args.to
    if not to:
        raise RuntimeError("Missing recipient. Set DAILY_REPORT_EMAIL_TO or pass --to.")

    if args.dry_run:
        sender = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USERNAME") or "dry-run@quantvision.local"
        message = _build_message(sender=sender, to=to, subject=subject, plain_text=plain_text,
                                 html_text=html_text, html_attachment=html_attachment)
        eml_path.parent.mkdir(parents=True, exist_ok=True)
        eml_path.write_bytes(bytes(message))
        print(f"Dry-run EML written to: {eml_path}")
        print(f"Markdown written to: {md_path}")
        print(f"HTML written to: {html_path}")
        return 0

    if args.send_mode in {'auto', 'backend'} and (
            md_path.resolve() != (PROJECT_ROOT / 'log' / f'ai_daily_tw_report_{report_date}.md').resolve() or
            html_path.resolve() != (PROJECT_ROOT / 'log' / f'ai_daily_tw_report_{report_date}.html').resolve()):
        raise RuntimeError('後端寄送僅接受標準報告路徑；自訂輸出請使用dry-run或direct。')
    if args.send_mode in {"auto", "backend"}:
        if args.scheduled_fallback:
            if report_date != _now_tw().date().isoformat():
                raise RuntimeError("備援報告產製期間已跨日，停止寄送。")
            calendar.require_open(report_date)
        try:
            result = _send_via_backend_email_api(
                base_url=args.base,
                report_date=report_date,
                to=to,
                subject=subject,
                markdown=report,
                html=archive_html,
            )
            smtp = result.get("smtp") if isinstance(result, dict) else {}
            print(f"Email sent via backend API ({len(_recipient_list(to))} recipients).")
            if isinstance(smtp, dict) and smtp:
                print(
                    "Backend SMTP used: "
                    f"{smtp.get('host')}:{smtp.get('port')} "
                    f"ssl={bool(smtp.get('ssl'))} starttls={bool(smtp.get('starttls'))}"
                )
            print(f"Markdown written to: {md_path}")
            print(f"HTML written to: {html_path}")
            if args.eml_out:
                eml_value = result.get("eml_path") if isinstance(result, dict) else None
                print(f"EML written to: {eml_value or eml_path}")
            return 0
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError('後端未確認寄送成功；請先核對共用寄送紀錄與錯誤原因。') from exc

    config = _smtp_config()
    message = _build_message(
        sender=str(config["sender"]),
        to=to,
        subject=subject,
        plain_text=plain_text,
        html_text=html_text,
        html_attachment=html_attachment,
    )
    if args.eml_out:
        eml_path.parent.mkdir(parents=True, exist_ok=True)
        eml_path.write_bytes(bytes(message))

    attempts = _smtp_attempts(config)
    delivery_claim = claim_delivery(PROJECT_ROOT / 'log' / 'report_deliveries',
        report_date=report_date, recipients=_recipient_list(to), markdown=report, html=archive_html)
    errors: list[tuple[dict[str, object], BaseException]] = []
    sent_config: dict[str, object] | None = None
    for attempt in attempts:
        try:
            _send_with_smtp(message, attempt)
            sent_config = attempt
            break
        except (OSError, smtplib.SMTPException) as exc:
            errors.append((attempt, exc))
    if sent_config is None:
        raise RuntimeError(_smtp_failure_message(errors))

    mark_sent(delivery_claim)
    print(f"Email sent to: {to}")
    print(
        "SMTP used: "
        f"{sent_config['host']}:{sent_config['port']} "
        f"ssl={bool(sent_config.get('ssl'))} starttls={bool(sent_config.get('starttls')) and not bool(sent_config.get('ssl'))}"
    )
    print(f"Markdown written to: {md_path}")
    print(f"HTML written to: {html_path}")
    if args.eml_out:
        print(f"EML written to: {eml_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
