"""System routes — health checks, websocket, and frontend redirects."""

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from data_fetcher import normalize_ticker
from performance_timing import http_performance_metrics
from providers import ws_manager
from realtime_performance import realtime_performance_metrics
from operations_evidence import snapshot as operations_snapshot

log = logging.getLogger(__name__)

_FRONTEND_DEV_URL = "http://localhost:5173"
_FRONTEND_DIST_DIR: Path | None = None
_SCHEDULER = None
_DATABASE = None
_DATA_QUALITY_SERVICE = None
_QUOTE_PERSISTENCE_BUFFER = None
_BACKTEST_WORKLOAD_EXECUTOR = None
_ASSET_QUOTE_STATUS_PROVIDER = None
_PROVIDER_WARMUP_STATUS_PROVIDER = None
_QUOTE_REFRESH_STATUS_PROVIDER = None
_OPERATIONAL_METRICS_SERVICE = None

router = APIRouter(tags=["system"])


def configure(
    *,
    frontend_dev_url: str,
    frontend_dist_dir: Path,
    scheduler=None,
    database=None,
    data_quality_service=None,
    quote_persistence_buffer=None,
    backtest_workload_executor=None,
    asset_quote_status_provider=None,
    provider_warmup_status_provider=None,
    quote_refresh_status_provider=None,
    operational_metrics_service=None,
):
    global _FRONTEND_DEV_URL, _FRONTEND_DIST_DIR, _SCHEDULER, _DATABASE, _DATA_QUALITY_SERVICE
    global _QUOTE_PERSISTENCE_BUFFER, _BACKTEST_WORKLOAD_EXECUTOR, _ASSET_QUOTE_STATUS_PROVIDER
    global _PROVIDER_WARMUP_STATUS_PROVIDER, _QUOTE_REFRESH_STATUS_PROVIDER
    global _OPERATIONAL_METRICS_SERVICE
    _FRONTEND_DEV_URL = frontend_dev_url.rstrip("/")
    _FRONTEND_DIST_DIR = frontend_dist_dir
    _SCHEDULER = scheduler
    _DATABASE = database
    _DATA_QUALITY_SERVICE = data_quality_service
    _QUOTE_PERSISTENCE_BUFFER = quote_persistence_buffer
    _BACKTEST_WORKLOAD_EXECUTOR = backtest_workload_executor
    _ASSET_QUOTE_STATUS_PROVIDER = asset_quote_status_provider
    _PROVIDER_WARMUP_STATUS_PROVIDER = provider_warmup_status_provider
    _QUOTE_REFRESH_STATUS_PROVIDER = quote_refresh_status_provider
    _OPERATIONAL_METRICS_SERVICE = operational_metrics_service


def _frontend_ready() -> bool:
    return _FRONTEND_DIST_DIR is not None and (_FRONTEND_DIST_DIR / "index.html").is_file()


def _frontend_missing_response():
    return HTMLResponse(
        "<h1>QuantVision 前端尚未建置</h1>"
        "<p>請先執行 <code>scripts\\build-frontend.bat</code>，再重新啟動系統。</p>",
        status_code=503,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/health")
async def health():
    return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}


@router.get("/api/ready")
async def readiness():
    database_health = (
        await _DATABASE.health_check()
        if _DATABASE is not None and hasattr(_DATABASE, "health_check")
        else {"connected": False, "latency_ms": None, "error": "database_unconfigured"}
    )
    frontend_health = {
        "available": _frontend_ready(),
        "mode": "production_spa",
    }
    provider_warmup = (
        _PROVIDER_WARMUP_STATUS_PROVIDER()
        if callable(_PROVIDER_WARMUP_STATUS_PROVIDER)
        else {"state": "unconfigured", "complete": True}
    )
    ready = bool(database_health.get("connected")) and bool(frontend_health["available"])
    provider_state = str(provider_warmup.get("state") or "unconfigured")
    persistence = _QUOTE_PERSISTENCE_BUFFER.status() if _QUOTE_PERSISTENCE_BUFFER is not None else {}
    persistence_degraded = persistence.get("degraded") is True
    persistence_state = "degraded" if persistence_degraded else "writing" if persistence.get("last_success_at") else "waiting"
    degraded = ready and (provider_state in {"scheduled", "running", "failed", "cancelled"} or persistence_degraded)
    payload = {
        "status": "ready_degraded" if degraded else ("ready" if ready else "not_ready"),
        "ready": ready,
        "degraded": degraded,
        "research_capabilities": {"version":"stock-minute-afterhours-v1","minute_quality_version":"stock-minute-quality-v1","afterhours_context_version":"afterhours_research_context_v1"},
        "components": {
            "database": database_health,
            "frontend": frontend_health,
            "provider_warmup": provider_warmup,
            "quote_persistence": {
                "state": persistence_state if persistence else "unconfigured",
                "consecutive_failures": persistence.get("consecutive_failures", 0),
                "pending_retries": persistence.get("pending_retries", 0),
                "last_success_at": persistence.get("last_success_at"),
                "last_failure_at": persistence.get("last_failure_at"),
            },
        },
        "time": datetime.now(timezone.utc).isoformat(),
    }
    return JSONResponse(payload, status_code=200 if ready else 503)


@router.get("/api/scheduler/health")
async def scheduler_health():
    if _SCHEDULER is None:
        return {"status": "unconfigured", "running": False, "task_count": 0, "active_count": 0, "tasks": []}
    summary = _SCHEDULER.health_summary()
    status = "running" if summary["running"] else "stopped"
    if summary["running"] and summary["active_count"] == 0:
        status = "idle"
    from data_runtime_health import scheduler_data_health
    return {"status": status, **summary, "data_health": scheduler_data_health(summary), "time": datetime.now(timezone.utc).isoformat()}


@router.get('/api/system/operations')
async def operations():
    return await asyncio.to_thread(operations_snapshot)


@router.get("/api/system/data-quality")
async def system_data_quality():
    if _DATA_QUALITY_SERVICE is None:
        return JSONResponse({"status": "error", "detail": "Data quality service is not configured"}, status_code=503)
    return await _DATA_QUALITY_SERVICE.build_snapshot()


@router.get("/api/system/performance")
async def system_performance():
    """Return bounded runtime timings without exposing payloads or SQL text."""

    database = (
        _DATABASE.get_performance_status()
        if _DATABASE is not None and hasattr(_DATABASE, "get_performance_status")
        else {"configured": False, "pool": {"size": 0, "free": 0, "maxsize": 0}}
    )
    return {
        "api": http_performance_metrics.snapshot(),
        "io_workloads": __import__("isolated_io").metrics(),
        "database": database,
        "realtime": realtime_performance_metrics.snapshot(),
        "quote_persistence": (
            _QUOTE_PERSISTENCE_BUFFER.status()
            if _QUOTE_PERSISTENCE_BUFFER is not None
            else {"running": False, "pending": 0, "configured": False}
        ),
        "backtest_workload": (
            _BACKTEST_WORKLOAD_EXECUTOR.metrics()
            if _BACKTEST_WORKLOAD_EXECUTOR is not None
            else {"started": False, "active": 0, "configured": False}
        ),
        "asset_quote_refresh": (
            _ASSET_QUOTE_STATUS_PROVIDER()
            if _ASSET_QUOTE_STATUS_PROVIDER is not None
            else {"in_flight": 0, "configured": False}
        ),
        "overseas_quote_refresh": (
            _QUOTE_REFRESH_STATUS_PROVIDER()
            if callable(_QUOTE_REFRESH_STATUS_PROVIDER)
            else {"configured": False, "enabled": False}
        ),
        "operational_history": (
            _OPERATIONAL_METRICS_SERVICE.status()
            if _OPERATIONAL_METRICS_SERVICE is not None
            else {"configured": False, "running": False}
        ),
        "time": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/api/system/metrics/history")
async def system_metrics_history(
    hours: int = Query(default=24, ge=1, le=720),
    resolution: str = Query(default="auto", pattern="^(auto|raw|downsampled)$"),
):
    """Return bounded aggregate history without quotes, accounts, SQL, or personal data."""

    if _OPERATIONAL_METRICS_SERVICE is None:
        return JSONResponse(
            {"status": "error", "detail": "Operational metrics service is not configured"},
            status_code=503,
        )
    return await asyncio.to_thread(
        _OPERATIONAL_METRICS_SERVICE.history,
        hours=hours,
        resolution=resolution,
    )


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        while True:
            msg = await websocket.receive_text()
            data = json.loads(msg)
            action = data.get("action")
            if action == "subscribe":
                ticker = normalize_ticker(data.get("ticker", ""))
                ws_manager.subscribe(websocket, ticker)
            elif action == "unsubscribe":
                ticker = normalize_ticker(data.get("ticker", ""))
                ws_manager.unsubscribe(websocket, ticker)
            elif action == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception as exc:
        log.error("WS error: %s", exc)
        ws_manager.disconnect(websocket)


@router.get("/")
async def root():
    if _frontend_ready():
        return RedirectResponse(url="/app/", status_code=307)
    return _frontend_missing_response()


@router.get("/app")
async def frontend_entry():
    if _frontend_ready():
        return RedirectResponse(url="/app/", status_code=307)
    return _frontend_missing_response()
