"""Report delivery routes."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

import email_delivery
from database import db
from report_validation import validate_daily_tw_report_sections
from report_delivery_state import archive_before_handoff_failure, claim_delivery, mark_sent, content_hash
from report_market_reference import load_index_reference, load_report_market_context


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPORT_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost"}
TAIPEI = ZoneInfo('Asia/Taipei')
REPORT_TICKER = re.compile(r'^[0-9]{4,6}[A-Z]?\.TW(?:O)?$')
REPORT_PRESENTATION_MARKER = '<meta name="quantvision-report-presentation" content="1">'

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _report_price_boundary(report_date: date, cutoff: datetime) -> date:
    if cutoff.tzinfo is None or cutoff.utcoffset() is None or cutoff > datetime.now(timezone.utc):
        raise HTTPException(422, 'cutoff must be a past, timezone-aware timestamp')
    local = cutoff.astimezone(TAIPEI)
    if local.date() < report_date:
        raise HTTPException(422, 'cutoff precedes report_date')
    if local.date() == report_date and local.time() < time(13, 30):
        return report_date - timedelta(days=1)
    return report_date


@router.get('/daily-tw/evidence/{ticker}')
async def daily_report_evidence(ticker: str, report_date: date, cutoff: datetime,
                                kind: Literal['prices', 'chips'] = 'prices', limit: int = Query(60, ge=2, le=260)):
    """Return only versions already available by the frozen report cutoff."""
    ticker = ticker.upper()
    if not REPORT_TICKER.fullmatch(ticker):
        raise HTTPException(422, 'Taiwan cash-market ticker required')
    end = _report_price_boundary(report_date, cutoff).isoformat()
    payload = {'ticker': ticker, 'report_date': report_date.isoformat(), 'cutoff': cutoff.isoformat()}
    if kind == 'chips':
        histories = await db.list_taiwan_chip_snapshots_many([ticker], limit=limit, end_date=end, known_before=cutoff.timestamp())
        fields = ('snapshot_date', 'foreign_net_buy_sell', 'investment_trust_net_buy_sell',
                  'dealer_net_buy_sell', 'institutional_net_buy_sell', 'source')
        payload['series'] = [{key: row.get(key) for key in fields} for row in reversed(histories.get(ticker, []))]
    else:
        payload['data'] = await db.get_recent_ohlcv_rows(ticker, limit=limit, end_date=end, known_before=cutoff.timestamp())
    return payload


@router.get('/daily-tw/spot-reference')
async def daily_report_spot_reference(report_date: date, cutoff: datetime):
    _report_price_boundary(report_date, cutoff)
    twii = await load_index_reference(db, '^TWII', report_date, cutoff)
    twoii = await load_index_reference(db, '^TWOII', report_date, cutoff)
    market_context = await load_report_market_context(db, report_date, cutoff, twii)
    return {'spot_reference': [card for card in (twii, twoii) if card is not None],
            'market_context': market_context,
            'report_date': report_date.isoformat(), 'cutoff': cutoff.isoformat()}


class AfterhoursContextPayload(BaseModel):
    report_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    cutoff: datetime
    source_quality: list[dict] = Field(default_factory=list,max_length=30)
    signal_validation: list[dict] = Field(default_factory=list,max_length=1000)


@router.post('/afterhours-contexts',status_code=201)
async def create_afterhours_context(payload:AfterhoursContextPayload):
    from providers import afterhours_context_service
    try:
        return await afterhours_context_service.create(payload.report_date,payload.cutoff,payload.source_quality,payload.signal_validation)
    except (ValueError,TypeError,KeyError) as exc:raise HTTPException(422,'invalid_afterhours_evidence') from exc


@router.get('/afterhours-context')
async def get_afterhours_context(report_date:str,revision:str|None=None):
    from datetime import date
    import asyncio
    from providers import afterhours_context_service
    try:date.fromisoformat(report_date)
    except ValueError as exc:raise HTTPException(422,'invalid_date') from exc
    result=await asyncio.to_thread(afterhours_context_service.store.get,report_date,revision)
    if not result:raise HTTPException(404,'context_not_generated')
    return result


@router.post('/afterhours-context-jobs',status_code=202)
async def submit_afterhours_context(payload:AfterhoursContextPayload):
    from providers import afterhours_context_service
    try:
        return afterhours_context_service.submit(payload.report_date,payload.cutoff,payload.source_quality,payload.signal_validation)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422,'invalid_afterhours_evidence') from exc


@router.get('/afterhours-context-jobs/{identity}')
async def afterhours_context_job(identity:str):
    from providers import afterhours_context_service
    result=afterhours_context_service.job(identity)
    if result is None:raise HTTPException(404,'context_job_not_found')
    return result


class DailyTwReportEmailPayload(BaseModel):
    report_date: str = Field(..., min_length=10, max_length=10)
    to: list[str] = Field(..., min_length=1)
    subject: str | None = Field(None, max_length=200)
    markdown_sha256: str | None = None
    html_sha256: str | None = None


def _split_recipients(value: str) -> list[str]:
    return [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]


def _normalize_recipient(value: str) -> str:
    text = value.strip()
    if not text or "@" not in text or "\r" in text or "\n" in text:
        raise HTTPException(status_code=400, detail=f"Invalid recipient: {value!r}")
    return text


def _allowed_recipients() -> set[str]:
    raw = os.environ.get("REPORT_EMAIL_ALLOWED_TO", "").strip()
    if not raw:
        raw = os.environ.get("DAILY_REPORT_EMAIL_TO", "").strip()
    return {recipient.lower() for recipient in _split_recipients(raw)}


def _validate_recipients(recipients: list[str]) -> list[str]:
    normalized = [_normalize_recipient(value) for value in recipients]
    allowed = _allowed_recipients()
    if allowed:
        blocked = [recipient for recipient in normalized if recipient.lower() not in allowed]
        if blocked:
            raise HTTPException(status_code=403, detail=f"Recipients are not allowed: {', '.join(blocked)}")
    return normalized


def _client_is_local(request: Request) -> bool:
    host = (request.client.host if request.client else "").strip().lower()
    return host in LOCAL_CLIENTS or host.startswith("127.")


def _authorize_report_email(request: Request, token_header: str | None) -> None:
    expected_token = os.environ.get("REPORT_EMAIL_API_TOKEN", "").strip()
    if expected_token:
        if token_header != expected_token:
            raise HTTPException(status_code=403, detail="Invalid report email token")
        return
    if not _client_is_local(request):
        raise HTTPException(status_code=403, detail="Report email endpoint only accepts localhost requests")


def _report_paths(report_date: str) -> tuple[Path, Path, Path]:
    if not REPORT_DATE_RE.match(report_date):
        raise HTTPException(status_code=400, detail="report_date must be YYYY-MM-DD")
    log_dir = PROJECT_ROOT / "log"
    return (
        log_dir / f"ai_daily_tw_report_{report_date}.md",
        log_dir / f"ai_daily_tw_report_{report_date}.html",
        log_dir / f"ai_daily_tw_report_{report_date}.eml",
    )


def _compact_report_bodies(
    html_path: Path, report_date: str, markdown_sha256: str, html_sha256: str,
) -> tuple[str, str]:
    sidecar = html_path.with_suffix(".presentation.json")
    detail = "摘要與完整報告版本不符，或摘要檔案無法讀取。"
    try:
        presentation = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=detail) from exc
    if (not isinstance(presentation, dict) or type(presentation.get("version")) is not int
            or presentation["version"] != 1 or presentation.get("report_date") != report_date
            or presentation.get("markdown_sha256") != markdown_sha256
            or presentation.get("html_sha256") != html_sha256):
        raise HTTPException(status_code=409, detail=detail)
    plain_text, html_text = presentation.get("plain_text"), presentation.get("html_text")
    if not all(isinstance(body, str) and body.strip() for body in (plain_text, html_text)):
        raise HTTPException(status_code=409, detail=detail)
    return plain_text, html_text


@router.post("/daily-tw/email")
async def send_daily_tw_report_email(
    payload: DailyTwReportEmailPayload,
    request: Request,
    x_report_email_token: str | None = Header(default=None, alias="X-Report-Email-Token"),
):
    _authorize_report_email(request, x_report_email_token)
    recipients = _validate_recipients(payload.to)
    md_path, html_path, eml_path = _report_paths(payload.report_date)
    if not md_path.exists():
        raise HTTPException(status_code=404, detail=f"Markdown report not found: {md_path}")
    if not html_path.exists():
        raise HTTPException(status_code=404, detail=f"HTML report not found: {html_path}")

    markdown_text = md_path.read_text(encoding="utf-8")
    try:
        validate_daily_tw_report_sections(markdown_text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    html_text = html_path.read_text(encoding="utf-8")
    markdown_sha256, html_sha256 = content_hash(markdown_text), content_hash(html_text)
    if ((payload.markdown_sha256 and payload.markdown_sha256 != markdown_sha256) or
            (payload.html_sha256 and payload.html_sha256 != html_sha256)):
        raise HTTPException(status_code=409, detail="報告檔案已變更，拒絕寄送不同版本。")
    body_plain, body_html = markdown_text, html_text
    attachment = {}
    if REPORT_PRESENTATION_MARKER in html_text:
        body_plain, body_html = _compact_report_bodies(html_path, payload.report_date, markdown_sha256, html_sha256)
        attachment = {"html_attachment": (html_path.name, html_text)}
    subject = payload.subject or f"台股每日盤後 AI 交易策略報告｜{payload.report_date}"
    try:
        claim = claim_delivery(PROJECT_ROOT / 'log' / 'report_deliveries',
            report_date=payload.report_date, recipients=recipients, markdown=markdown_text, html=html_text)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        # A slow mail server must not stall API readiness and trigger a service recycle.
        message, smtp_result = await asyncio.to_thread(
            email_delivery.send_email,
            to=",".join(recipients),
            subject=subject,
            plain_text=body_plain,
            html_text=body_html,
            **attachment,
        )
    except email_delivery.DeliveryNotStartedError as exc:
        archive_before_handoff_failure(claim)
        raise HTTPException(status_code=502, detail="SMTP 連線或驗證失敗，尚未送出郵件。") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    mark_sent(claim)
    eml_path.parent.mkdir(parents=True, exist_ok=True)
    eml_path.write_bytes(bytes(message))
    return {
        "status": "sent",
        "report_date": payload.report_date,
        "to": recipients,
        "subject": subject,
        "markdown_path": str(md_path),
        "html_path": str(html_path),
        "eml_path": str(eml_path),
        "smtp": {
            "host": smtp_result.host,
            "port": smtp_result.port,
            "ssl": smtp_result.ssl,
            "starttls": smtp_result.starttls,
        },
        "sent_at": datetime.now(timezone.utc).isoformat(),
    }
