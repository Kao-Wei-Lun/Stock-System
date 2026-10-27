import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import fubon_history_pool as module
from fubon_history_pool import FubonHistoryPool, StockCandleBudget
from fubon_provider import FubonSDKManager, FubonMarketdataAuthenticationError


@pytest.fixture
def clock(monkeypatch):
    value = [100.0]
    original_sleep = asyncio.sleep
    async def sleep(delay):
        value[0] += delay
        await original_sleep(0)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: value[0]))
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    return value


class Manager:
    def __init__(self, clock, error=None):
        self.connected = True
        self.clock = clock
        self.error = error
        self.starts = []

    async def fetch_stock_historical_candles(self, symbol, **kwargs):
        async def request():
            self.starts.append(self.clock[0])
            if self.error:
                raise self.error
            return {"symbol": symbol, "data": []}
        return await self.stock_candle_budget.run(request)


@pytest.mark.anyio
async def test_concurrent_jobs_distribute_without_multiplying_quota(clock):
    managers = {i: Manager(clock) for i in range(1, 6)}
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    await asyncio.gather(*(pool.fetch_stock_historical_candles(str(i)) for i in range(10)))
    for i, manager in managers.items():
        assert manager.starts == pytest.approx([100 + (i-1)*1.1, 100 + (i+4)*1.1])
    assert [row["successes"] for row in pool.status()["accounts"]] == [2]*5
    assert pool.status()["quota_multiplier"] == 1


@pytest.mark.anyio
@pytest.mark.parametrize("error", [TimeoutError("timeout"), FubonMarketdataAuthenticationError("unauthorized")])
async def test_failover_and_skip_cooling_account(clock, error):
    managers = {1: Manager(clock, error), 2: Manager(clock)}
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    assert (await pool.fetch_stock_historical_candles("2330"))["symbol"] == "2330"
    await pool.fetch_stock_historical_candles("2317")
    assert len(managers[1].starts) == 1
    assert len(managers[2].starts) == 2
    assert pool.status()["accounts"][0]["failures"] == 1


@pytest.mark.anyio
@pytest.mark.parametrize("code", [400, 404])
async def test_request_errors_do_not_try_every_account(clock, code):
    managers = {1: Manager(clock, RuntimeError(f"Status: {code}")), 2: Manager(clock)}
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    with pytest.raises(RuntimeError, match=str(code)):
        await pool.fetch_stock_historical_candles("2330")
    assert not managers[2].starts


@pytest.mark.anyio
async def test_429_waits_global_minute_before_another_key(clock):
    error = RuntimeError("limited")
    error.status_code = 429
    managers = {1: Manager(clock, error), 2: Manager(clock)}
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    with pytest.raises(RuntimeError):
        await pool.fetch_stock_historical_candles("2330")
    assert pool.status()["cooldown_seconds"] == 60
    assert not managers[2].starts
    await pool.fetch_stock_historical_candles("2317")
    assert managers[2].starts == [160]
    assert pool.status()["rate_limit_count"] == 1


@pytest.mark.anyio
async def test_membership_changes_and_disconnected_primary(clock):
    first, second = Manager(clock), Manager(clock)
    managers = {1: first, 2: second, 3: second}  # alias must not double-weight it
    first.connected = False
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    assert pool.connected
    assert pool.status()["connected_account_count"] == 1
    await pool.fetch_stock_historical_candles("2330")
    managers.clear()
    assert not pool.connected
    with pytest.raises(RuntimeError, match="unavailable"):
        await pool.fetch_stock_historical_candles("2330")
    assert not first.starts


@pytest.mark.anyio
async def test_all_accounts_failing_is_not_empty_success(clock):
    managers = {i: Manager(clock, TimeoutError("timeout")) for i in range(3)}
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    with pytest.raises(RuntimeError, match="unavailable"):
        await pool.fetch_stock_historical_candles("2330")
    assert all(len(manager.starts) == 1 for manager in managers.values())


@pytest.mark.anyio
async def test_cancelled_waiter_does_not_dispatch():
    budget = StockCandleBudget()
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def request():
        calls.append(1)
        entered.set()
        await release.wait()
    first = asyncio.create_task(budget.run(request))
    await entered.wait()
    waiter = asyncio.create_task(budget.run(request))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await first
    assert calls == [1]


@pytest.mark.anyio
async def test_auth_retry_and_intraday_share_actual_request_budget(clock, monkeypatch):
    manager = FubonSDKManager()
    starts = []
    def candles(**kwargs):
        starts.append(clock[0])
        if len(starts) == 1:
            raise RuntimeError("unauthorized")
        return {"data": []}
    async def ready(**kwargs): return True
    async def recover(*args, **kwargs): return True
    monkeypatch.setattr(manager, "ensure_marketdata_ready", ready)
    monkeypatch.setattr(manager, "_recover_marketdata_session", recover)
    monkeypatch.setattr(manager, "get_rest_stock", lambda: SimpleNamespace(
        historical=SimpleNamespace(candles=candles), intraday=SimpleNamespace(candles=candles)))
    await manager.fetch_stock_historical_candles("2330")
    await manager.fetch_stock_intraday_candles("2330")
    assert starts == pytest.approx([100, 101.1, 102.2])


@pytest.mark.anyio
async def test_daily_sync_uses_secondary_when_primary_disconnected_and_writes_once(clock, monkeypatch):
    import fubon_data_fetcher
    from fubon_data_fetcher import HybridDataFetcher
    primary, secondary = Manager(clock), Manager(clock)
    primary.connected = False
    row = {"date": "2026-10-20", "open": 100, "high": 105, "low": 99, "close": 102, "volume": 123}
    async def history(symbol, **kwargs):
        return {"symbol": symbol, "data": [row, row]}
    secondary.fetch_stock_historical_candles = history
    pool = FubonHistoryPool(lambda: {1: primary, 2: secondary}, StockCandleBudget())
    yahoo = SimpleNamespace(fetch_and_store=AsyncMock())
    fetcher = HybridDataFetcher(yahoo, primary)
    fetcher.configure_history_provider(pool)
    database = SimpleNamespace(upsert_ohlcv_batch=AsyncMock(return_value=1), log_sync=AsyncMock())
    monkeypatch.setattr(fubon_data_fetcher, "db", database)
    assert await fetcher.fetch_and_store("2330.TW", period="5d", raise_on_error=True) == 1
    database.upsert_ohlcv_batch.assert_awaited_once()
    assert len(database.upsert_ohlcv_batch.call_args.args[1]) == 1
    assert database.upsert_ohlcv_batch.call_args.args[2] == "1d"
    yahoo.fetch_and_store.assert_not_awaited()
    assert not fetcher._should_use_fubon_stock_history("2330.TW", "1m")


@pytest.mark.anyio
async def test_fetcher_retries_429_with_shared_cooldown(clock, monkeypatch):
    import fubon_data_fetcher
    from fubon_data_fetcher import HybridDataFetcher
    error = RuntimeError("throttled")
    error.status_code = 429
    managers = {1: Manager(clock, error), 2: Manager(clock)}
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    fetcher = HybridDataFetcher(None, managers[1])
    fetcher.configure_history_provider(pool)
    monkeypatch.setattr(fubon_data_fetcher, "FUBON_RATE_LIMIT_RETRY_DELAYS_SECONDS", [5])
    result = await fetcher._fetch_fubon_historical_candle_chunk(
        "2330", from_date="2026-10-19", to_date="2026-10-20", timeframe="D", adjusted=True, sort="asc")
    assert result["data"] == []
    assert managers[2].starts == [160]


@pytest.mark.anyio
async def test_missing_payload_fails_over_but_empty_data_is_valid(clock):
    first, second = Manager(clock), Manager(clock)
    first.fetch_stock_historical_candles = AsyncMock(return_value=None)
    pool = FubonHistoryPool(lambda: {1: first, 2: second}, StockCandleBudget())
    assert (await pool.fetch_stock_historical_candles("2330"))["data"] == []
    assert len(second.starts) == 1


def test_disabled_members_are_excluded_before_reload_finishes(clock):
    from fubon_realtime_pool import FubonRealtimeSubscriptionPool
    first, second = Manager(clock), Manager(clock)
    pool = FubonRealtimeSubscriptionPool(first)
    pool._managers = {1: first, 2: second}
    pool._history_enabled_ids = {2}
    assert pool.get_stock_history_managers() == {2: second}


def test_production_wiring_keeps_all_daily_consumers_on_same_pool():
    import providers
    assert providers.fetcher._history_provider is providers.fubon_history_pool
    assert providers.report_data_repair.fetcher is providers.fetcher
    assert providers.fubon_manager.stock_candle_budget is providers.fubon_realtime_pool.stock_candle_budget
    assert providers.fubon_history_pool.budget is providers.fubon_manager.stock_candle_budget


@pytest.mark.anyio
async def test_reference_and_candles_share_dispatch_budget(clock,monkeypatch):
    manager=FubonSDKManager()
    manager.connected=True
    starts=[]
    def capture(**kwargs):
        starts.append(clock[0]);return {'data':[]}
    monkeypatch.setattr(manager,'ensure_marketdata_ready',AsyncMock(return_value=True))
    monkeypatch.setattr(manager,'get_rest_stock',lambda:SimpleNamespace(corporate_actions=SimpleNamespace(dividends=capture),historical=SimpleNamespace(candles=capture)))
    pool=FubonHistoryPool(lambda:{1:manager},StockCandleBudget())
    await pool.fetch_stock_research_reference('dividends',start_date='2026-10-01',end_date='2026-10-27')
    await pool.fetch_stock_historical_candles('2330')
    assert starts==pytest.approx([100,101.1])
    with pytest.raises(ValueError):await pool.fetch_stock_research_reference('place_order')
