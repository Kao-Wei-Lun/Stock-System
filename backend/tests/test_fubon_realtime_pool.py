import asyncio

import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import fubon_realtime_pool as realtime_pool_module
from fubon_realtime_pool import FubonRealtimeSubscriptionPool, RealtimeAssignment
import repositories.fubon_accounts as fubon_accounts_repository


def _expire_ack_backoff(pool):
    assert pool._ack_backoff
    for key, (attempts, _, epoch) in pool._ack_backoff.items():
        pool._ack_backoff[key] = (attempts, 0.0, epoch)


@pytest.mark.anyio
async def test_stalled_stock_preserves_futures_and_does_not_rebuild_unopened_socket():
    manager = WatchdogManager(1, stock_state="disconnected", stock_desired=0,
                              futopt_state="connected", futopt_desired=3)
    pool = FubonRealtimeSubscriptionPool(manager)
    pool._managers = {1: manager}
    manager.subscribe_stock_async = AsyncMock(side_effect=TimeoutError())
    await pool.ensure_source_tickers("stock-capital-flow", ["2330.TW"])
    pool.reconnect_account = AsyncMock()
    for _ in range(3):
        await pool.recover_stalled_ws_channels()
    assert manager.subscribe_stock_async.await_count == 1
    assert not pool._assignments
    pool.reconnect_account.assert_not_awaited()
    manager.reconnect_status["stock"]["state"] = "degraded"
    assert pool._select_orphan_recovery_manager("stock") is None
    await pool.ensure_source_tickers("futopt_recorder", ["TXFA7"])
    assert pool._assignments["TXFA7"].account_id == 1
    _expire_ack_backoff(pool)
    await pool._ensure_assignment("2330.TW")
    assert manager.subscribe_stock_async.await_count == 2
    assert next(iter(pool._ack_backoff.values()))[0] == 2
    manager.subscribe_stock_async = AsyncMock(return_value="restored")
    manager.reconnect_status["stock"]["state"] = "connected"
    pool._session_epochs[1] += 1
    await pool._ensure_assignment("2330.TW")
    assert not pool._ack_backoff and "2330.TW" in pool._assignments


class FakeManager:
    def __init__(self, account_id, ws_mode="Normal"):
        self.active_account_id = account_id
        self.connected = True
        self.ws_mode = ws_mode
        self.subscribed = []
        self.unsubscribed = []
        self.handlers = []
        self.quote_requests = []
        self.stock_started = 0
        self.futopt_started = 0
        self.recovery_handler = None
        self.completed_recoveries = []

    def register_message_handler(self, handler):
        self.handlers.append(handler)

    def unregister_message_handler(self, handler):
        self.handlers = [item for item in self.handlers if item is not handler]

    async def subscribe_stock_async(self, symbol, channel, timeout=2.5):
        self.subscribed.append(("stock", symbol, channel, timeout))
        return f"{symbol}-{channel}"

    async def subscribe_futopt_async(self, symbol, channel, after_hours=False, timeout=2.5):
        self.subscribed.append(("futopt", symbol, channel, after_hours, timeout))
        return f"{symbol}-{channel}"

    def unsubscribe_stock(self, symbol, channel):
        self.unsubscribed.append(("stock", symbol, channel))

    def unsubscribe_futopt(self, symbol, channel, after_hours=False):
        self.unsubscribed.append(("futopt", symbol, channel, after_hours))

    def shutdown(self):
        self.connected = False

    def start_ws_stock(self):
        self.stock_started += 1
        return True

    def start_ws_futopt(self):
        self.futopt_started += 1
        return True

    def set_ws_recovery_handler(self, handler):
        self.recovery_handler = handler

    def complete_ws_recovery_request(self, market_type, **kwargs):
        self.completed_recoveries.append((market_type, kwargs))

    async def fetch_stock_quote(self, symbol):
        self.quote_requests.append(symbol)
        return {
            "symbol": symbol,
            "market": "TSE",
            "exchange": "TWSE",
            "price": 817,
            "bid": 816,
            "ask": 817,
            "volume": 12345,
            "time": 1685338200000000,
        }


class WatchdogManager(FakeManager):
    def __init__(
        self,
        account_id,
        *,
        stock_state="connected",
        stock_pending=False,
        stock_desired=0,
        futopt_state="connected",
        futopt_pending=False,
        futopt_desired=0,
    ):
        super().__init__(account_id)
        self.reconnect_status = {
            "stock": {
                "state": stock_state,
                "pending": stock_pending,
                "desired_subscription_count": stock_desired,
                "last_error_category": "transient" if stock_state != "connected" else None,
            },
            "futopt": {
                "state": futopt_state,
                "pending": futopt_pending,
                "desired_subscription_count": futopt_desired,
                "last_error_category": "transient" if futopt_state != "connected" else None,
            },
        }

    def get_reconnect_status(self):
        return self.reconnect_status


class FakeDb:
    def __init__(self):
        self.notifications = []

    async def create_notification(self, payload):
        self.notifications.append(payload)
        return payload


@pytest.mark.anyio
async def test_blocked_account_does_not_hold_global_assignment_lock():
    primary, second = FakeManager(1), FakeManager(2)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary, 2: second}
    gate, entered = asyncio.Event(), asyncio.Event()
    original = primary.subscribe_stock_async
    async def slow(*args, **kwargs):
        entered.set(); await gate.wait()
        return await original(*args, **kwargs)
    primary.subscribe_stock_async = slow
    pool._source_tickers['test'] = {'2330.TW', '2317.TW'}
    first = asyncio.create_task(pool._ensure_assignment('2330.TW'))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(pool._ensure_assignment('2317.TW'), 1)
        assert pool._assignments['2317.TW'].account_id == 2
        pool._source_tickers['test'].remove('2330.TW')
        gate.set(); await first
        assert '2330.TW' not in pool._assignments
        assert primary.unsubscribed
    finally:
        gate.set(); await first


@pytest.mark.anyio
async def test_ack_timeout_has_explicit_reason_and_cancel_rolls_back_channels():
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary}
    async def timeout(symbol, channel, **kwargs):
        if channel == 'books': raise TimeoutError()
        return 'ack'
    primary.subscribe_stock_async = timeout
    await pool.set_source_tickers('test', ['2330.TW'])
    assert pool._subscription_failures['2330.TW']['reason'] == 'ack_timeout'
    assert primary.unsubscribed == [('stock', '2330', 'aggregates')]
    assert not pool._physical_subscriptions


@pytest.mark.anyio
@pytest.mark.parametrize("mode,active,inactive", [("Normal", "aggregates", "trades"), ("Speed", "trades", "aggregates")])
async def test_stock_stream_must_match_current_account_and_subscribed_channel(mode, active, inactive):
    manager = FakeManager(1, ws_mode=mode)
    pool = FubonRealtimeSubscriptionPool(manager)
    pool._managers = {1: manager}
    await pool.set_source_tickers("test", ["2330.TW", "TXFA7"])
    assert pool.matches_stock_assignment("2330.TW", 1, active)
    assert pool.matches_stock_assignment("2330.TW", 1, "books")
    assert not pool.matches_stock_assignment("2330.TW", 1, inactive)
    assert not pool.matches_stock_assignment("2330.TW", 2, active)
    assert not pool.matches_stock_assignment("TXFA7", 1, active)
    assert not pool.matches_stock_assignment("2317.TW", 1, active)


@pytest.mark.anyio
async def test_confirmed_delivery_and_freshness_are_distinct():
    stamp=datetime(2026,11,16,2,tzinfo=timezone.utc)
    manager=FakeManager(1);pool=FubonRealtimeSubscriptionPool(manager,utcnow=lambda:stamp)
    pool._managers={1:manager}
    await pool.set_source_tickers('test',['2330.TW'])
    state=pool.get_source_assignment_status('test')
    assert state['ready'] and not state['data_ready'] and state['awaiting_data_tickers']==['2330.TW']
    pool.record_ws_message('2330.TW','quote',account_id=2)
    assert not pool.get_source_assignment_status('test')['received_tickers']
    pool.record_ws_message('2330.TW','quote',account_id=1)
    assert pool.get_source_assignment_status('test')['data_ready']
    stamp+=timedelta(minutes=10)
    state=pool.get_source_assignment_status('test')
    assert state['received_tickers']==['2330.TW'] and not state['fresh_tickers'] and state['ready']


class WarmupManager(FakeManager):
    def __init__(self, account_id, *, release=None, fail=False):
        super().__init__(account_id)
        self.connected = False
        self.release = release
        self.fail = fail
        self.init_calls = []
        self.stock_started = 0
        self.futopt_started = 0

    async def _init_with_account(self, account, _repo):
        self.init_calls.append(account["id"])
        if self.release is not None:
            await self.release.wait()
        if self.fail:
            raise RuntimeError("account login failed")
        self.connected = True
        return True

    def start_ws_stock(self):
        self.stock_started += 1

    def start_ws_futopt(self):
        self.futopt_started += 1


class WarmupDb(FakeDb):
    async def get_watchlist_groups(self):
        return []


class WarmupRepo:
    accounts = []

    def __init__(self, _db):
        pass

    async def list_enabled_accounts_with_secrets(self):
        return list(self.accounts)


class ReconnectRepo:
    account = {"id": 1, "is_active": True, "is_enabled": True}

    def __init__(self, _db):
        pass

    async def get_account_with_secrets(self, account_id):
        return dict(self.account) if int(account_id) == int(self.account["id"]) else None


class RebuildManager(FakeManager):
    def __init__(self, account_id):
        super().__init__(account_id)
        self.init_calls = []
        self.shutdown_calls = 0
        self.force_reconnect_calls = []

    async def _init_with_account(self, account, _repo):
        self.init_calls.append(account["id"])
        self.active_account_id = account["id"]
        self.connected = True
        return True

    def shutdown(self):
        self.shutdown_calls += 1
        self.connected = False

    def force_reconnect_ws(self, market_type):
        self.force_reconnect_calls.append(market_type)
        raise AssertionError("closed websocket clients must not be reused")


@pytest.mark.anyio
async def test_background_warmup_does_not_block_application_readiness(monkeypatch):
    release = asyncio.Event()
    primary = WarmupManager(1, release=release)
    pool = FubonRealtimeSubscriptionPool(primary)
    WarmupRepo.accounts = [{"id": 1, "is_active": True, "is_enabled": True}]
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", WarmupRepo)

    task = pool.start_background_warmup(WarmupDb())
    assert pool.get_warmup_status()["state"] == "scheduled"
    await asyncio.sleep(0)
    assert pool.get_warmup_status()["state"] == "running"
    assert task.done() is False

    release.set()
    assert await task is True
    status = pool.get_warmup_status()
    assert status["state"] == "ready"
    assert status["connected_account_count"] == 1
    assert primary.stock_started == 0
    assert primary.futopt_started == 0


@pytest.mark.anyio
async def test_session_refresh_does_not_reconnect_partially_initialized_warmup_account(monkeypatch):
    release = asyncio.Event()
    primary = WarmupManager(1, release=release)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool.reconnect_account = AsyncMock(return_value={"success": True})
    WarmupRepo.accounts = [{"id": 1, "is_active": True, "is_enabled": True}]
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", WarmupRepo)

    task = pool.start_background_warmup(WarmupDb())
    await asyncio.sleep(0)
    assert pool.get_warmup_status()["state"] == "running"

    await pool.refresh_session_assignments()

    pool.reconnect_account.assert_not_awaited()
    release.set()
    assert await task is True


@pytest.mark.anyio
async def test_account_warmup_failure_does_not_cancel_remaining_accounts(monkeypatch):
    primary = WarmupManager(1, fail=True)
    secondary = WarmupManager(2)
    pool = FubonRealtimeSubscriptionPool(primary)
    WarmupRepo.accounts = [
        {"id": 1, "is_active": True, "is_enabled": True},
        {"id": 2, "is_active": False, "is_enabled": True},
    ]
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", WarmupRepo)
    monkeypatch.setattr(realtime_pool_module, "FubonSDKManager", lambda: secondary)

    connected = await pool.init_from_db(WarmupDb())

    assert connected is True
    assert primary.connected is False
    assert secondary.connected is True
    assert secondary.stock_started == 0
    assert secondary.futopt_started == 0


@pytest.mark.anyio
async def test_warmup_configuration_failure_disables_automatic_retry(monkeypatch):
    primary = WarmupManager(1, fail=True)
    pool = FubonRealtimeSubscriptionPool(primary)
    WarmupRepo.accounts = [{"id": 1, "is_active": True, "is_enabled": True}]
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", WarmupRepo)

    assert await pool.init_from_db(WarmupDb()) is False
    result = await pool.reconnect_account(1, manual=False)

    assert result["deferred"] is True
    assert result["error_category"] == "configuration_error"
    assert primary.init_calls == [1]


@pytest.mark.anyio
async def test_async_shutdown_cancels_incomplete_provider_warmup(monkeypatch):
    release = asyncio.Event()
    primary = WarmupManager(1, release=release)
    pool = FubonRealtimeSubscriptionPool(primary)
    WarmupRepo.accounts = [{"id": 1, "is_active": True, "is_enabled": True}]
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", WarmupRepo)

    task = pool.start_background_warmup(WarmupDb())
    await asyncio.sleep(0)
    await pool.shutdown_async()

    assert task.done() is True
    assert pool.get_warmup_status()["state"] == "stopped"


@pytest.mark.anyio
async def test_realtime_pool_distributes_watchlist_tickers_across_connected_accounts():
    primary = FakeManager(1)
    secondary = FakeManager(2)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary, 2: secondary}

    await pool.set_source_tickers("watchlist", ["2330.TW", "2317.TW"])

    runtime = pool.get_account_runtime_statuses()
    assert runtime[1]["realtime_assigned_count"] == 1
    assert runtime[2]["realtime_assigned_count"] == 1


@pytest.mark.anyio
async def test_realtime_pool_prefers_speed_for_watchlist_only_ticker():
    normal = FakeManager(1, ws_mode="Normal")
    speed = FakeManager(2, ws_mode="Speed")
    pool = FubonRealtimeSubscriptionPool(normal)
    pool._managers = {1: normal, 2: speed}

    await pool.set_source_tickers("watchlist", ["2330.TW"])

    runtime = pool.get_account_runtime_statuses()
    assert runtime[1]["realtime_assigned_count"] == 0
    assert runtime[2]["realtime_assigned_tickers"] == ["2330.TW"]


@pytest.mark.anyio
async def test_realtime_pool_promotes_ws_ticker_to_normal_mode_when_available():
    normal = FakeManager(1, ws_mode="Normal")
    speed = FakeManager(2, ws_mode="Speed")
    pool = FubonRealtimeSubscriptionPool(normal)
    pool._managers = {1: normal, 2: speed}

    await pool.set_source_tickers("watchlist", ["2330.TW"])
    assert pool.get_account_runtime_statuses()[2]["realtime_assigned_tickers"] == ["2330.TW"]

    await pool.set_source_tickers("ws", ["2330.TW"])

    runtime = pool.get_account_runtime_statuses()
    assert runtime[1]["realtime_assigned_tickers"] == ["2330.TW"]
    assert runtime[2]["realtime_assigned_count"] == 0
    assert ("stock", "2330", "trades") in [item[:3] for item in speed.unsubscribed]


@pytest.mark.anyio
async def test_realtime_pool_prefers_normal_for_paper_bot_source():
    normal = FakeManager(1, ws_mode="Normal")
    speed = FakeManager(2, ws_mode="Speed")

    async def resolve_contract(_ticker):
        return {"resolved_symbol": "TMFE6"}

    pool = FubonRealtimeSubscriptionPool(normal, resolve_futopt_contract=resolve_contract)
    pool._managers = {1: normal, 2: speed}

    await pool.set_source_tickers("paper_bot_1", ["TMF"])

    runtime = pool.get_account_runtime_statuses()
    assert runtime[1]["realtime_assigned_tickers"] == ["TMF"]
    assert runtime[2]["realtime_assigned_count"] == 0
    assert ("futopt", "TMFE6", "candles") in [item[:3] for item in normal.subscribed]


@pytest.mark.anyio
async def test_realtime_pool_demotes_ws_ticker_back_to_speed_when_focus_is_removed():
    normal = FakeManager(1, ws_mode="Normal")
    speed = FakeManager(2, ws_mode="Speed")
    pool = FubonRealtimeSubscriptionPool(normal)
    pool._managers = {1: normal, 2: speed}

    await pool.set_source_tickers("watchlist", ["2330.TW"])
    await pool.set_source_tickers("ws", ["2330.TW"])
    assert pool.get_account_runtime_statuses()[1]["realtime_assigned_tickers"] == ["2330.TW"]

    await pool.set_source_tickers("ws", [])

    runtime = pool.get_account_runtime_statuses()
    assert runtime[1]["realtime_assigned_count"] == 0
    assert runtime[2]["realtime_assigned_tickers"] == ["2330.TW"]


@pytest.mark.anyio
async def test_realtime_pool_maps_alias_ticker_to_resolved_contract():
    primary = FakeManager(1)

    async def resolve_contract(_ticker):
        return {"resolved_symbol": "TXFE6"}

    pool = FubonRealtimeSubscriptionPool(primary, resolve_futopt_contract=resolve_contract)
    pool._managers = {1: primary}

    await pool.set_source_tickers("watchlist", ["TXF"])

    assert pool.resolve_broadcast_tickers("TXFE6") == ("TXF", "TXFE6")


@pytest.mark.anyio
async def test_realtime_pool_deduplicates_aliases_resolving_to_same_contract():
    primary = FakeManager(1)
    secondary = FakeManager(2)

    async def resolve_contract(_ticker):
        return {"resolved_symbol": "TXFE6"}

    pool = FubonRealtimeSubscriptionPool(primary, resolve_futopt_contract=resolve_contract)
    pool._managers = {1: primary, 2: secondary}

    await pool.set_source_tickers("ws", ["TXF", "*TXFF"])

    assert len(primary.subscribed) == 3
    assert secondary.subscribed == []
    assert pool.resolve_broadcast_tickers("TXFE6") == ("*TXFF", "TXF", "TXFE6")
    assert pool.get_account_runtime_statuses()[1]["realtime_physical_subscription_count"] == 1

    await pool.set_source_tickers("ws", ["*TXFF"])
    assert primary.unsubscribed == []

    await pool.set_source_tickers("ws", [])
    assert len(primary.unsubscribed) == 3


def test_realtime_pool_records_ws_message_diagnostics():
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)

    pool.record_ws_message(
        "TMFE6",
        "books",
        market_type="futopt",
        account_id=1,
        target_tickers=("TMF",),
    )
    pool.record_ws_message("TMFE6", "books", market_type="futopt", account_id=1)

    diagnostics = pool.get_ws_diagnostics()
    assert diagnostics["TMFE6"]["last_channel"] == "books"
    assert diagnostics["TMFE6"]["channels"]["books"]["count"] == 2
    assert diagnostics["TMFE6"]["channels"]["books"]["market_type"] == "futopt"
    assert diagnostics["TMFE6"]["channels"]["books"]["account_id"] == 1
    assert diagnostics["TMF"]["channels"]["books"]["count"] == 1


@pytest.mark.anyio
async def test_channel_freshness_checks_original_time_and_reports_queue_delay():
    now = datetime(2026, 12, 22, 5, 28, 51, tzinfo=timezone.utc)
    manager = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(manager, full_quote_stale_seconds=20, utcnow=lambda: now)
    pool._managers = {1: manager}
    await pool.set_source_tickers("futopt_recorder", ["TMFA7"])

    def record(channel, seconds):
        pool.record_ws_message("TMFA7", channel, market_type="futopt", account_id=1,
                               source_at=(now-timedelta(seconds=seconds)).isoformat(),
                               dispatch_lag_seconds=0.5)

    record("quote", 133)
    record("books", 165)
    record("candles", 111)
    state = pool.get_source_assignment_status("futopt_recorder")
    assert state["received_tickers"] == ["TMFA7"]
    assert state["fresh_tickers"] == state["fresh_candle_tickers"] == []
    assert not pool.supports_full_ws_quotes_for_ticker("TMFA7")
    diagnostic = pool.get_ws_diagnostics()["TMFA7"]
    assert diagnostic["is_fresh"] is False
    assert diagnostic["channels"]["books"]["source_to_receipt_seconds"] == 164.5
    record("books", 0.8)
    assert not pool.get_source_assignment_status("futopt_recorder")["fresh_candle_tickers"]
    record("candles", 51)
    assert pool.get_source_assignment_status("futopt_recorder")["fresh_candle_tickers"] == ["TMFA7"]
    record("quote", -10)
    assert not pool.supports_full_ws_quotes_for_ticker("TMFA7")
    pool.record_ws_message("TMFA7", "quote", account_id=1, dispatch_lag_seconds=0)
    assert not pool.supports_full_ws_quotes_for_ticker("TMFA7")


@pytest.mark.anyio
async def test_full_ws_quote_support_requires_recent_quote_message():
    now = datetime(2026, 7, 22, 1, 0, tzinfo=timezone.utc)
    clock = {"now": now}
    primary = FakeManager(1, ws_mode="Normal")
    pool = FubonRealtimeSubscriptionPool(
        primary,
        full_quote_stale_seconds=20,
        utcnow=lambda: clock["now"],
    )
    pool._managers = {1: primary}
    await pool.set_source_tickers("ws", ["2330.TW"])

    assert pool.supports_full_ws_quotes_for_ticker("2330.TW") is False

    pool.record_ws_message(
        "2330.TW",
        "quote",
        market_type="stock",
        account_id=1,
        target_tickers=("2330.TW",),
    )
    assert pool.supports_full_ws_quotes_for_ticker("2330.TW") is True

    clock["now"] = now + timedelta(seconds=21)
    assert pool.supports_full_ws_quotes_for_ticker("2330.TW") is False
    diagnostics = pool.get_ws_diagnostics()
    assert diagnostics["2330.TW"]["channels"]["quote"]["age_seconds"] == 21
    assert diagnostics["2330.TW"]["channels"]["quote"]["is_fresh"] is False


@pytest.mark.anyio
async def test_session_refresh_recovers_each_disconnected_account_without_full_reload():
    primary = FakeManager(1)
    secondary = FakeManager(2)
    secondary.connected = False
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary, 2: secondary}
    pool.reconnect_account = AsyncMock(return_value={"success": True})

    await pool.refresh_session_assignments()

    pool.reconnect_account.assert_awaited_once_with(2, manual=False)


@pytest.mark.anyio
async def test_account_recovery_waits_for_configuration_reload(monkeypatch):
    manager = RebuildManager(1)
    pool = FubonRealtimeSubscriptionPool(manager)
    pool._db = object()
    pool._managers = {1: manager}
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", ReconnectRepo)

    await pool._reload_lock.acquire()
    try:
        task = asyncio.create_task(pool.reconnect_account(1, manual=False))
        await asyncio.sleep(0)
        assert task.done() is False
        assert manager.init_calls == []
    finally:
        pool._reload_lock.release()

    result = await task
    assert result["success"] is True
    assert manager.init_calls == [1]


@pytest.mark.anyio
async def test_channel_watchdog_ignores_disconnected_channel_without_desired_subscriptions():
    manager = WatchdogManager(1, stock_state="disconnected", stock_desired=0)
    pool = FubonRealtimeSubscriptionPool(manager)
    pool._managers = {1: manager}
    pool.reconnect_account = AsyncMock(return_value={"success": True})

    assert pool.get_unhealthy_subscription_channels() == []
    assert await pool.recover_stalled_ws_channels() == []
    pool.reconnect_account.assert_not_awaited()


@pytest.mark.anyio
async def test_channel_watchdog_does_not_duplicate_pending_reconnect():
    manager = WatchdogManager(
        1,
        futopt_state="backoff",
        futopt_pending=True,
        futopt_desired=3,
    )
    pool = FubonRealtimeSubscriptionPool(manager)
    pool._managers = {1: manager}
    pool.reconnect_account = AsyncMock(return_value={"success": True})

    unhealthy = pool.get_unhealthy_subscription_channels()
    assert unhealthy[0]["market_type"] == "futopt"
    assert unhealthy[0]["pending"] is True

    assert await pool.recover_stalled_ws_channels() == []
    pool.reconnect_account.assert_not_awaited()


@pytest.mark.anyio
async def test_channel_watchdog_recovers_only_stalled_subscribed_market():
    manager = WatchdogManager(
        1,
        stock_state="disconnected",
        stock_desired=18,
        futopt_state="connected",
        futopt_desired=3,
    )
    pool = FubonRealtimeSubscriptionPool(manager)
    pool._managers = {1: manager}
    pool.reconnect_account = AsyncMock(
        return_value={"success": True, "account_id": 1, "market_type": "stock"}
    )

    results = await pool.recover_stalled_ws_channels()

    assert results[0]["success"] is True
    pool.reconnect_account.assert_awaited_once_with(
        1,
        market_type="stock",
        manual=False,
    )


@pytest.mark.anyio
async def test_account_reconnect_is_single_flight_across_markets_for_one_account():
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)
    release = asyncio.Event()
    calls = 0

    async def reconnect_once(account_id, market_type):
        nonlocal calls
        calls += 1
        await release.wait()
        return {"success": True, "account_id": account_id, "market_type": market_type or "all"}

    pool._reconnect_account_once = reconnect_once
    first = asyncio.create_task(pool.reconnect_account(1, market_type="futopt"))
    await asyncio.sleep(0)
    second = asyncio.create_task(pool.reconnect_account(1, market_type="stock"))
    await asyncio.sleep(0)

    assert calls == 1
    release.set()
    first_result, second_result = await asyncio.gather(first, second)
    assert first_result["success"] is True
    assert second_result == first_result


@pytest.mark.anyio
async def test_sdk_thread_notification_is_scheduled_on_owner_loop():
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._event_loop = asyncio.get_running_loop()
    pool._managers = {1: primary}
    pool._attach_bridge_handler(1, primary)
    pool.reconnect_account = AsyncMock(
        return_value={"success": True, "account_id": 1, "market_type": "all"}
    )

    assert primary.recovery_handler("stock") is True
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    pool.reconnect_account.assert_awaited_once_with(
        1,
        market_type="stock",
        manual=False,
    )
    assert primary.completed_recoveries == [("stock", {})]


@pytest.mark.anyio
async def test_channel_failure_rebuilds_complete_sdk_session_without_force_reconnect(monkeypatch):
    primary = RebuildManager(1)
    database = WarmupDb()
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._db = database
    pool._event_loop = asyncio.get_running_loop()
    pool._managers = {1: primary}
    pool._attach_bridge_handler(1, primary)
    pool._source_tickers["ws"] = {"2330.TW"}
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", ReconnectRepo)

    result = await pool.reconnect_account(1, market_type="stock", manual=False)

    assert result["success"] is True
    assert result["market_type"] == "all"
    assert result["requested_market_type"] == "stock"
    assert primary.shutdown_calls == 1
    assert primary.init_calls == [1]
    assert primary.force_reconnect_calls == []
    assert primary.stock_started == 1
    assert ("stock", "2330", "books", 2.5) in primary.subscribed


@pytest.mark.anyio
async def test_reconnect_leaves_other_accounts_subscribed(monkeypatch):
    primary, secondary = RebuildManager(1), FakeManager(2)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._db = WarmupDb()
    pool._managers = {1: primary, 2: secondary}
    monkeypatch.setattr(fubon_accounts_repository, "FubonAccountRepository", ReconnectRepo)
    await pool.set_source_tickers("ws", ["2330.TW", "2317.TW"], wait_for_assignments=True)
    rebuilt_ticker = next(ticker for ticker, assignment in pool._assignments.items() if assignment.account_id == 1)
    healthy_ticker = next(ticker for ticker, assignment in pool._assignments.items() if assignment.account_id == 2)
    healthy_assignment = pool._assignments[healthy_ticker]
    healthy_channels = list(secondary.subscribed)

    result = await pool.reconnect_account(1, market_type="stock", manual=False)

    assert result["success"] is True
    assert pool._assignments[rebuilt_ticker].account_id == 1
    assert pool._assignments[healthy_ticker] is healthy_assignment
    assert secondary.subscribed == healthy_channels
    assert secondary.unsubscribed == []
    assert primary.unsubscribed == []
    assert primary.shutdown_calls == 1


def test_recovery_failure_threshold_opens_bounded_cooldown(monkeypatch):
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(
        primary,
        recovery_failure_threshold=2,
        recovery_cooldown_seconds=300,
    )
    monkeypatch.setattr(realtime_pool_module.random, "uniform", lambda _start, _end: 0.0)

    first = dict(pool._record_recovery_failure(1, "transient", "connection reset"))
    second = dict(pool._record_recovery_failure(1, "transient", "connection reset"))

    assert first["state"] == "backoff"
    assert first["circuit_state"] == "closed"
    assert second["state"] == "cooldown"
    assert second["circuit_state"] == "open"
    assert second["cooldown_until"] == second["next_retry_at"]
    assert second["consecutive_failures"] == 2


@pytest.mark.anyio
async def test_configuration_error_stops_automatic_account_reconnect():
    primary = FakeManager(1)
    primary.connected = False
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._account_recovery[1] = {
        "state": "configuration_error",
        "error_category": "configuration_error",
        "attempt": 1,
    }
    pool._reconnect_account_once = AsyncMock()

    result = await pool.reconnect_account(1, manual=False)

    assert result["deferred"] is True
    assert result["error_category"] == "configuration_error"
    pool._reconnect_account_once.assert_not_awaited()


@pytest.mark.anyio
async def test_transient_account_reconnect_uses_negative_backoff(monkeypatch):
    primary = FakeManager(1)
    primary.connected = False
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._reconnect_account_once = AsyncMock(
        return_value={
            "success": False,
            "account_id": 1,
            "error_category": "transient",
            "message": "connection reset",
        }
    )
    monkeypatch.setattr(realtime_pool_module.random, "uniform", lambda _start, _end: 0.0)

    first = await pool.reconnect_account(1, manual=False)
    second = await pool.reconnect_account(1, manual=False)

    assert first["success"] is False
    assert first["next_retry_at"] is not None
    assert second["deferred"] is True
    assert pool._reconnect_account_once.await_count == 1


@pytest.mark.anyio
async def test_futures_recorder_can_promote_speed_without_losing_books_if_ack_fails():
    speed = FakeManager(1, ws_mode="Speed")
    normal = WatchdogManager(2, futopt_state="degraded")
    pool = FubonRealtimeSubscriptionPool(speed)
    pool._managers = {1: speed, 2: normal}
    await pool.set_source_tickers("futopt_recorder", ["TXFA7"])
    assert pool._assignments["TXFA7"].account_id == 1
    assert not pool.get_source_assignment_status("futopt_recorder")["candle_channel_tickers"]

    await pool._ensure_assignment("TXFA7")
    assert not speed.unsubscribed and not normal.subscribed
    normal.reconnect_status["futopt"]["state"] = "disconnected"
    subscribe = normal.subscribe_futopt_async
    normal.subscribe_futopt_async = AsyncMock(side_effect=TimeoutError())
    await pool._ensure_assignment("TXFA7")
    assert normal.subscribe_futopt_async.await_count == 1
    assert pool._assignments["TXFA7"].account_id == 1
    assert not speed.unsubscribed

    await pool._ensure_assignment("TXFA7")
    assert normal.subscribe_futopt_async.await_count == 1
    normal.subscribe_futopt_async = subscribe
    _expire_ack_backoff(pool)
    await pool._ensure_assignment("TXFA7")
    normal.reconnect_status["futopt"]["state"] = "connected"
    assert pool._assignments["TXFA7"].account_id == 2
    assert len(speed.unsubscribed) == 2
    assert len(pool._physical_subscriptions) == 1
    pool.record_ws_message("TXFA7", "books", account_id=2)
    status = pool.get_source_assignment_status("futopt_recorder")
    assert status["candle_channel_tickers"] == ["TXFA7"]
    assert not status["fresh_candle_tickers"]
    pool.record_ws_message("TXFA7", "candles", account_id=2)
    assert pool.get_source_assignment_status("futopt_recorder")["fresh_candle_tickers"] == ["TXFA7"]


@pytest.mark.anyio
@pytest.mark.parametrize("mode, channels", [("Normal", 3), ("Speed", 2)])
async def test_concurrent_futures_aliases_share_one_pending_subscription(mode, channels):
    first, second = FakeManager(1, mode), FakeManager(2, mode)
    pool = FubonRealtimeSubscriptionPool(
        first, resolve_futopt_contract=AsyncMock(return_value={"resolved_symbol": "TMFA7"})
    )
    pool._managers = {1: first, 2: second}
    gate, entered = asyncio.Event(), asyncio.Event()
    subscribe = first.subscribe_futopt_async

    async def slow(*args, **kwargs):
        entered.set()
        await gate.wait()
        return await subscribe(*args, **kwargs)

    first.subscribe_futopt_async = slow
    recorder = asyncio.create_task(pool.set_source_tickers("futopt_recorder", ["TMF"]))
    await asyncio.wait_for(entered.wait(), 1)
    aliases = asyncio.create_task(pool.set_source_tickers("paper_bot_1", ["*TMFF", "TMFA7"]))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.wait_for(asyncio.gather(recorder, aliases), 2)
    assert len(first.subscribed) == channels
    assert not second.subscribed
    assert list(pool._physical_subscriptions.values()) == [3]
    await pool.set_source_tickers("futopt_recorder", [])
    assert not first.unsubscribed
    await pool.set_source_tickers("paper_bot_1", [])
    assert len(first.unsubscribed) == channels


@pytest.mark.anyio
async def test_recorder_promotes_all_speed_aliases_only_after_complete_ack(monkeypatch):
    monkeypatch.setattr(realtime_pool_module, "is_futopt_after_hours", lambda: False)
    now = datetime(2026, 12, 22, 3, tzinfo=timezone.utc)
    speed = FakeManager(1, "Speed")
    normal = FakeManager(2, "Normal")
    pool = FubonRealtimeSubscriptionPool(
        speed, resolve_futopt_contract=AsyncMock(return_value={"resolved_symbol": "TMFA7"}),
        utcnow=lambda: now,
    )
    pool._managers = {1: speed}
    await pool.set_source_tickers("watchlist", ["*TMFF"])
    await pool.set_source_tickers("paper_bot_1", ["TMFA7"])
    pool._managers[2] = normal
    for aid, manager in pool._managers.items():
        pool._attach_bridge_handler(aid, manager)
    received = []
    pool.register_message_handler(received.append)

    def emit(manager, channel):
        manager.handlers[0]({"market_type": "futopt", "event": "data", "channel": channel,
                             "data": {"symbol": "TMFA7"}})

    subscribe = normal.subscribe_futopt_async
    normal.subscribe_futopt_async = AsyncMock(side_effect=["aggregates", "books", TimeoutError()])
    await pool.set_source_tickers("futopt_recorder", ["TMF"])
    assert not speed.unsubscribed
    assert len(normal.unsubscribed) == 2
    assert list(pool._physical_subscriptions.values()) == [3]
    emit(normal, "candles")
    emit(speed, "trades")
    assert [m["channel"] for m in received] == ["trades"]
    pool.record_ws_message("TMFA7", "candles", account_id=2, target_tickers=("TMF",))
    assert not pool.get_source_assignment_status("futopt_recorder")["candle_channel_tickers"]

    now += timedelta(seconds=1)
    normal.subscribe_futopt_async = subscribe
    _expire_ack_backoff(pool)
    await pool._ensure_assignment("TMF")
    assert len(speed.unsubscribed) == 2
    assert list(pool._physical_subscriptions.values()) == [3]
    assert all(a.account_id == 2 for a in pool._assignments.values())
    assert pool.get_source_assignment_status("futopt_recorder")["candle_channel_tickers"] == ["TMF"]
    assert not pool.get_source_assignment_status("futopt_recorder")["fresh_candle_tickers"]
    emit(speed, "trades")
    emit(speed, "books")
    emit(normal, "candles")
    emit(normal, "books")
    assert [m["channel"] for m in received] == ["trades", "candles", "books"]
    pool.record_ws_message("TMFA7", "candles", account_id=2, target_tickers=("TMF",))
    assert pool.get_source_assignment_status("futopt_recorder")["fresh_candle_tickers"] == ["TMF"]
    await pool.refresh_session_assignments()
    assert len(normal.subscribed) == 3
    assert len(speed.subscribed) == 2
    monkeypatch.setattr(realtime_pool_module, "is_futopt_after_hours", lambda: True)
    await pool.refresh_session_assignments()
    assert all(a.after_hours for a in pool._assignments.values())
    assert len(normal.subscribed) == 6
    assert len(normal.unsubscribed) == 5
    assert len(speed.subscribed) == 2
    assert list(pool._physical_subscriptions.values()) == [3]


@pytest.mark.anyio
async def test_recorder_waits_for_busy_normal_instead_of_taking_idle_speed():
    speed, normal = FakeManager(1, "Speed"), FakeManager(2, "Normal")
    pool = FubonRealtimeSubscriptionPool(speed)
    pool._managers = {1: speed, 2: normal}
    lock = pool._account_assignment_locks[2] = asyncio.Lock()
    async with lock:
        subscribe = asyncio.create_task(pool.set_source_tickers("futopt_recorder", ["TMFA7"]))
        await asyncio.sleep(0)
    await asyncio.wait_for(subscribe, 1)
    assert not speed.subscribed
    assert len(normal.subscribed) == 3


@pytest.mark.anyio
async def test_new_futures_assignment_prefers_idle_normal_to_connected_speed():
    speed = FakeManager(1, ws_mode="Speed")
    normal = WatchdogManager(2, futopt_state="disconnected")
    pool = FubonRealtimeSubscriptionPool(speed)
    pool._managers = {1: speed, 2: normal}
    await pool.set_source_tickers("futopt_recorder", ["TXFA7"])
    assert pool._assignments["TXFA7"].account_id == 2
    assert any(call[2] == "candles" for call in normal.subscribed)


@pytest.mark.anyio
async def test_realtime_pool_subscribes_futopt_afterhours_when_night_session(monkeypatch):
    monkeypatch.setattr(realtime_pool_module, "is_futopt_after_hours", lambda: True)
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary}

    await pool.set_source_tickers("ws", ["TXFE6"])

    assert ("futopt", "TXFE6", "books", True, 2.5) in primary.subscribed
    assert ("futopt", "TXFE6", "candles", True, 2.5) in primary.subscribed
    assert pool.get_account_runtime_statuses()[1]["realtime_afterhours_tickers"] == ["TXFE6"]


@pytest.mark.anyio
async def test_futopt_marketdata_does_not_require_futures_trading_account_capability():
    primary = FakeManager(1)
    primary.supports_account_capability = lambda _capability: False
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary}

    await pool.set_source_tickers("ws", ["TXFE6"])

    assert any(
        item[:3] == ("futopt", "TXFE6", "candles")
        for item in primary.subscribed
    )


@pytest.mark.anyio
async def test_realtime_pool_refreshes_futopt_subscription_on_session_change(monkeypatch):
    state = {"after_hours": False}
    monkeypatch.setattr(realtime_pool_module, "is_futopt_after_hours", lambda: state["after_hours"])
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary}

    await pool.set_source_tickers("ws", ["TXFE6"])
    state["after_hours"] = True
    await pool.refresh_session_assignments()

    assert ("futopt", "TXFE6", "books", False) in primary.unsubscribed
    assert ("futopt", "TXFE6", "books", True, 2.5) in primary.subscribed


@pytest.mark.anyio
async def test_realtime_pool_refreshes_dynamic_alias_on_contract_rollover(monkeypatch):
    state = {"resolved_symbol": "TMFH6"}
    monkeypatch.setattr(realtime_pool_module, "is_futopt_after_hours", lambda: True)
    resolver = AsyncMock(side_effect=lambda _ticker: dict(state))
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary, resolve_futopt_contract=resolver)
    pool._managers = {1: primary}

    await pool.set_source_tickers("ws", ["*TMFF"])
    state["resolved_symbol"] = "TMFI6"
    await pool.refresh_session_assignments()

    assert ("futopt", "TMFH6", "books", True) in primary.unsubscribed
    assert ("futopt", "TMFI6", "books", True, 2.5) in primary.subscribed
    assert pool._assignments["*TMFF"].resolved_ticker == "TMFI6"


@pytest.mark.anyio
async def test_ensure_source_tickers_retries_previously_registered_missing_assignment():
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._managers = {1: primary}
    pool._source_tickers["ws"] = {"2330.TW"}

    status = await pool.ensure_source_tickers("ws", ["2330.TW"])

    assert status["ready"] is True
    assert status["assigned_tickers"] == ["2330.TW"]
    assert ("stock", "2330", "candles", 2.5) in primary.subscribed


@pytest.mark.anyio
async def test_orphan_watchdog_rebuilds_channel_with_zero_sdk_desired_subscriptions():
    manager = WatchdogManager(
        1,
        futopt_state="degraded",
        futopt_pending=False,
        futopt_desired=0,
    )
    pool = FubonRealtimeSubscriptionPool(
        manager,
        resolve_futopt_contract=AsyncMock(
            return_value={"resolved_symbol": "TMFH6"}
        ),
    )
    pool._managers = {1: manager}
    pool._source_tickers["futopt_recorder"] = {"TMF"}
    pool._ensure_assignment = AsyncMock(return_value=None)

    async def reconnect(account_id, market_type=None, manual=True):
        manager.reconnect_status["futopt"]["state"] = "connected"
        pool._assignments["TMF"] = RealtimeAssignment(
            requested_ticker="TMF",
            resolved_ticker="TMFH6",
            market_type="futopt",
            symbol="TMFH6",
            channels=("aggregates", "books", "candles"),
            account_id=account_id,
            after_hours=True,
        )
        return {
            "success": True,
            "account_id": account_id,
            "market_type": market_type,
        }

    pool.reconnect_account = AsyncMock(side_effect=reconnect)

    results = await pool.recover_stalled_ws_channels()

    assert results[-1]["success"] is True
    assert results[-1]["reason"] == "missing_assignments_recovery"
    assert results[-1]["restored_tickers"] == ["TMF"]
    pool.reconnect_account.assert_awaited_once_with(
        1,
        market_type="futopt",
        manual=False,
    )

    pool._assignments.clear()
    manager.reconnect_status["futopt"]["state"] = "degraded"
    repeated = await pool.recover_stalled_ws_channels()
    assert repeated[-1]["reason"] == "missing_assignments_no_recovery_account"
    assert pool.reconnect_account.await_count == 1


@pytest.mark.anyio
async def test_orphan_watchdog_does_not_rebuild_healthy_channel_for_capacity_shortage():
    manager = WatchdogManager(
        1,
        futopt_state="connected",
        futopt_pending=False,
        futopt_desired=0,
    )
    pool = FubonRealtimeSubscriptionPool(
        manager,
        resolve_futopt_contract=AsyncMock(
            return_value={"resolved_symbol": "TMFH6"}
        ),
    )
    pool._managers = {1: manager}
    pool._source_tickers["futopt_recorder"] = {"TMF"}
    pool._ensure_assignment = AsyncMock(return_value=None)
    pool.reconnect_account = AsyncMock(return_value={"success": True})

    results = await pool.recover_stalled_ws_channels()

    assert results[-1]["success"] is False
    assert results[-1]["reason"] == "missing_assignments_no_recovery_account"
    pool.reconnect_account.assert_not_awaited()


@pytest.mark.anyio
async def test_background_assignment_failure_is_logged(caplog):
    primary = FakeManager(1)
    pool = FubonRealtimeSubscriptionPool(primary)

    async def fail_assignment():
        raise RuntimeError("assignment exploded")

    with caplog.at_level("WARNING"):
        pool._schedule_task("TMF", fail_assignment())
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    assert "background assignment failed for TMF" in caplog.text
    assert "assignment exploded" in caplog.text


@pytest.mark.anyio
async def test_realtime_pool_creates_notification_when_no_connected_account_available():
    primary = FakeManager(1)
    primary.connected = False
    database = FakeDb()
    pool = FubonRealtimeSubscriptionPool(primary)
    pool._db = database
    pool._managers = {1: primary}

    await pool.set_source_tickers("watchlist", ["2330.TW"])

    assert database.notifications
    assert database.notifications[0]["title"] == "即時行情訂閱未完成"

@pytest.mark.anyio
async def test_realtime_pool_primes_stock_quote_after_assignment():
    primary = FakeManager(1, ws_mode="Speed")
    stored_quotes = []

    async def store_quote(payload):
        stored_quotes.append(payload)
        return payload

    pool = FubonRealtimeSubscriptionPool(primary, store_quote=store_quote)
    pool._managers = {1: primary}

    await pool.set_source_tickers("watchlist", ["2330.TW"])

    assert primary.quote_requests == ["2330"]
    assert stored_quotes
    assert stored_quotes[0]["ticker"] == "2330.TW"
    assert stored_quotes[0]["quote_type"] == "realtime"


@pytest.mark.anyio
async def test_flow_normal_cohort_can_open_idle_socket_without_changing_speed_cohort():
    normal=FakeManager(1,ws_mode="Normal");speed=FakeManager(2,ws_mode="Speed")
    normal.get_reconnect_status=lambda:{"stock":{"state":"disconnected"}}
    speed.get_reconnect_status=lambda:{"stock":{"state":"connected"}}
    pool=FubonRealtimeSubscriptionPool(normal);pool._managers={1:normal,2:speed}
    await pool.set_source_tickers("stock-capital-flow-normal",["2330.TW"])
    await pool.set_source_tickers("stock-capital-flow",["2330.TW","1102.TW"])
    assert ("stock","2330","aggregates") in [r[:3] for r in normal.subscribed]
    assert ("stock","1102","trades") in [r[:3] for r in speed.subscribed]
