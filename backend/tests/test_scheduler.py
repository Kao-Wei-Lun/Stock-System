from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo
import asyncio

import pytest

from scheduler import (
    BackgroundScheduler,
    SchedulerDependencies,
    SchedulerSettings,
    _active_daily_window,
    _tw_history_retry_needed,
    automatic_mysql_backup_loop,
    fubon_ws_listener_loop,
)


@pytest.mark.anyio
async def test_scheduler_starts_enabled_tasks_and_shutdowns():
    events = []

    async def fetch_history_for_ticker(ticker):
        events.append(("history", ticker))
        await asyncio.sleep(0)
        return 24

    async def sync_institutional_snapshot():
        events.append(("institutional",))
        await asyncio.sleep(0)
        return {"query_date": "2026-04-04", "resolved_date": "2026-04-03"}

    async def sync_taiwan_chip_snapshot(*args, **kwargs):
        events.append(("taiwan-chip", args[0].isoformat() if args else "startup"))
        await asyncio.sleep(0)
        return {"requested_date": "2026-04-04", "resolved_date": "2026-04-03", "row_count": 1200, "source": "twse_t86"}

    async def sync_tracked_market_data(**kwargs):
        events.append(("sync", kwargs.get("reason")))
        await asyncio.sleep(0)
        return {"reason": kwargs.get("reason")}

    async def fetch_and_store_quote_snapshot(_ticker):
        return None

    async def evaluate_active_alerts():
        return 0

    async def sync_market_intelligence_snapshot(**kwargs):
        events.append(("market-intelligence", kwargs.get("reason")))
        await asyncio.sleep(0)
        return {"reason": kwargs.get("reason")}

    def get_subscribed_tickers():
        return []

    async def broadcast_to_ticker(_ticker, _payload):
        return None

    scheduler = BackgroundScheduler(
        settings=SchedulerSettings(
            startup_download_enabled=True,
            institutional_auto_sync_enabled=True,
            taiwan_chip_auto_sync_enabled=True,
            latest_data_sync_on_startup=False,
            alert_evaluator_enabled=True,
            market_intelligence_sync_enabled=True,
            market_intelligence_startup_sync=False,
            alert_poll_interval_seconds=3600,
            app_tz=timezone.utc,
            daily_latest_sync_time=time(23, 59),
            startup_download_delay_seconds=0,
        ),
        dependencies=SchedulerDependencies(
            startup_download_tickers=["AAPL"],
            fetch_history_for_ticker=fetch_history_for_ticker,
            sync_institutional_snapshot=sync_institutional_snapshot,
            sync_taiwan_chip_snapshot=sync_taiwan_chip_snapshot,
            sync_tracked_market_data=sync_tracked_market_data,
            fetch_and_store_quote_snapshot=fetch_and_store_quote_snapshot,
            evaluate_active_alerts=evaluate_active_alerts,
            maintain_flow_archives=evaluate_active_alerts,
            sync_market_intelligence_snapshot=sync_market_intelligence_snapshot,
            get_subscribed_tickers=get_subscribed_tickers,
            broadcast_to_ticker=broadcast_to_ticker,
        ),
    )

    scheduler.start()
    await asyncio.sleep(0.05)

    assert scheduler.task_count == 8
    assert any(t["name"] == "flow-archive-maintenance" for t in scheduler.health_summary()["tasks"])
    assert ("history", "AAPL") in events
    assert ("institutional",) in events
    assert ("taiwan-chip", "startup") in events

    await scheduler.shutdown()

    assert scheduler.task_count == 0


@pytest.mark.anyio
async def test_scheduler_skips_optional_jobs_when_disabled():
    async def noop_async(*_args, **_kwargs):
        await asyncio.sleep(0)
        return {}

    scheduler = BackgroundScheduler(
        settings=SchedulerSettings(
            startup_download_enabled=False,
            institutional_auto_sync_enabled=False,
            taiwan_chip_auto_sync_enabled=False,
            latest_data_sync_on_startup=False,
            alert_evaluator_enabled=False,
            market_intelligence_sync_enabled=False,
            market_intelligence_startup_sync=False,
            alert_poll_interval_seconds=3600,
            app_tz=timezone.utc,
            daily_latest_sync_time=time(23, 59),
        ),
        dependencies=SchedulerDependencies(
            startup_download_tickers=[],
            fetch_history_for_ticker=noop_async,
            sync_institutional_snapshot=noop_async,
            sync_taiwan_chip_snapshot=noop_async,
            sync_tracked_market_data=noop_async,
            fetch_and_store_quote_snapshot=noop_async,
            evaluate_active_alerts=noop_async,
            sync_market_intelligence_snapshot=noop_async,
            get_subscribed_tickers=lambda: [],
            broadcast_to_ticker=noop_async,
        ),
    )

    scheduler.start()

    assert scheduler.task_count == 2

    await scheduler.shutdown()

    assert scheduler.task_count == 0


@pytest.mark.anyio
async def test_scheduler_repeated_start_shutdown_does_not_leak_tasks():
    async def noop(*_args, **_kwargs):
        await asyncio.sleep(3600)

    scheduler = BackgroundScheduler(
        settings=SchedulerSettings(
            startup_download_enabled=False,
            institutional_auto_sync_enabled=False,
            taiwan_chip_auto_sync_enabled=False,
            latest_data_sync_on_startup=False,
            alert_evaluator_enabled=False,
            market_intelligence_sync_enabled=False,
            market_intelligence_startup_sync=False,
            alert_poll_interval_seconds=3600,
            app_tz=timezone.utc,
            daily_latest_sync_time=time(23, 59),
        ),
        dependencies=SchedulerDependencies(
            startup_download_tickers=[], fetch_history_for_ticker=noop,
            sync_institutional_snapshot=noop, sync_taiwan_chip_snapshot=noop,
            sync_tracked_market_data=noop, fetch_and_store_quote_snapshot=noop,
            evaluate_active_alerts=noop, sync_market_intelligence_snapshot=noop,
            get_subscribed_tickers=lambda: [], broadcast_to_ticker=noop,
        ),
    )

    for _ in range(10):
        scheduler.start()
        await asyncio.sleep(0)
        assert scheduler.health_summary()["active_count"] == 2
        await scheduler.shutdown()
        assert scheduler.task_count == 0


@pytest.mark.anyio
async def test_automatic_backup_creates_stale_backup_and_records_success():
    created = []
    records = []

    def get_status():
        return {"healthy": bool(created), "backup_id": "critical-1" if created else None, "scope": "critical"}

    def create_backup():
        created.append(True)
        return {"backup_id": "critical-1", "scope": "critical"}

    task = asyncio.create_task(automatic_mysql_backup_loop(
        create_backup=create_backup,
        get_backup_status=get_status,
        interval_hours=24,
        initial_delay_seconds=0,
        record_result=lambda name, **result: records.append((name, result)),
    ))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert created == [True]
    assert records[0][0] == "mysql-auto-backup"
    assert records[0][1]["success"] is True
    assert records[0][1]["details"]["created"] is True


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("previous_age_hours", "expected_created", "expected_delay"),
    [(24.53, True, 24 * 3600), (20, False, 4 * 3600)],
)
async def test_automatic_backup_uses_due_time_before_health_warning(
    previous_age_hours, expected_created, expected_delay,
):
    created = []
    delays = []

    def get_status():
        return {"healthy": True, "age_hours": 0 if created else previous_age_hours}

    def create_backup():
        created.append(True)
        return {"verified": True}

    async def sleep_until_next_check(seconds):
        delays.append(seconds)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await automatic_mysql_backup_loop(
            create_backup=create_backup,
            get_backup_status=get_status,
            interval_hours=24,
            max_age_hours=36,
            initial_delay_seconds=0,
            sleep=sleep_until_next_check,
        )

    assert bool(created) is expected_created
    assert delays == [expected_delay]


@pytest.mark.anyio
async def test_automatic_backup_retries_when_no_verified_backup_is_published():
    failures = []
    delays = []

    async def sleep_until_next_check(seconds):
        delays.append(seconds)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await automatic_mysql_backup_loop(
            create_backup=lambda: {"verified": False},
            get_backup_status=lambda: {"healthy": False},
            interval_hours=24,
            initial_delay_seconds=0,
            record_result=lambda name, **result: failures.append((name, result)),
            sleep=sleep_until_next_check,
        )

    assert len(failures) == 1
    assert failures[0][0] == "mysql-auto-backup"
    assert failures[0][1]["success"] is False
    assert delays == [3600]


@pytest.mark.anyio
async def test_scheduler_health_exposes_failed_task_details():
    async def fail():
        raise RuntimeError("scheduled failure")

    async def noop(*_args, **_kwargs):
        await asyncio.sleep(3600)

    scheduler = BackgroundScheduler(
        settings=SchedulerSettings(
            startup_download_enabled=False,
            institutional_auto_sync_enabled=False,
            taiwan_chip_auto_sync_enabled=False,
            latest_data_sync_on_startup=False,
            alert_evaluator_enabled=False,
            market_intelligence_sync_enabled=False,
            market_intelligence_startup_sync=False,
            alert_poll_interval_seconds=3600,
            app_tz=timezone.utc,
            daily_latest_sync_time=time(23, 59),
        ),
        dependencies=SchedulerDependencies(
            startup_download_tickers=[], fetch_history_for_ticker=noop,
            sync_institutional_snapshot=noop, sync_taiwan_chip_snapshot=noop,
            sync_tracked_market_data=noop, fetch_and_store_quote_snapshot=noop,
            evaluate_active_alerts=noop, sync_market_intelligence_snapshot=noop,
            get_subscribed_tickers=lambda: [], broadcast_to_ticker=noop,
        ),
    )
    scheduler._create_task("failure-probe", fail())
    await asyncio.sleep(0.02)

    health = scheduler.health_summary()
    failed = next(item for item in health["tasks"] if item["name"] == "failure-probe")
    assert health["failed_count"] == 1
    assert failed["state"] == "failed"
    assert failed["last_error"] == "scheduled failure"
    await scheduler.shutdown()


def test_active_daily_window_supports_restart_during_post_close_window():
    app_tz = ZoneInfo("Asia/Taipei")

    evening = _active_daily_window(
        datetime(2026, 7, 30, 16, 0, tzinfo=app_tz),
        time(14, 0),
        time(8, 0),
    )
    overnight = _active_daily_window(
        datetime(2026, 7, 31, 2, 0, tzinfo=app_tz),
        time(14, 0),
        time(8, 0),
    )

    assert evening == (
        datetime(2026, 7, 30, 14, 0, tzinfo=app_tz),
        datetime(2026, 7, 31, 8, 0, tzinfo=app_tz),
    )
    assert overnight == evening
    assert _active_daily_window(
        datetime(2026, 7, 31, 10, 0, tzinfo=app_tz),
        time(14, 0),
        time(8, 0),
    ) is None
    assert _active_daily_window(
        datetime(2026, 7, 31, 8, 0, tzinfo=app_tz),
        time(14, 0),
        time(8, 0),
    ) is None
    assert _active_daily_window(
        datetime(2026, 7, 31, 14, 0, tzinfo=app_tz),
        time(14, 0),
        time(8, 0),
    ) is not None


def test_tw_history_retry_needed_checks_resolved_market_date_and_latest_coverage():
    assert _tw_history_retry_needed(
        {
            "expected_latest_date": "2026-05-25",
            "newest_latest_date": "2026-05-25",
            "latest_coverage_pct": 79.9,
        },
        target_date="2026-05-25",
        min_latest_coverage_pct=80,
    )
    assert _tw_history_retry_needed(
        {
            "expected_latest_date": "2026-05-25",
            "newest_latest_date": "2026-05-22",
            "latest_coverage_pct": 99.0,
        },
        target_date="2026-05-25",
        min_latest_coverage_pct=80,
    )
    assert not _tw_history_retry_needed(
        {
            "expected_latest_date": "2026-05-22",
            "newest_latest_date": "2026-05-22",
            "latest_coverage_pct": 99.0,
        },
        target_date="2026-05-22",
        min_latest_coverage_pct=80,
    )
    assert not _tw_history_retry_needed(
        {
            "expected_latest_date": "2026-05-25",
            "newest_latest_date": "2026-05-25",
            "latest_coverage_pct": 99.0,
        },
        target_date="2026-05-25",
        min_latest_coverage_pct=99,
    )


@pytest.mark.anyio
async def test_fubon_ws_listener_broadcasts_quote_and_books_messages():
    messages = []
    stored_quotes = []

    async def broadcast_to_ticker(ticker, payload):
        messages.append((ticker, payload))

    async def store_quote_to_db(payload):
        stored_quotes.append(payload)
        return payload

    class FakeFubonManager:
        def __init__(self):
            self.connected = True
            self.handler = None
            self.unregistered = None
            self.start_stock_calls = 0
            self.start_futopt_calls = 0
            self.recorded_messages = []

        def register_message_handler(self, handler):
            self.handler = handler

        def unregister_message_handler(self, handler):
            self.unregistered = handler

        def start_ws_stock(self):
            self.start_stock_calls += 1
            return True

        def start_ws_futopt(self):
            self.start_futopt_calls += 1
            return True

        def record_ws_message(self, ticker, channel, **kwargs):
            self.recorded_messages.append((ticker, channel, kwargs))

    manager = FakeFubonManager()
    task = asyncio.create_task(
        fubon_ws_listener_loop(
            fubon_manager=manager,
            broadcast_to_ticker=broadcast_to_ticker,
            store_quote_to_db=store_quote_to_db,
        )
    )

    await asyncio.sleep(3.1)
    manager.handler(
        {
            "event": "data",
            "market_type": "stock",
            "channel": "aggregates",
            "data": {
                "symbol": "2330",
                "market": "TSE",
                "exchange": "TWSE",
                "name": "台積電",
                "previousClose": 810,
                "openPrice": 815,
                "highPrice": 818,
                "lowPrice": 812,
                "closePrice": 817,
                "change": 7,
                "changePercent": 0.86,
                "bids": [{"price": 816, "size": 21}],
                "asks": [{"price": 817, "size": 15}],
                "total": {"tradeVolume": 12345},
                "lastUpdated": 1712805300000000,
            },
        }
    )
    manager.handler(
        {
            "event": "data",
            "market_type": "stock",
            "channel": "books",
            "data": {
                "symbol": "2330",
                "market": "TSE",
                "bids": [{"price": 816, "size": 21}],
                "asks": [{"price": 817, "size": 15}],
                "time": 1712805300000000,
            },
        }
    )

    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert manager.unregistered is manager.handler
    assert manager.start_stock_calls == 0
    assert manager.start_futopt_calls == 0
    assert stored_quotes[0]["ticker"] == "2330.TW"
    assert stored_quotes[0]["is_delayed"] is False
    assert messages[0][0] == "2330.TW"
    assert messages[0][1]["type"] == "quote"
    assert messages[1][1]["type"] == "books"
    assert manager.recorded_messages[0][0:2] == ("2330.TW", "quote")
    assert manager.recorded_messages[1][0:2] == ("2330.TW", "books")
