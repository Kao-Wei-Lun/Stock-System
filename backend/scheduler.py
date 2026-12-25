import asyncio
import inspect
import logging
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, time as time_of_day, timedelta, tzinfo
from typing import Any, Callable, Optional

from fubon_quote_provider import build_fubon_quote_payload, fubon_timestamp_to_iso
from fubon_symbols import fubon_market_to_ticker
from realtime_performance import realtime_performance_metrics


@dataclass(slots=True)
class SchedulerSettings:
    startup_download_enabled: bool
    institutional_auto_sync_enabled: bool
    taiwan_chip_auto_sync_enabled: bool
    latest_data_sync_on_startup: bool
    alert_evaluator_enabled: bool
    market_intelligence_sync_enabled: bool
    market_intelligence_startup_sync: bool
    alert_poll_interval_seconds: int
    app_tz: tzinfo
    daily_latest_sync_time: time_of_day
    tracked_market_sync_time: time_of_day | None = None
    taiwan_chip_sync_time: time_of_day | None = None
    fubon_market_snapshot_sync_time: time_of_day | None = None
    institutional_sync_time: time_of_day | None = None
    paper_margin_sync_time: time_of_day | None = None
    market_intelligence_sync_interval_seconds: int = 6 * 60 * 60
    realtime_poll_interval_seconds: float = 15.0
    realtime_per_ticker_delay_seconds: float = 0.2
    fubon_ws_session_refresh_seconds: float = 30.0
    latest_sync_startup_delay_seconds: float = 15.0
    fubon_market_snapshot_startup_delay_seconds: float = 20.0
    tw_full_history_startup_delay_seconds: float = 240.0
    paper_margin_startup_delay_seconds: float = 25.0
    realtime_poll_startup_delay_seconds: float = 5.0
    alert_startup_delay_seconds: float = 10.0
    market_intelligence_startup_delay_seconds: float = 12.0
    startup_download_delay_seconds: float = 2.5
    futopt_recorder_enabled: bool = False
    futopt_recorder_poll_seconds: int = 30
    futopt_recorder_backfill_interval_seconds: int = 300
    paper_margin_auto_sync_enabled: bool = True
    tw_full_history_sync_enabled: bool = True
    tw_full_history_sync_start_time: time_of_day = time_of_day(14, 0)
    tw_full_history_sync_stop_time: time_of_day = time_of_day(8, 0)
    tw_full_history_retry_interval_seconds: int = 1800
    tw_full_history_retry_min_latest_coverage_pct: float = 99.0
    auto_backup_enabled: bool = False
    auto_backup_scope: str = "critical"
    auto_backup_interval_hours: float = 24.0
    auto_backup_max_age_hours: float = 36.0
    auto_backup_initial_delay_seconds: float = 300.0
    overseas_quote_refresh_enabled: bool = False
    fubon_maintenance_restart_enabled: bool = False
    fubon_maintenance_restart_time: time_of_day = time_of_day(8, 0)
    fubon_ws_unhealthy_grace_seconds: int = 300
    fubon_ws_health_check_interval_seconds: int = 30
    fubon_maintenance_restart_weekdays_only: bool = True


@dataclass(slots=True)
class SchedulerDependencies:
    startup_download_tickers: list[str]
    fetch_history_for_ticker: Any
    sync_institutional_snapshot: Any
    sync_taiwan_chip_snapshot: Any
    sync_tracked_market_data: Any
    fetch_and_store_quote_snapshot: Any
    evaluate_active_alerts: Any
    sync_market_intelligence_snapshot: Any
    get_subscribed_tickers: Any
    broadcast_to_ticker: Any
    store_quote_to_db: Any = None
    fubon_manager: Any = None
    skip_poll_for_ticker: Callable[[str], bool] | None = None
    archive_fubon_market_snapshot: Any = None
    futopt_candle_recorder: Any = None
    sync_paper_trading_margins: Any = None
    sync_taiwan_full_history: Any = None
    get_taiwan_analysis_kline_coverage: Any = None
    create_mysql_backup: Any = None
    get_mysql_backup_status: Any = None
    quote_refresh_service: Any = None
    get_fubon_unhealthy_channels: Callable[[], Any] | None = None
    request_service_restart: Callable[..., Any] | None = None
    evaluate_opportunities: Any = None
    refresh_stock_calendar: Any = None
    backfill_stock_minutes: Any = None
    refresh_opportunity_market: Any = None
    collect_opportunity_minutes: Any = None
    collect_minute_archive: Any = None
    run_stock_research_pipeline: Any = None
    prepare_afterhours_report: Any = None
    maintain_evidence_backups: Any = None
    refresh_company_evidence: Any = None
    repair_report_data: Any = None
    sync_security_status: Any = None
    stock_flow_stream: Any = None
    maintain_flow_archives: Any = None
    recover_paper_gap_bots: Any = None
    maintain_paper_bots: Any = None
    daily_report_maintenance: Any = None


def _daily_report_output(result: dict) -> dict:
    """Only publish status codes, schedule times and counts, never CLI or SMTP text."""
    if not isinstance(result, dict) or type(result.get("alert", False)) is not bool:
        raise ValueError("invalid daily report result")
    output = {"alert": result.get("alert", False)}
    for key in ("status", "reason", "source"):
        value = result.get(key)
        if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value):
            output[key] = value
    if "status" not in output:
        raise ValueError("invalid daily report status")
    if type(result.get("attempts")) is int:
        output["attempts"] = result["attempts"]
    if result.get("date"):
        output["date"] = date.fromisoformat(result["date"]).isoformat()
    for key in ("next_attempt_at", "last_success_at"):
        if result.get(key):
            output[key] = datetime.fromisoformat(result[key]).isoformat()
    return output


def next_security_status_sync(now):
    slots = [datetime.combine(now.date(), time_of_day(h,m), tzinfo=now.tzinfo)
             for h,m in ((8,30),(14,30),(18,30))]
    return min((s for s in slots if s > now),
               default=datetime.combine(now.date()+timedelta(days=1),time_of_day(8,30),tzinfo=now.tzinfo))


async def security_status_sync_loop(sync, app_tz, logger):
    await asyncio.sleep(30)
    while True:
        try:
            result = await sync()
            ok = result.get('status') == 'ok'
            logger.info('Official security status sync: %s', result)
        except Exception as exc:
            ok = False
            logger.warning('Official security status sync failed: %s', type(exc).__name__)
        now = datetime.now(app_tz)
        delay = max(1,(next_security_status_sync(now)-now).total_seconds())
        await asyncio.sleep(delay if ok else min(delay,1800))


def next_fubon_maintenance_window(
    episode_started_at: datetime,
    *,
    app_tz: tzinfo,
    maintenance_time: time_of_day,
    weekdays_only: bool,
) -> datetime:
    """Return the first eligible maintenance window at or after an incident begins."""
    local_started = (
        episode_started_at.replace(tzinfo=app_tz)
        if episode_started_at.tzinfo is None
        else episode_started_at.astimezone(app_tz)
    )
    candidate = datetime.combine(local_started.date(), maintenance_time, tzinfo=app_tz)
    if local_started > candidate:
        candidate += timedelta(days=1)
    if weekdays_only:
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)
    return candidate


async def fubon_maintenance_restart_loop(
    *,
    get_unhealthy_channels,
    request_service_restart,
    app_tz: tzinfo,
    maintenance_time: time_of_day,
    unhealthy_grace_seconds: int = 300,
    check_interval_seconds: int = 30,
    weekdays_only: bool = True,
    state: dict[str, Any] | None = None,
    record_result=None,
    logger: logging.Logger | None = None,
    now_provider=None,
    sleep=asyncio.sleep,
) -> None:
    """Escalate a persistent subscribed-channel outage at the next maintenance window."""
    log = logger or logging.getLogger(__name__)
    status = state if state is not None else {}
    grace_seconds = max(0, int(unhealthy_grace_seconds))
    interval_seconds = max(1, int(check_interval_seconds))
    episode_started: datetime | None = None
    next_window: datetime | None = None

    status.update(
        {
            "enabled": True,
            "state": "monitoring",
            "unhealthy_channel_count": 0,
            "market_types": [],
            "unhealthy_since": None,
            "next_window": None,
            "grace_seconds": grace_seconds,
            "last_error": None,
            "last_request": None,
        }
    )

    while True:
        now = now_provider() if callable(now_provider) else datetime.now(app_tz)
        now = now.replace(tzinfo=app_tz) if now.tzinfo is None else now.astimezone(app_tz)
        try:
            channels = get_unhealthy_channels() or []
            if inspect.isawaitable(channels):
                channels = await channels
            channels = list(channels)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            status.update({"state": "observation_error", "last_error": str(exc)[:300]})
            log.warning("Fubon maintenance health observation failed: %s", exc)
            await sleep(interval_seconds)
            continue

        market_types = sorted(
            {
                str(item.get("market_type") or "unknown")
                for item in channels
                if isinstance(item, dict)
            }
        )
        if not channels:
            if episode_started is not None:
                log.info("Fubon subscribed websocket channels recovered before maintenance restart")
            episode_started = None
            next_window = None
            status.update(
                {
                    "state": "monitoring",
                    "unhealthy_channel_count": 0,
                    "market_types": [],
                    "unhealthy_since": None,
                    "next_window": None,
                    "last_error": None,
                }
            )
            await sleep(interval_seconds)
            continue

        if episode_started is None:
            episode_started = now
            next_window = next_fubon_maintenance_window(
                episode_started,
                app_tz=app_tz,
                maintenance_time=maintenance_time,
                weekdays_only=weekdays_only,
            )
            log.warning(
                "Fubon subscribed websocket outage detected channels=%s "
                "maintenance_window=%s",
                len(channels),
                next_window.isoformat(),
            )

        unhealthy_seconds = max(0.0, (now - episode_started).total_seconds())
        status.update(
            {
                "state": "maintenance_pending",
                "unhealthy_channel_count": len(channels),
                "market_types": market_types,
                "unhealthy_since": episode_started.isoformat(),
                "next_window": next_window.isoformat() if next_window else None,
                "last_error": None,
            }
        )

        if next_window is not None and now >= next_window and unhealthy_seconds >= grace_seconds:
            started = time.perf_counter()
            try:
                result = request_service_restart(
                    reason_code="fubon_ws_maintenance",
                    source="scheduler",
                )
                if inspect.isawaitable(result):
                    result = await result
                status.update(
                    {
                        "state": "restart_requested",
                        "last_request": now.isoformat(),
                    }
                )
                if record_result:
                    record_result(
                        "fubon-maintenance-restart",
                        success=True,
                        duration_seconds=time.perf_counter() - started,
                        details={
                            "channel_count": len(channels),
                            "market_types": market_types,
                            "maintenance_window": next_window.isoformat(),
                        },
                    )
                log.warning(
                    "Fubon maintenance restart requested channels=%s market_types=%s",
                    len(channels),
                    ",".join(market_types),
                )
                while True:
                    await sleep(max(60, interval_seconds))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                status.update({"state": "request_failed", "last_error": str(exc)[:300]})
                if record_result:
                    record_result(
                        "fubon-maintenance-restart",
                        success=False,
                        duration_seconds=time.perf_counter() - started,
                        error=str(exc),
                    )
                log.exception("Fubon maintenance restart request failed: %s", exc)
                next_window = next_fubon_maintenance_window(
                    now + timedelta(seconds=1),
                    app_tz=app_tz,
                    maintenance_time=maintenance_time,
                    weekdays_only=weekdays_only,
                )

        await sleep(interval_seconds)


async def automatic_mysql_backup_loop(
    *,
    create_backup,
    get_backup_status,
    interval_hours: float,
    initial_delay_seconds: float,
    max_age_hours: float | None = None,
    record_result=None,
    logger: logging.Logger | None = None,
    sleep=asyncio.sleep,
) -> None:
    """Keep a recent verified backup without blocking the event loop."""
    log = logger or logging.getLogger(__name__)
    interval_seconds = max(60.0, float(interval_hours) * 3600.0)
    if max_age_hours is not None:
        interval_seconds = min(interval_seconds, max(60.0, float(max_age_hours) * 3600.0))
    if initial_delay_seconds > 0:
        await sleep(initial_delay_seconds)
    while True:
        started = time.perf_counter()
        next_check_seconds = min(interval_seconds, 3600.0)
        try:
            status = await asyncio.to_thread(get_backup_status)
            age_hours = _safe_float(status.get("age_hours"))
            created = None
            # A healthy backup can already be due. The health warning allows
            # extra time for verification and is not the backup cadence.
            if not status.get("healthy") or (age_hours is not None and age_hours * 3600.0 >= interval_seconds):
                created = await asyncio.to_thread(create_backup)
                status = await asyncio.to_thread(get_backup_status)
                if not status.get("healthy") or (created or {}).get("verified") is False:
                    raise RuntimeError("Automatic MySQL backup did not produce a verified current backup")
                age_hours = _safe_float(status.get("age_hours"))
            next_check_seconds = interval_seconds
            if age_hours is not None:
                next_check_seconds = max(60.0, interval_seconds - age_hours * 3600.0)
            details = {
                "created": bool(created),
                "backup_id": (created or status).get("backup_id"),
                "scope": (created or status).get("scope"),
                "age_hours": status.get("age_hours"),
            }
            if record_result:
                record_result("mysql-auto-backup", success=True, duration_seconds=time.perf_counter() - started, details=details)
            log.info("Automatic MySQL backup check finished: %s", details)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if record_result:
                record_result(
                    "mysql-auto-backup",
                    success=False,
                    duration_seconds=time.perf_counter() - started,
                    error=str(exc),
                )
            log.exception("Automatic MySQL backup failed: %s", exc)
        await sleep(next_check_seconds)


async def startup_download(
    tickers: list[str],
    delay_seconds: float,
    fetch_history_for_ticker,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    log.info("Starting history download for %s tickers...", len(tickers))
    for index, ticker in enumerate(tickers):
        try:
            count = await fetch_history_for_ticker(ticker)
            if count:
                log.info("  %s: %s candle rows stored", ticker, count)
            else:
                log.warning("  %s: no history fetched, will retry on demand", ticker)
        except Exception as exc:
            log.warning("  %s download failed: %s", ticker, exc)
        if index < len(tickers) - 1:
            await asyncio.sleep(delay_seconds)
    log.info("History download finished")


async def startup_institutional_snapshot(sync_snapshot, logger: logging.Logger | None = None) -> None:
    log = logger or logging.getLogger(__name__)
    try:
        payload = await sync_snapshot()
        log.info(
            "Institutional snapshot ready: query=%s resolved=%s",
            payload.get("query_date"),
            payload.get("resolved_date"),
        )
    except Exception as exc:
        log.warning("Institutional snapshot sync failed: %s", exc)


async def daily_institutional_sync_loop(
    sync_snapshot,
    app_tz: tzinfo,
    daily_sync_time: time_of_day,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    await startup_institutional_snapshot(sync_snapshot, log)

    while True:
        now = datetime.now(app_tz)
        next_run_date = now.date()
        next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        if now >= next_run:
            next_run_date += timedelta(days=1)
            next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        sleep_seconds = max(60, int((next_run - now).total_seconds()))
        await asyncio.sleep(sleep_seconds)
        try:
            payload = await sync_snapshot()
            log.info(
                "Institutional snapshot daily sync finished: query=%s resolved=%s",
                payload.get("query_date"),
                payload.get("resolved_date"),
            )
        except Exception as exc:
            log.warning("Daily institutional snapshot sync failed: %s", exc)


async def sync_taiwan_chips_for_day(sync_snapshot, target_date, *, attempts=6, retry_seconds=300, logger=None):
    log = logger or logging.getLogger(__name__)
    for attempt in range(1, attempts + 1):
        try:
            payload = await asyncio.wait_for(sync_snapshot(target_date, allow_fallback=False), 180)
            if str(payload.get('resolved_date'))[:10] != target_date.isoformat():
                raise RuntimeError('Official chip snapshot did not reach the requested trading date')
            return payload
        except Exception as exc:
            log.warning('Taiwan chip attempt %s/%s for %s failed (%s): %s',
                        attempt, attempts, target_date, type(exc).__name__, str(exc) or 'no error details')
            if attempt == attempts: raise
            await asyncio.sleep(retry_seconds)


async def daily_taiwan_chip_sync_loop(
    sync_snapshot,
    app_tz: tzinfo,
    daily_sync_time: time_of_day,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    try:
        payload = await sync_snapshot()
        log.info(
            "Taiwan chip snapshot ready: requested=%s resolved=%s rows=%s source=%s",
            payload.get("requested_date"),
            payload.get("resolved_date"),
            payload.get("row_count"),
            payload.get("source"),
        )
    except Exception as exc:
        log.warning("Startup Taiwan chip sync failed: %s", exc)

    while True:
        now = datetime.now(app_tz)
        next_run_date = now.date()
        next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        if now >= next_run:
            next_run_date += timedelta(days=1)
            next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        sleep_seconds = max(60, int((next_run - now).total_seconds()))
        await asyncio.sleep(sleep_seconds)
        target_date = datetime.now(app_tz).date()
        try:
            from tw_trading_calendar import calendar
            if calendar.session(target_date)['status'] != 'open':
                log.info('Taiwan chip scheduled sync skipped: calendar not open for %s', target_date)
                continue
            payload = await sync_taiwan_chips_for_day(sync_snapshot, target_date, logger=log)
            log.info(
                "Taiwan chip snapshot synced: requested=%s resolved=%s rows=%s source=%s",
                payload.get("requested_date"),
                payload.get("resolved_date"),
                payload.get("row_count"),
                payload.get("source"),
            )
        except Exception as exc:
            log.warning("Daily Taiwan chip sync failed: %s", exc)


async def daily_market_snapshot_sync_loop(
    archive_snapshot,
    app_tz: tzinfo,
    daily_sync_time: time_of_day,
    startup_delay_seconds: float = 20.0,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    await asyncio.sleep(max(0, startup_delay_seconds))

    while True:
        now = datetime.now(app_tz)
        next_run_date = now.date()
        next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        if now >= next_run:
            next_run_date += timedelta(days=1)
            next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        
        sleep_seconds = max(60, int((next_run - now).total_seconds()))
        await asyncio.sleep(sleep_seconds)
        
        target_date = datetime.now(app_tz).strftime("%Y-%m-%d")
        try:
            for market in ["TSE", "OTC"]:
                success = await archive_snapshot(market, target_date)
                if success:
                    log.info("Fubon market %s snapshot achieved for %s", market, target_date)
                else:
                    log.warning("Fubon market %s snapshot skipped or failed for %s", market, target_date)
        except Exception as exc:
            log.warning("Daily Fubon market snapshot sync failed: %s", exc)


async def daily_latest_sync_loop(
    sync_tracked_market_data,
    app_tz: tzinfo,
    daily_latest_sync_time: time_of_day,
    latest_data_sync_on_startup: bool = True,
    startup_delay_seconds: float = 15.0,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    await asyncio.sleep(max(0, startup_delay_seconds))
    if latest_data_sync_on_startup:
        try:
            await sync_tracked_market_data(reason="startup-latest")
        except Exception as exc:
            log.warning("Startup latest market sync failed: %s", exc)

    while True:
        now = datetime.now(app_tz)
        next_run_date = now.date()
        next_run = datetime.combine(next_run_date, daily_latest_sync_time, tzinfo=app_tz)
        if now >= next_run:
            next_run_date += timedelta(days=1)
            next_run = datetime.combine(next_run_date, daily_latest_sync_time, tzinfo=app_tz)
        sleep_seconds = max(60, int((next_run - now).total_seconds()))
        await asyncio.sleep(sleep_seconds)
        try:
            await sync_tracked_market_data(reason="daily-latest")
        except Exception as exc:
            log.warning("Daily latest market sync failed: %s", exc)


def _next_daily_window_start(now: datetime, start_time: time_of_day) -> datetime:
    candidate = datetime.combine(now.date(), start_time, tzinfo=now.tzinfo)
    if now >= candidate:
        candidate += timedelta(days=1)
    return candidate


def _window_stop_after(start_at: datetime, stop_time: time_of_day) -> datetime:
    stop_at = datetime.combine(start_at.date(), stop_time, tzinfo=start_at.tzinfo)
    if stop_at <= start_at:
        stop_at += timedelta(days=1)
    return stop_at


def _active_daily_window(
    now: datetime,
    start_time: time_of_day,
    stop_time: time_of_day,
) -> tuple[datetime, datetime] | None:
    """Return the active post-close window, including an overnight restart."""
    today_start = datetime.combine(now.date(), start_time, tzinfo=now.tzinfo)
    today_stop = datetime.combine(now.date(), stop_time, tzinfo=now.tzinfo)
    if start_time < stop_time:
        if today_start <= now < today_stop:
            return today_start, today_stop
        return None
    if now >= today_start:
        return today_start, today_stop + timedelta(days=1)
    if now < today_stop:
        return today_start - timedelta(days=1), today_stop
    return None


def _safe_float(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _tw_history_retry_needed(
    coverage: dict | None,
    *,
    target_date: str,
    min_latest_coverage_pct: float,
) -> bool:
    if not isinstance(coverage, dict):
        return True
    expected_date = str(coverage.get("expected_latest_date") or target_date)[:10]
    newest_date = str(coverage.get("newest_latest_date") or "")[:10]
    latest_pct = _safe_float(coverage.get("report_ready_coverage_pct", coverage.get("latest_coverage_pct")))
    if latest_pct is None:
        latest_pct = _safe_float(coverage.get("coverage_pct"))
    if expected_date and target_date and expected_date < target_date:
        return True
    if newest_date and expected_date and newest_date < expected_date:
        return True
    return latest_pct is None or latest_pct < min_latest_coverage_pct


async def _fetch_tw_history_retry_coverage(get_coverage, summary: dict | None, target_date=None) -> dict | None:
    if callable(get_coverage):
        return await get_coverage("1d", target_date=target_date) if target_date else await get_coverage("1d")
    if isinstance(summary, dict):
        coverage = summary.get("analysis_coverage") or summary.get("coverage")
        return coverage if isinstance(coverage, dict) else None
    return None


async def taiwan_full_history_sync_loop(
    sync_taiwan_full_history,
    app_tz: tzinfo,
    start_time: time_of_day,
    stop_time: time_of_day,
    startup_delay_seconds: float = 240.0,
    retry_interval_seconds: int = 1800,
    min_latest_coverage_pct: float = 99.0,
    get_analysis_coverage=None,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    await asyncio.sleep(max(0, startup_delay_seconds))
    allow_active_startup_window = True

    while True:
        now = datetime.now(app_tz)
        active_window = (
            _active_daily_window(now, start_time, stop_time)
            if allow_active_startup_window
            else None
        )
        if active_window is None:
            start_at = _next_daily_window_start(now, start_time)
            sleep_seconds = max(60, int((start_at - now).total_seconds()))
            await asyncio.sleep(sleep_seconds)
            run_started_at = datetime.now(app_tz)
            stop_at = _window_stop_after(run_started_at, stop_time)
            startup_window = False
        else:
            start_at, stop_at = active_window
            run_started_at = datetime.now(app_tz)
            startup_window = True
            log.info(
                "Taiwan daily K gap check starting inside active post-close window: "
                "window=%s..%s",
                start_at.isoformat(),
                stop_at.isoformat(),
            )
        allow_active_startup_window = False

        from tw_trading_calendar import calendar, CalendarUnavailable
        # Calendar notices may be temporarily unavailable during startup/network
        # recovery. Fail closed for data sync, but keep this persistent worker
        # alive so a later verified calendar can resume the same window.
        try:
            target_date = calendar.previous_or_same(start_at.date().isoformat())
        except CalendarUnavailable as exc:
            log.warning("Taiwan daily K sync waiting for verified calendar: %s", exc)
            allow_active_startup_window = True
            await asyncio.sleep(max(60, min(retry_interval_seconds or 300, 300)))
            continue
        # Fubon's historical candle publication is after the regular close.
        # Keep an already due or overnight window, but wait for its actual date.
        publish_at = datetime.combine(date.fromisoformat(target_date), time_of_day(16, 35), tzinfo=app_tz)
        if publish_at >= stop_at:
            log.warning("Taiwan daily K sync window ends before source publication for %s", target_date)
            continue
        remaining = (publish_at - datetime.now(app_tz)).total_seconds()
        if remaining > 0:
            log.info("Taiwan daily K sync waiting for historical source publication until %s", publish_at.isoformat())
            await asyncio.sleep(remaining)
        attempt = 1

        while datetime.now(app_tz) < stop_at:
            summary = None
            try:
                summary = await sync_taiwan_full_history(
                    reason=(
                        "startup-tw-daily-gap-check"
                        if startup_window and attempt == 1
                        else (
                            "scheduled-tw-daily-gap-check"
                            if attempt == 1
                            else "scheduled-tw-daily-gap-retry"
                        )
                    ),
                    stop_at=stop_at,
                    only_missing=True,
                    target_date=target_date,
                )
                log.info("Taiwan full history sync attempt %s finished: %s", attempt, summary)
            except Exception as exc:
                log.warning("Taiwan full history sync attempt %s failed: %s", attempt, exc)

            try:
                coverage = await _fetch_tw_history_retry_coverage(get_analysis_coverage, summary, target_date)
            except Exception as exc:
                coverage = None
                log.warning("Taiwan full history coverage check failed after attempt %s: %s", attempt, exc)

            if not _tw_history_retry_needed(
                coverage,
                target_date=target_date,
                min_latest_coverage_pct=min_latest_coverage_pct,
            ):
                log.info(
                    "Taiwan full history coverage ready for %s after attempt %s: %s",
                    target_date,
                    attempt,
                    coverage,
                )
                break

            if retry_interval_seconds <= 0:
                log.info("Taiwan full history retry disabled; latest coverage after attempt %s: %s", attempt, coverage)
                break

            next_retry_at = datetime.now(app_tz) + timedelta(seconds=retry_interval_seconds)
            if next_retry_at >= stop_at:
                log.warning(
                    "Taiwan full history still not ready for %s, but retry window closes at %s: %s",
                    target_date,
                    stop_at.isoformat(),
                    coverage,
                )
                break

            log.warning(
                "Taiwan full history not ready for %s after attempt %s; retrying in %ss. Coverage=%s",
                target_date,
                attempt,
                retry_interval_seconds,
                coverage,
            )
            await asyncio.sleep(retry_interval_seconds)
            attempt += 1


async def daily_paper_margin_sync_loop(
    sync_paper_trading_margins,
    app_tz: tzinfo,
    daily_sync_time: time_of_day,
    startup_delay_seconds: float = 25.0,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    await asyncio.sleep(max(0, startup_delay_seconds))
    try:
        summary = await sync_paper_trading_margins(reason="startup-paper-margin")
        log.info("Paper trading margin startup sync finished: %s", summary)
    except Exception as exc:
        log.warning("Startup paper trading margin sync failed: %s", exc)

    while True:
        now = datetime.now(app_tz)
        next_run_date = now.date()
        next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        if now >= next_run:
            next_run_date += timedelta(days=1)
            next_run = datetime.combine(next_run_date, daily_sync_time, tzinfo=app_tz)
        sleep_seconds = max(60, int((next_run - now).total_seconds()))
        await asyncio.sleep(sleep_seconds)
        try:
            summary = await sync_paper_trading_margins(reason="daily-paper-margin")
            log.info("Paper trading margin daily sync finished: %s", summary)
        except Exception as exc:
            log.warning("Daily paper trading margin sync failed: %s", exc)


def _normalize_order_levels(levels: Any) -> list[dict]:
    if not isinstance(levels, list):
        return []
    normalized = []
    for item in levels[:5]:
        if not isinstance(item, dict):
            continue
        try:
            normalized.append(
                {
                    "price": float(item.get("price")) if item.get("price") is not None else None,
                    "size": int(item.get("size")) if item.get("size") is not None else None,
                }
            )
        except (TypeError, ValueError):
            continue
    return normalized


def _coerce_positive_float(value: Any) -> Optional[float]:
    try:
        numeric = float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
    return numeric if numeric is not None and numeric > 0 else None


def _resolve_fubon_ticker(market_type: str, payload: dict) -> Optional[str]:
    symbol = str(payload.get("symbol") or "").strip().upper()
    if not symbol:
        return None
    if market_type == "stock":
        return fubon_market_to_ticker(symbol, payload.get("market"))
    return symbol


def _build_fubon_book_payload(ticker: str, payload: dict) -> dict:
    bids = _normalize_order_levels(payload.get("bids"))
    asks = _normalize_order_levels(payload.get("asks"))
    return {
        "ticker": ticker,
        "bid": bids[0].get("price") if bids else None,
        "ask": asks[0].get("price") if asks else None,
        "bid_size": bids[0].get("size") if bids else None,
        "ask_size": asks[0].get("size") if asks else None,
        "bids": bids,
        "asks": asks,
        "quote_timestamp": fubon_timestamp_to_iso(payload.get("time") or payload.get("lastUpdated")),
        "ts": int(time.time() * 1000),
    }


def _build_fubon_candle_payload(ticker: str, payload: dict) -> Optional[dict]:
    date_value = payload.get("date")
    if not date_value:
        return None
    close_price = _coerce_positive_float(payload.get("close"))
    if close_price is None:
        return None
    open_price = _coerce_positive_float(payload.get("open")) or close_price
    raw_high = _coerce_positive_float(payload.get("high"))
    raw_low = _coerce_positive_float(payload.get("low"))
    high_candidates = [value for value in [raw_high, open_price, close_price] if value is not None]
    low_candidates = [value for value in [raw_low, open_price, close_price] if value is not None]
    try:
        return {
            "ticker": ticker,
            "date": str(date_value).replace("Z", "+00:00"),
            "timeframe": str(payload.get("timeframe") or "1"),
            "open": open_price,
            "high": max(high_candidates),
            "low": min(low_candidates),
            "close": close_price,
            "volume": int(payload.get("volume") or 0),
            "average": float(payload.get("average")) if payload.get("average") is not None else None,
            "source": "fubon_neo",
            "ts": int(time.time() * 1000),
        }
    except (TypeError, ValueError):
        return None


async def fubon_ws_listener_loop(
    fubon_manager,
    broadcast_to_ticker,
    store_quote_to_db=None,
    session_refresh_seconds: float = 30.0,
    logger: logging.Logger | None = None,
    performance_metrics=None,
) -> None:
    log = logger or logging.getLogger(__name__)
    if not fubon_manager:
        return

    queue: asyncio.Queue = asyncio.Queue(maxsize=10000)
    loop = asyncio.get_running_loop()
    metrics = performance_metrics or realtime_performance_metrics

    def _on_fubon_message(message: dict) -> None:
        if loop.is_closed():
            return
        received_at = time.perf_counter()

        def _enqueue() -> None:
            try:queue.put_nowait((received_at, message))
            except asyncio.QueueFull:
                if hasattr(metrics,'record_ingress_drop'):metrics.record_ingress_drop()
                return
            metrics.record_ingress(message.get("channel"), queue.qsize())

        try:
            loop.call_soon_threadsafe(_enqueue)
        except RuntimeError:
            return

    async def _refresh_sessions_loop(refresh_sessions) -> None:
        while True:
            try:
                await refresh_sessions()
            except Exception as exc:
                log.debug("Fubon realtime session refresh skipped: %s", exc)
            await asyncio.sleep(session_refresh_seconds)

    refresh_task: asyncio.Task | None = None
    fubon_manager.register_message_handler(_on_fubon_message)
    try:
        await asyncio.sleep(3)
        if fubon_manager.connected:
            log.info("Fubon websocket listener is active")

        refresh_sessions = getattr(fubon_manager, "refresh_session_assignments", None)
        if callable(refresh_sessions):
            # Subscription acknowledgements can take seconds during recovery.
            # Keep draining market data while maintenance is waiting for them.
            refresh_task = asyncio.create_task(
                _refresh_sessions_loop(refresh_sessions), name="fubon-ws-session-refresh"
            )

        while True:
            try:
                received_at, message = await asyncio.wait_for(queue.get(), timeout=60)
            except asyncio.TimeoutError:
                continue

            try:
                if str(message.get("event") or "").strip().lower() != "data":
                    continue
                raw = message.get("data")
                if not isinstance(raw, dict):
                    continue
                market_type = str(message.get("market_type") or "stock").strip().lower()
                channel = str(message.get("channel") or "").strip().lower()
                ticker = _resolve_fubon_ticker(market_type, raw)
                if not ticker or not channel:
                    continue
                target_tickers = [ticker]
                resolver = getattr(fubon_manager, "resolve_broadcast_tickers", None)
                if callable(resolver):
                    resolved_targets = [item for item in resolver(ticker) if item]
                    if resolved_targets:
                        target_tickers = resolved_targets
                recorder = getattr(fubon_manager, "record_ws_message", None)
                if callable(recorder):
                    diagnostic_channel = "quote" if channel in {"aggregates", "trades"} else channel
                    # Do not mark a delayed exchange event as current solely
                    # because a local consumer just drained it from the queue.
                    event_stamp = (raw.get("date") if channel == "candles"
                                   else raw.get("lastUpdated") or raw.get("time"))
                    recorder(
                        ticker,
                        diagnostic_channel,
                        market_type=market_type,
                        account_id=message.get("account_id"),
                        target_tickers=tuple(target_tickers),
                        source_at=fubon_timestamp_to_iso(event_stamp),
                        dispatch_lag_seconds=max(0.0, time.perf_counter() - received_at),
                    )

                if channel == "aggregates":
                    for target_ticker in target_tickers:
                        quote_payload = build_fubon_quote_payload(target_ticker, raw, source="fubon_neo")
                        if not quote_payload:
                            continue
                        await broadcast_to_ticker(
                            target_ticker,
                            {
                                "type": "quote",
                                "ticker": target_ticker,
                                "data": quote_payload,
                                "ts": int(time.time() * 1000),
                            },
                        )
                        metrics.record_broadcast((time.perf_counter() - received_at) * 1000)
                        if callable(store_quote_to_db):
                            await store_quote_to_db(quote_payload)
                    continue

                if channel == "trades":
                    for target_ticker in target_tickers:
                        quote_payload = build_fubon_quote_payload(target_ticker, raw, source="fubon_neo")
                        if not quote_payload:
                            continue
                        await broadcast_to_ticker(
                            target_ticker,
                            {
                                "type": "quote",
                                "ticker": target_ticker,
                                "data": quote_payload,
                                "ts": int(time.time() * 1000),
                            },
                        )
                        metrics.record_broadcast((time.perf_counter() - received_at) * 1000)
                        if callable(store_quote_to_db):
                            await store_quote_to_db(quote_payload)
                    continue

                if channel == "books":
                    for target_ticker in target_tickers:
                        await broadcast_to_ticker(
                            target_ticker,
                            {
                                "type": "books",
                                "ticker": target_ticker,
                                "data": _build_fubon_book_payload(target_ticker, raw),
                                "ts": int(time.time() * 1000),
                            },
                        )
                        metrics.record_broadcast((time.perf_counter() - received_at) * 1000)
                    continue

                if channel == "candles":
                    for target_ticker in target_tickers:
                        candle_payload = _build_fubon_candle_payload(target_ticker, raw)
                        if not candle_payload:
                            continue
                        await broadcast_to_ticker(
                            target_ticker,
                            {
                                "type": "candle",
                                "ticker": target_ticker,
                                "data": candle_payload,
                                "ts": int(time.time() * 1000),
                            },
                        )
                        metrics.record_broadcast((time.perf_counter() - received_at) * 1000)
            except Exception as exc:
                log.warning("Fubon websocket message handling failed: %s", exc)
                await asyncio.sleep(1)
    finally:
        unregister = getattr(fubon_manager, "unregister_message_handler", None)
        if callable(unregister):
            with suppress(Exception):
                unregister(_on_fubon_message)
        if refresh_task is not None:
            refresh_task.cancel()
            with suppress(asyncio.CancelledError):
                await refresh_task


async def realtime_polling_loop(
    get_subscribed_tickers,
    fetch_and_store_quote_snapshot,
    broadcast_to_ticker,
    *,
    use_fubon_ws: bool = False,
    skip_poll_for_ticker: Callable[[str], bool] | None = None,
    poll_interval_seconds: float = 15.0,
    per_ticker_delay_seconds: float = 0.2,
    startup_delay_seconds: float = 5.0,
    logger: logging.Logger | None = None,
    cycle_completed: Callable[[], None] | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    await asyncio.sleep(max(0, startup_delay_seconds))
    while True:
        subscribed = list(get_subscribed_tickers())
        if subscribed:
            for ticker in subscribed:
                if use_fubon_ws and callable(skip_poll_for_ticker) and skip_poll_for_ticker(ticker):
                    continue
                try:
                    quote = await fetch_and_store_quote_snapshot(ticker)
                    if quote:
                        await broadcast_to_ticker(
                            ticker,
                            {
                                "type": "quote",
                                "ticker": ticker,
                                "data": quote,
                                "ts": int(time.time() * 1000),
                            },
                        )
                except Exception as exc:
                    log.debug("quote error %s: %s", ticker, exc)
                await asyncio.sleep(max(0, per_ticker_delay_seconds))
        if cycle_completed is not None:
            cycle_completed()
        await asyncio.sleep(max(1, poll_interval_seconds))


async def supervised_realtime_polling_loop(poll, update_state, *, logger, sleep=asyncio.sleep, clock=time.monotonic):
    """Restart only the quote fallback loop, after the prior worker has exited."""
    restarts = []
    retrying = False

    def cycle_completed():
        nonlocal retrying
        if retrying:
            retrying = False
            update_state(state="running", last_error=None, retry_delay_seconds=None)
            logger.info("Realtime quote polling completed a cycle after restart")

    while True:
        try:
            await poll(cycle_completed)
            raise RuntimeError("realtime_polling_stopped")
        except Exception as exc:
            stamp = clock()
            restarts = [attempt for attempt in restarts if stamp - attempt < 1800]
            if len(restarts) >= 2:
                raise
            restarts.append(stamp)
            retrying = True
            update_state(state="retrying", last_error=type(exc).__name__,
                         auto_restart_count=len(restarts), retry_delay_seconds=60)
            logger.warning("Realtime quote polling retry scheduled (%s/2): %s", len(restarts), type(exc).__name__)
        await sleep(60)


async def alert_evaluator_loop(
    evaluate_active_alerts,
    poll_interval_seconds: int,
    startup_delay_seconds: float = 10.0,
    logger: logging.Logger | None = None,
    fixed_cadence: bool = False,
) -> None:
    log = logger or logging.getLogger(__name__)
    await asyncio.sleep(max(0, startup_delay_seconds))
    deadline = time.monotonic()
    while True:
        try:
            triggered = await evaluate_active_alerts()
            if triggered:
                log.info("Alert evaluator triggered %s alert(s)", triggered)
        except Exception as exc:
            log.warning("Alert evaluator loop failed: %s", exc)
        if fixed_cadence:
            # Skip missed slots instead of racing to catch up or overlapping work.
            # Work duration must not accumulate into the next market sample time.
            interval = max(1, poll_interval_seconds)
            deadline += interval
            current = time.monotonic()
            if deadline <= current:
                deadline += (int((current - deadline) // interval) + 1) * interval
            await asyncio.sleep(max(0, deadline - current))
        else:
            await asyncio.sleep(poll_interval_seconds)


async def market_intelligence_sync_loop(
    sync_market_intelligence_snapshot,
    startup_sync_enabled: bool = True,
    interval_seconds: int = 6 * 60 * 60,
    startup_delay_seconds: float = 12.0,
    logger: logging.Logger | None = None,
) -> None:
    log = logger or logging.getLogger(__name__)
    await asyncio.sleep(max(0, startup_delay_seconds))
    if startup_sync_enabled:
        try:
            summary = await sync_market_intelligence_snapshot(reason="startup-market-intelligence")
            log.info("Market intelligence startup sync finished: %s", summary)
        except Exception as exc:
            log.warning("Market intelligence startup sync failed: %s", exc)
    while True:
        await asyncio.sleep(60)  # Per-source TTL/backoff controls actual network calls.
        try:
            summary = await sync_market_intelligence_snapshot(reason="scheduled-market-intelligence")
            log.info("Market intelligence scheduled sync finished: %s", summary)
        except Exception as exc:
            log.warning("Market intelligence scheduled sync failed: %s", exc)


class BackgroundScheduler:
    def __init__(
        self,
        settings: SchedulerSettings,
        dependencies: SchedulerDependencies,
        logger: logging.Logger | None = None,
    ):
        self._settings = settings
        self._deps = dependencies
        self._log = logger or logging.getLogger(__name__)
        self._tasks: list[asyncio.Task] = []
        self._task_states: dict[str, dict[str, Any]] = {}
        self._job_runs: dict[str, dict[str, Any]] = {}
        self._fubon_maintenance_state: dict[str, Any] = {
            "enabled": bool(settings.fubon_maintenance_restart_enabled),
            "state": "disabled" if not settings.fubon_maintenance_restart_enabled else "scheduled",
        }

    @property
    def task_count(self) -> int:
        return len(self._tasks)

    def health_summary(self) -> dict:
        tasks = []
        for task in self._tasks:
            name = task.get_name().replace("quantvision:", "", 1)
            tasks.append({
                "name": name,
                "done": task.done(),
                "cancelled": task.cancelled(),
                **self._task_states.get(name, {}),
            })
        failed_count = sum(1 for item in tasks if item.get("state") == "failed")
        unexpected_stopped_count = sum(
            1 for item in tasks
            if item.get("persistent") and item.get("state") == "completed"
        )
        active_count = sum(1 for task in self._tasks if not task.done())
        return {
            "running": active_count > 0,
            "business_failed_count": sum(bool(v.get('consecutive_failures')) for v in self._job_runs.values()),
            "task_count": len(self._tasks),
            "active_count": active_count,
            "failed_count": failed_count,
            "unexpected_stopped_count": unexpected_stopped_count,
            "tasks": tasks,
            "jobs": dict(self._job_runs),
            "fubon_maintenance_restart": dict(self._fubon_maintenance_state),
        }

    def record_job_result(
        self,
        name: str,
        *,
        success: bool,
        duration_seconds: float,
        details: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        finished_at = datetime.now().astimezone().isoformat()
        previous = self._job_runs.get(name, {})
        self._job_runs[name] = {
            **previous,
            "last_run_at": finished_at,
            "last_duration_seconds": round(max(0.0, duration_seconds), 3),
            "last_success_at": finished_at if success else previous.get("last_success_at"),
            "last_failure_at": finished_at if not success else previous.get("last_failure_at"),
            "last_error": None if success else str(error or "unknown error")[:500],
            "consecutive_failures": 0 if success else previous.get('consecutive_failures',0)+1,
            "details": details or {},
        }

    def _job_callback(self, name, callback):
        async def run():
            started = time.monotonic()
            self._job_runs.setdefault(name,{})['last_attempt_at'] = datetime.now().astimezone().isoformat()
            try:
                result = await callback()
                if name == "daily-stock-report":
                    # A successful poll may still report an unresolved delivery.
                    # The callback owner may hold confidential configuration.
                    output = _daily_report_output(result)
                    self.record_job_result(name, success=not output["alert"],
                        duration_seconds=time.monotonic() - started, details={"output": output},
                        error=output["status"] if output["alert"] else None)
                    return  # Avoid repeating idle status or private details in the polling log.
            except Exception as exc:
                if name == "daily-stock-report":
                    self.record_job_result(name, success=False, duration_seconds=time.monotonic() - started,
                                           error="daily_report_callback_failed")
                    raise RuntimeError("daily_report_callback_failed") from None
                from flow_storage import ArchiveCapacityError
                self.record_job_result(name,success=False,duration_seconds=time.monotonic()-started,
                    error=str(exc) if isinstance(exc,ArchiveCapacityError) else type(exc).__name__)
                raise
            owner = getattr(callback,'__self__',None)
            details = dict(getattr(owner,'_health',{}))
            if isinstance(result,dict):
                keys = ('status','date','persisted','pending_rollovers','persistence_failures',
                        'attempted','recovered','waiting','blocked')
                details['output'] = {key:value for key in keys if (value:=result.get(key)) is not None
                                     and type(value) in (str,int,bool)}
            calendar_unavailable = (name == 'stock-calendar-maintenance' and isinstance(result, dict)
                                    and result.get('status') == 'unavailable')
            self.record_job_result(name,success=not calendar_unavailable,duration_seconds=time.monotonic()-started,
                                   details=details,error='official_calendar_unavailable' if calendar_unavailable else None)
            return result
        return run

    def start(self) -> None:
        if self._tasks:
            return

        if self._deps.sync_security_status is not None:
            self._create_task('official-security-status', security_status_sync_loop(
                self._deps.sync_security_status, self._settings.app_tz, self._log))

        if self._settings.startup_download_enabled:
            self._create_task(
                "startup-download",
                startup_download(
                    tickers=self._deps.startup_download_tickers,
                    delay_seconds=self._settings.startup_download_delay_seconds,
                    fetch_history_for_ticker=self._deps.fetch_history_for_ticker,
                    logger=self._log,
                ),
                persistent=False,
            )
        else:
            self._log.info("Startup Yahoo history prefetch skipped (STARTUP_DOWNLOAD_ENABLED=false).")

        if self._settings.institutional_auto_sync_enabled:
            self._create_task(
                "institutional-sync",
                daily_institutional_sync_loop(
                    sync_snapshot=self._deps.sync_institutional_snapshot,
                    app_tz=self._settings.app_tz,
                    daily_sync_time=self._settings.institutional_sync_time or self._settings.daily_latest_sync_time,
                    logger=self._log,
                ),
            )
        else:
            self._log.info("Startup institutional snapshot sync skipped (INSTITUTIONAL_AUTO_SYNC_ENABLED=false).")

        if self._settings.taiwan_chip_auto_sync_enabled and self._deps.sync_taiwan_chip_snapshot:
            self._create_task(
                "taiwan-chip-sync",
                daily_taiwan_chip_sync_loop(
                    sync_snapshot=self._deps.sync_taiwan_chip_snapshot,
                    app_tz=self._settings.app_tz,
                    daily_sync_time=self._settings.taiwan_chip_sync_time or self._settings.daily_latest_sync_time,
                    logger=self._log,
                ),
            )
        else:
            self._log.info("Taiwan chip auto sync skipped (TAIWAN_CHIP_AUTO_SYNC_ENABLED=false).")

        if self._deps.archive_fubon_market_snapshot:
            self._create_task(
                "fubon-market-snapshot-sync",
                daily_market_snapshot_sync_loop(
                    archive_snapshot=self._deps.archive_fubon_market_snapshot,
                    app_tz=self._settings.app_tz,
                    daily_sync_time=self._settings.fubon_market_snapshot_sync_time
                    or self._settings.daily_latest_sync_time,
                    startup_delay_seconds=self._settings.fubon_market_snapshot_startup_delay_seconds,
                    logger=self._log,
                ),
            )

        self._create_task(
            "daily-latest-sync",
            daily_latest_sync_loop(
                sync_tracked_market_data=self._deps.sync_tracked_market_data,
                app_tz=self._settings.app_tz,
                daily_latest_sync_time=self._settings.tracked_market_sync_time
                or self._settings.daily_latest_sync_time,
                latest_data_sync_on_startup=self._settings.latest_data_sync_on_startup,
                startup_delay_seconds=self._settings.latest_sync_startup_delay_seconds,
                logger=self._log,
            ),
        )
        if self._settings.tw_full_history_sync_enabled and self._deps.sync_taiwan_full_history:
            self._create_task(
                "tw-full-history-sync",
                taiwan_full_history_sync_loop(
                    sync_taiwan_full_history=self._deps.sync_taiwan_full_history,
                    app_tz=self._settings.app_tz,
                    start_time=self._settings.tw_full_history_sync_start_time,
                    stop_time=self._settings.tw_full_history_sync_stop_time,
                    startup_delay_seconds=self._settings.tw_full_history_startup_delay_seconds,
                    retry_interval_seconds=self._settings.tw_full_history_retry_interval_seconds,
                    min_latest_coverage_pct=self._settings.tw_full_history_retry_min_latest_coverage_pct,
                    get_analysis_coverage=self._deps.get_taiwan_analysis_kline_coverage,
                    logger=self._log,
                ),
            )
        else:
            self._log.info("Taiwan full history sync skipped (TW_FULL_HISTORY_SYNC_ENABLED=false).")
        self._create_task(
            "realtime-polling",
            supervised_realtime_polling_loop(
                lambda cycle_completed: realtime_polling_loop(
                    get_subscribed_tickers=self._deps.get_subscribed_tickers,
                    fetch_and_store_quote_snapshot=self._deps.fetch_and_store_quote_snapshot,
                    broadcast_to_ticker=self._deps.broadcast_to_ticker,
                    use_fubon_ws=bool(self._deps.fubon_manager),
                    skip_poll_for_ticker=self._deps.skip_poll_for_ticker,
                    poll_interval_seconds=self._settings.realtime_poll_interval_seconds,
                    per_ticker_delay_seconds=self._settings.realtime_per_ticker_delay_seconds,
                    startup_delay_seconds=self._settings.realtime_poll_startup_delay_seconds,
                    logger=self._log,
                    cycle_completed=cycle_completed,
                ),
                lambda **state: self._task_states["realtime-polling"].update(state),
                logger=self._log,
            ),
        )
        if self._settings.overseas_quote_refresh_enabled and self._deps.quote_refresh_service:
            self._create_task(
                "overseas-quote-refresh",
                self._deps.quote_refresh_service.run(),
            )
        else:
            self._log.info(
                "Overseas quote scheduler skipped "
                "(OVERSEAS_QUOTE_REFRESH_ENABLED=false or service unavailable)."
            )

        if self._settings.paper_margin_auto_sync_enabled and self._deps.sync_paper_trading_margins:
            self._create_task(
                "paper-margin-sync",
                daily_paper_margin_sync_loop(
                    sync_paper_trading_margins=self._deps.sync_paper_trading_margins,
                    app_tz=self._settings.app_tz,
                    daily_sync_time=self._settings.paper_margin_sync_time or self._settings.daily_latest_sync_time,
                    startup_delay_seconds=self._settings.paper_margin_startup_delay_seconds,
                    logger=self._log,
                ),
            )
        else:
            self._log.info("Paper trading margin auto sync skipped (PAPER_MARGIN_AUTO_SYNC_ENABLED=false).")

        if self._deps.stock_flow_stream is not None:
            self._create_task('stock-flow-stream',self._deps.stock_flow_stream.run())
            self._create_task('stock-flow-maintenance',alert_evaluator_loop(
                self._job_callback('stock-flow-maintenance',self._deps.stock_flow_stream.maintain),
                poll_interval_seconds=60,startup_delay_seconds=35,logger=self._log))
        if self._deps.fubon_manager:
            self._create_task(
                "fubon-ws-listener",
                fubon_ws_listener_loop(
                    fubon_manager=self._deps.fubon_manager,
                    broadcast_to_ticker=self._deps.broadcast_to_ticker,
                    store_quote_to_db=self._deps.store_quote_to_db,
                    session_refresh_seconds=self._settings.fubon_ws_session_refresh_seconds,
                    logger=self._log,
                ),
            )

        if (
            self._settings.fubon_maintenance_restart_enabled
            and self._deps.get_fubon_unhealthy_channels
            and self._deps.request_service_restart
        ):
            self._create_task(
                "fubon-maintenance-restart",
                fubon_maintenance_restart_loop(
                    get_unhealthy_channels=self._deps.get_fubon_unhealthy_channels,
                    request_service_restart=self._deps.request_service_restart,
                    app_tz=self._settings.app_tz,
                    maintenance_time=self._settings.fubon_maintenance_restart_time,
                    unhealthy_grace_seconds=self._settings.fubon_ws_unhealthy_grace_seconds,
                    check_interval_seconds=self._settings.fubon_ws_health_check_interval_seconds,
                    weekdays_only=self._settings.fubon_maintenance_restart_weekdays_only,
                    state=self._fubon_maintenance_state,
                    record_result=self.record_job_result,
                    logger=self._log,
                ),
            )
        else:
            self._fubon_maintenance_state.update(
                {
                    "enabled": bool(self._settings.fubon_maintenance_restart_enabled),
                    "state": "disabled" if not self._settings.fubon_maintenance_restart_enabled else "unavailable",
                }
            )
            self._log.info(
                "Fubon maintenance restart skipped "
                "(disabled or restart dependencies unavailable)."
            )

        if self._settings.futopt_recorder_enabled and self._deps.futopt_candle_recorder:
            self._create_task(
                "futopt-candle-recorder",
                self._deps.futopt_candle_recorder.run(
                    app_tz=self._settings.app_tz,
                    poll_seconds=self._settings.futopt_recorder_poll_seconds,
                    backfill_interval_seconds=self._settings.futopt_recorder_backfill_interval_seconds,
                ),
            )
        else:
            self._log.info("Futopt candle recorder skipped (FUTOPT_RECORDER_ENABLED=false).")

        if self._deps.evaluate_opportunities is not None:
            self._create_task(
                "opportunity-tracker",
                alert_evaluator_loop(
                    evaluate_active_alerts=self._job_callback('opportunity-tracker',self._deps.evaluate_opportunities),
                    poll_interval_seconds=60,
                    startup_delay_seconds=30,
                    logger=self._log,
                ),
            )

        for name, callback, delay in (
            ('opportunity-market', self._deps.refresh_opportunity_market, 15),
            ('opportunity-minutes', self._deps.collect_opportunity_minutes, 25),
        ):
            if callback is not None:
                self._create_task(name, alert_evaluator_loop(self._job_callback(name,callback), poll_interval_seconds=60, startup_delay_seconds=delay, logger=self._log, fixed_cadence=name=='opportunity-market'))
        if self._deps.refresh_company_evidence is not None:
            self._create_task('company-evidence', alert_evaluator_loop(self._deps.refresh_company_evidence, poll_interval_seconds=1800, startup_delay_seconds=20, logger=self._log))
        if self._deps.repair_report_data is not None:
            self._create_task('report-data-repair', alert_evaluator_loop(
                self._job_callback('report-data-repair', self._deps.repair_report_data),
                poll_interval_seconds=1800, startup_delay_seconds=60, logger=self._log))
        if self._deps.daily_report_maintenance is not None:
            self._create_task("daily-stock-report", alert_evaluator_loop(
                self._job_callback("daily-stock-report", self._deps.daily_report_maintenance),
                poll_interval_seconds=60, startup_delay_seconds=45, logger=self._log))

        if self._deps.maintain_flow_archives is not None:
            self._create_task('flow-archive-maintenance', alert_evaluator_loop(
                evaluate_active_alerts=self._job_callback('flow-archive-maintenance', self._deps.maintain_flow_archives),
                poll_interval_seconds=300, startup_delay_seconds=90, logger=self._log))
        if self._deps.recover_paper_gap_bots is not None:
            self._create_task('paper-gap-recovery', alert_evaluator_loop(
                evaluate_active_alerts=self._job_callback('paper-gap-recovery', self._deps.recover_paper_gap_bots),
                poll_interval_seconds=30, startup_delay_seconds=150, logger=self._log))
        if self._deps.maintain_paper_bots is not None:
            self._create_task('paper-bot-ledger-and-expiry', alert_evaluator_loop(
                self._job_callback('paper-bot-ledger-and-expiry',self._deps.maintain_paper_bots),
                poll_interval_seconds=60,startup_delay_seconds=100,logger=self._log))
        if self._deps.refresh_stock_calendar is not None:
            self._create_task('stock-calendar-maintenance', alert_evaluator_loop(
                evaluate_active_alerts=self._job_callback('stock-calendar-maintenance', self._deps.refresh_stock_calendar),
                poll_interval_seconds=1800, startup_delay_seconds=2, logger=self._log))

        if self._deps.backfill_stock_minutes is not None:
            self._create_task('stock-minute-backfill', alert_evaluator_loop(
                evaluate_active_alerts=self._deps.backfill_stock_minutes,
                poll_interval_seconds=1800, startup_delay_seconds=45, logger=self._log))

        if self._deps.collect_minute_archive is not None:
            self._create_task('stock-minute-archive', alert_evaluator_loop(
                evaluate_active_alerts=self._job_callback('stock-minute-archive', self._deps.collect_minute_archive),
                poll_interval_seconds=2, startup_delay_seconds=50, logger=self._log))

        if self._deps.run_stock_research_pipeline is not None:
            self._create_task('stock-research-pipeline', alert_evaluator_loop(
                evaluate_active_alerts=self._job_callback('stock-research-pipeline', self._deps.run_stock_research_pipeline),
                poll_interval_seconds=900, startup_delay_seconds=90, logger=self._log))

        if self._deps.prepare_afterhours_report is not None:
            self._create_task('afterhours-report-preparation', alert_evaluator_loop(
                self._job_callback('afterhours-report-preparation',self._deps.prepare_afterhours_report),
                poll_interval_seconds=300,startup_delay_seconds=120,logger=self._log))
        if self._deps.maintain_evidence_backups is not None:
            self._create_task('market-and-research-backups', alert_evaluator_loop(
                self._job_callback('market-and-research-backups',self._deps.maintain_evidence_backups),
                poll_interval_seconds=1800,startup_delay_seconds=180,logger=self._log))

        if self._settings.alert_evaluator_enabled:
            self._create_task(
                "alert-evaluator",
                alert_evaluator_loop(
                    evaluate_active_alerts=self._deps.evaluate_active_alerts,
                    poll_interval_seconds=self._settings.alert_poll_interval_seconds,
                    startup_delay_seconds=self._settings.alert_startup_delay_seconds,
                    logger=self._log,
                ),
            )
        else:
            self._log.info("Alert evaluator skipped (ALERT_EVALUATOR_ENABLED=false).")

        if self._settings.market_intelligence_sync_enabled:
            self._create_task(
                "market-intelligence-sync",
                market_intelligence_sync_loop(
                    sync_market_intelligence_snapshot=self._deps.sync_market_intelligence_snapshot,
                    startup_sync_enabled=self._settings.market_intelligence_startup_sync,
                    interval_seconds=self._settings.market_intelligence_sync_interval_seconds,
                    startup_delay_seconds=self._settings.market_intelligence_startup_delay_seconds,
                    logger=self._log,
                ),
            )
        else:
            self._log.info("Market intelligence sync skipped (MARKET_INTELLIGENCE_SYNC_ENABLED=false).")

        if (
            self._settings.auto_backup_enabled
            and self._deps.create_mysql_backup
            and self._deps.get_mysql_backup_status
        ):
            self._create_task(
                "mysql-auto-backup",
                automatic_mysql_backup_loop(
                    create_backup=self._deps.create_mysql_backup,
                    get_backup_status=self._deps.get_mysql_backup_status,
                    interval_hours=self._settings.auto_backup_interval_hours,
                    initial_delay_seconds=self._settings.auto_backup_initial_delay_seconds,
                    max_age_hours=self._settings.auto_backup_max_age_hours,
                    record_result=self.record_job_result,
                    logger=self._log,
                ),
            )
        else:
            self._log.info("Automatic MySQL backup skipped (AUTO_BACKUP_ENABLED=false or backup dependencies unavailable).")

    async def shutdown(self) -> None:
        for task in self._tasks:
            if not task.done():
                task.cancel()
        for task in self._tasks:
            # Failures are already logged and retained in task telemetry.
            with suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()

    def _create_task(self, name: str, coroutine, *, persistent: bool = True) -> asyncio.Task:
        async def tracked():
            state = self._task_states[name]
            state["state"] = "running"
            state["started_at"] = datetime.now().astimezone().isoformat()
            try:
                result = await coroutine
                state["state"] = "completed"
                return result
            except asyncio.CancelledError:
                state["state"] = "cancelled"
                raise
            except Exception as exc:
                state["state"] = "failed"
                state["last_error"] = str(exc)[:500]
                self._log.exception("Background task %s stopped unexpectedly: %s", name, exc)
                raise
            finally:
                state["stopped_at"] = datetime.now().astimezone().isoformat()

        self._task_states[name] = {
            "state": "scheduled",
            "persistent": bool(persistent),
            "started_at": None,
            "stopped_at": None,
            "last_error": None,
        }
        task = asyncio.create_task(tracked(), name=f"quantvision:{name}")

        def consume_result(finished: asyncio.Task) -> None:
            if finished.cancelled():
                # A task can be cancelled before ``tracked`` gets its first turn.
                # Explicitly close the original coroutine to avoid leaking it.
                if self._task_states[name]["state"] == "scheduled" and inspect.iscoroutine(coroutine):
                    coroutine.close()
                return
            finished.exception()

        task.add_done_callback(consume_result)
        self._tasks.append(task)
        return task
