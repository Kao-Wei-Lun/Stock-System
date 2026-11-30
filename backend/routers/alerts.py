"""Alert & notification routes."""

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from datetime import date
from datetime import datetime
import asyncio
from isolated_io import IOAdmissionTimeout, run_io
from typing import Literal
from cache import AsyncTTLCache
from portfolio_budget import StockRiskProfile, TZ, read_profile, save_profile, allocate_stock_budget
from providers import opportunity_service, capital_flow_service, stock_flow_stream

from database import DEFAULT_OWNER_ID, db
from schemas import (
    AlertCreatePayload,
    AlertUpdatePayload,
    NotificationReadStatePayload,
)

router = APIRouter(prefix="/api", tags=["alerts"])
_daily_review_cache = AsyncTTLCache(ttl_seconds=45, max_entries=12)


async def _flow_read(lane, function, *args, wait_seconds=8, **kwargs):
    try:
        return await asyncio.wait_for(run_io(lane, function, *args, **kwargs), timeout=wait_seconds)
    except IOAdmissionTimeout as exc:
        raise HTTPException(503, '行情查詢忙碌，請稍後重試', headers={'Retry-After': '2'}) from exc
    except TimeoutError as exc:
        raise HTTPException(504, '行情查詢未在時限內完成，請稍後重試') from exc


@router.get('/capital-flow/storage')
async def get_flow_storage():
    from flow_storage import health
    return await _flow_read('flow-storage', health, capital_flow_service.folder)


@router.get('/market-coverage')
async def get_market_coverage():
    from market_coverage import read_coverage
    return await _flow_read('flow-read', read_coverage,opportunity_service.log_dir)


@router.get('/capital-flow')
async def get_capital_flow(report_date: date | None = None, cutoff: datetime | None = None,
                           mode:Literal['live','review']='live', basis:Literal['as_observed','research_reconstructed']='as_observed',
                           heatmap_window:Literal['1','5','15']|None=None, heatmap_group:Literal['stocks','indices']|None=None):
    if cutoff and cutoff.tzinfo is None:
        raise HTTPException(400,'截止時間必須帶時區')
    if cutoff and report_date and cutoff.astimezone(TZ).date()!=report_date:
        raise HTTPException(400,'截止時間與報告日期不符')
    if mode=='review':
        if not report_date or not cutoff:raise HTTPException(422,'盤後研究需指定日期與時間')
        if cutoff > datetime.now(cutoff.tzinfo):raise HTTPException(400,'截止時間不可在未來')
        if basis=='research_reconstructed':
            from flow_reconstruction_jobs import request
            result=await request(capital_flow_service.folder,str(report_date),cutoff)
            return await _flow_read('flow-history',JSONResponse,result,status_code=202 if result.get('status')=='preparing' else 200)
        from flow_review import FlowReview
        # Frames are already JSON-native. Encode off the event loop and avoid
        # FastAPI recursively re-encoding several MB of unchanged market data.
        def render():return JSONResponse(FlowReview(capital_flow_service.folder).snapshot(str(report_date),cutoff,basis))
        try:return await _flow_read('flow-history', render)
        except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    def render_live():
        if heatmap_window and heatmap_group:
            return JSONResponse(capital_flow_service.snapshot(
                str(report_date) if report_date else None,cutoff,heatmap_window=heatmap_window,heatmap_group=heatmap_group))
        return JSONResponse(capital_flow_service.snapshot(str(report_date) if report_date else None,cutoff))
    return await _flow_read('flow-read', render_live)


@router.get('/capital-flow/calendar')
async def flow_calendar(start:date,end:date):
    from flow_review import FlowReview
    try:return await _flow_read('flow-history', FlowReview(capital_flow_service.folder).calendar,start,end)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc


@router.get('/capital-flow/timeline')
async def flow_timeline(report_date:date,basis:Literal['as_observed','research_reconstructed']='as_observed'):
    from flow_review import FlowReview
    return await _flow_read('flow-history', FlowReview(capital_flow_service.folder).timeline,str(report_date),basis)


@router.get('/capital-flow/daily')
async def get_daily_capital_flow(report_date: date, cutoff: datetime,
                                 basis:Literal['as_observed','research_reconstructed']|None=None,
                                 days:int=Query(5,ge=3,le=5),type:Literal['stock','etf','etn','fund','reit']='stock'):
    if days not in (3,5):raise HTTPException(422,'比較天數必須為3或5')
    if cutoff.tzinfo is None or cutoff.astimezone(TZ).date()!=report_date:
        raise HTTPException(400,'截止時間需帶時區且與報告日期一致')
    if basis is not None:
        from afterhours_review import daily_review
        key = (capital_flow_service.folder, report_date, cutoff, basis, days, type)
        return await _daily_review_cache.get_or_load(key,lambda: _flow_read(
            'flow-daily-review', daily_review,capital_flow_service.folder,str(report_date),cutoff,
            basis=basis,days=days,instrument_type=type,wait_seconds=32))
    return await _flow_read('flow-daily-review', capital_flow_service.daily_review,str(report_date),cutoff,wait_seconds=32)


@router.get('/capital-flow/stream')
async def get_stock_flow_stream():
    return stock_flow_stream.view()


@router.get('/capital-flow/pressure-review')
async def get_pressure_review(report_date:date, cutoff:datetime,
                              basis:Literal['as_observed','research_reconstructed']='as_observed'):
    if cutoff.tzinfo is None or cutoff.astimezone(TZ).date()!=report_date or cutoff>datetime.now(TZ):
        raise HTTPException(400,'截止時間必須帶時區、與交易日期一致，並早於目前時間。')
    from flow_pressure_review import review_pressure
    return await _flow_read('flow-pressure-review',review_pressure,stock_flow_stream.folder,cutoff,basis)


@router.get('/capital-flow/pressure-research')
async def get_pressure_research():
    from flow_archive_io import exists, read_json
    path=stock_flow_stream.folder/'flow_research'/'pressure_latest.json'
    def summary():
        return read_json(path) if exists(path) else {'status':'waiting','reason':'等待首份盤後比較。'}
    return await _flow_read('flow-history',summary)


@router.get('/opportunities/risk-profile')
async def get_stock_risk_profile():
    return {'profile': read_profile(opportunity_service.log_dir)}


@router.put('/opportunities/risk-profile')
async def put_stock_risk_profile(payload: StockRiskProfile):
    save_profile(opportunity_service.log_dir, payload)
    return {'saved': True, 'as_of': str(payload.as_of)}


@router.post('/opportunities/budget-preview')
async def preview_stock_budget():
    # Read-only preview; no reservation is placed in a brokerage or asset ledger.
    snapshot = opportunity_service.snapshot()
    items = snapshot.get('items', []) if snapshot.get('market_session', {}).get('status') == 'open' else []
    return allocate_stock_budget(read_profile(opportunity_service.log_dir), items, datetime.now(TZ))


@router.get("/opportunities")
async def get_opportunities(report_date: date | None = None):
    """Read persisted observation events; GET never refreshes or sends alerts."""
    return opportunity_service.snapshot(str(report_date) if report_date else None)


@router.get("/alerts")
async def list_alerts():
    return {"items": await db.list_alerts(owner_id=DEFAULT_OWNER_ID)}


@router.post("/alerts")
async def create_alert(payload: AlertCreatePayload):
    try:
        return await db.create_alert(payload.model_dump(), owner_id=DEFAULT_OWNER_ID)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.patch("/alerts/{alert_id}")
async def update_alert(alert_id: int, payload: AlertUpdatePayload):
    try:
        alert = await db.update_alert(
            alert_id,
            payload.model_dump(exclude_unset=True),
            owner_id=DEFAULT_OWNER_ID,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not alert:
        raise HTTPException(404, "Alert not found")
    return alert


@router.get("/alerts/{alert_id}/triggers")
async def get_alert_trigger_logs(alert_id: int, limit: int = Query(20, ge=1, le=200)):
    alert = await db.get_alert(alert_id, owner_id=DEFAULT_OWNER_ID)
    if not alert:
        raise HTTPException(404, "Alert not found")
    return {"items": await db.list_alert_trigger_logs(alert_id, owner_id=DEFAULT_OWNER_ID, limit=limit)}


@router.delete("/alerts/{alert_id}")
async def delete_alert(alert_id: int):
    deleted = await db.delete_alert(alert_id, owner_id=DEFAULT_OWNER_ID)
    if not deleted:
        raise HTTPException(404, "Alert not found")
    return {"ok": True, "alert_id": alert_id}


# ─── Notifications ───────────────────────────────────────────

@router.get("/notifications")
async def list_notifications(
    unread_only: bool = Query(False, description="Only unread notifications"),
    limit: int = Query(50, ge=1, le=200),
):
    return {
        "items": await db.list_notifications(
            owner_id=DEFAULT_OWNER_ID,
            unread_only=unread_only,
            limit=limit,
        )
    }


@router.post("/notifications/{notification_id}/read")
async def mark_notification_read(notification_id: int):
    notification = await db.mark_notification_read(notification_id, owner_id=DEFAULT_OWNER_ID)
    if not notification:
        raise HTTPException(404, "Notification not found")
    return notification


@router.patch("/notifications/{notification_id}/read")
async def patch_notification_read_state(notification_id: int, payload: NotificationReadStatePayload):
    notification = await db.set_notification_read_state(notification_id, payload.read, owner_id=DEFAULT_OWNER_ID)
    if not notification:
        raise HTTPException(404, "Notification not found")
    return notification
