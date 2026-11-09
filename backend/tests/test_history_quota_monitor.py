import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

import fubon_history_pool as history
import history_quota_monitor as module
from fubon_history_pool import FubonHistoryPool, StockCandleBudget
from history_quota_monitor import HistoryQuotaMonitor, summarize, validate_probe_payload


@pytest.fixture
def clock(monkeypatch):
    current = [100.0]
    real_sleep = asyncio.sleep
    async def sleep(seconds):
        current[0] += seconds
        await real_sleep(0)
    monkeypatch.setattr(history, "time", SimpleNamespace(monotonic=lambda: current[0]))
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: current[0]))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    import flow_storage
    monkeypatch.setattr(flow_storage, "check_storage", lambda *_, **__: {})
    class FixedDate(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 21, 15, 0, tzinfo=tz)
    monkeypatch.setattr(module, "datetime", FixedDate)
    return current


class Manager:
    def __init__(self, key):
        self.connected = True
        self.history_key_fingerprint = f"hashed-test-key-{key}"
        self.key = key
        self.error = None

    async def fetch_stock_historical_candles(self, symbol, **kwargs):
        async def request():
            if self.error:
                raise self.error
            return {"symbol": symbol, "data": [{"date": kwargs["to_date"], "open": 10,
                    "high": 12, "low": 9, "close": 11, "volume": 5}]}
        return await self.stock_candle_budget.run(request, account_id=self.key,
                                                 operation="stock historical candles")


def setup_monitor(tmp_path, count=5):
    managers = {i: Manager(i) for i in range(1, count+1)}
    pool = FubonHistoryPool(lambda: managers, StockCandleBudget())
    return HistoryQuotaMonitor(pool, tmp_path / "history_quota"), managers


@pytest.mark.anyio
async def test_acceleration_respects_each_key_and_expires(clock):
    budget = StockCandleBudget()
    budget.accelerate([1, 2], seconds=10)
    starts = []
    async def request():
        starts.append(clock[0])
        return {"data": []}
    for key in (1, 2, 1, 1, 2):
        await budget.run(request, account_id=key)
    assert starts == pytest.approx([100, 100.55, 101.1, 102.2, 102.75])
    clock[0] += 10
    assert budget.factor == 1


@pytest.mark.anyio
async def test_first_429_reverts_and_blocks_all_keys(clock):
    budget = StockCandleBudget()
    budget.accelerate([1, 2], seconds=120)
    async def failure(): raise RuntimeError("Status: 429")
    with pytest.raises(RuntimeError):
        await budget.run(failure, account_id=1)
    assert budget.factor == 1 and budget.cooldown_seconds == 60
    starts = []
    async def request(): starts.append(clock[0])
    await budget.run(request, account_id=2)
    assert starts == [160]


@pytest.mark.anyio
async def test_full_trial_records_evidence_without_permanent_promotion(tmp_path, clock):
    monitor, managers = setup_monitor(tmp_path)
    assert monitor.start()["started"]
    with pytest.raises(ValueError, match="already_running"):
        monitor.start()
    await monitor.task
    status = monitor.status()
    assert status["latest"]["status"] == "load_passed"
    assert status["factor"] == 1
    assert status["quota_independence"] == "unconfirmed"
    assert all(v > 60 for v in status["latest"]["accelerated"]["successful_requests_per_60s"])
    assert status["passing_dates"] == ["2026-10-21"]
    with pytest.raises(ValueError, match="three_distinct"):
        monitor.promote()
    with pytest.raises(ValueError, match="one_experiment_per_day"):
        monitor.start()
    reloaded = HistoryQuotaMonitor(monitor.pool, monitor.root)
    assert reloaded.status()["latest"]["status"] == "load_passed"


@pytest.mark.anyio
async def test_trial_aborts_on_first_error_without_trying_next_key(tmp_path, clock):
    monitor, managers = setup_monitor(tmp_path)
    managers[1].error = RuntimeError("Status: 429 api_key=never-write-this")
    monitor.start()
    await monitor.task
    assert monitor.status()["latest"]["status"] == "stopped"
    assert monitor.budget.factor == 1 and monitor.budget.cooldown_seconds == 60
    assert len(monitor.events) == 1
    assert "never-write-this" not in "".join(p.read_text() for p in monitor.root.glob("*"))
    with pytest.raises(ValueError): monitor.start()


def test_low_traffic_and_old_samples_cannot_prove_capacity():
    def event(start):
        return {"phase": "accelerated", "started": start, "outcome": "success", "account_id": 1, "elapsed_seconds": .1}
    low = [event(i*1.1) for i in range(110)]
    old = [event(-i) for i in range(1000)]
    result = summarize(low+old, started=0, elapsed=120, accounts=[1, 2])
    assert not result["load_passed"]
    assert result["requests"] < 112


def test_only_three_distinct_matching_days_can_promote_and_key_change_reverts(tmp_path, clock):
    monitor, managers = setup_monitor(tmp_path)
    signature = monitor._signature()
    def result(day):
        return {"date": day, "completed_at": day+"T15:00:00+08:00", "signature": signature, "status": "load_passed"}
    monitor.results = [result("2026-10-19")]*3
    with pytest.raises(ValueError): monitor.promote()
    monitor.results = [result(day) for day in ("2026-10-19", "2026-10-20", "2026-10-21")]
    assert monitor.promote()["factor"] == 2
    managers[1].history_key_fingerprint = "changed"
    assert monitor.budget.factor == 1  # No status poll is needed for the guard.
    assert not monitor.status()["passing_dates"]


def test_duplicate_key_registrations_are_not_independent(tmp_path, clock):
    monitor, managers = setup_monitor(tmp_path, 2)
    managers[2].history_key_fingerprint = managers[1].history_key_fingerprint
    with pytest.raises(ValueError): monitor.start()


def test_observed_limit_blocks_repeated_pressure_on_same_keys(tmp_path, clock):
    monitor, managers = setup_monitor(tmp_path)
    signature = monitor._signature()
    monitor.results = [{"signature": signature, "status":"stopped", "rate_limit_count":1}]
    assert monitor.status()["quota_independence"] == "not_supported_by_test"
    with pytest.raises(ValueError, match="shared_limit_already_observed"):
        monitor.start()
    with pytest.raises(ValueError): monitor.promote()
    managers[1].history_key_fingerprint = "changed-key"
    assert not monitor.status()["aggregate_limit_observed"]


@pytest.mark.anyio
async def test_shutdown_cancels_trial_and_restores_budget(tmp_path, clock):
    monitor, managers = setup_monitor(tmp_path)
    entered = asyncio.Event()
    async def hang(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()
    managers[1].fetch_stock_historical_candles = hang
    monitor.start()
    await entered.wait()
    await monitor.shutdown()
    assert monitor.task.done() and monitor.budget.factor == 1
    assert monitor.status()["latest"]["status"] == "cancelled"


def test_storage_failure_forces_conservative_rate(tmp_path, clock, monkeypatch):
    monitor, managers = setup_monitor(tmp_path)
    monitor._leased_signature = monitor._signature()
    monitor.budget.accelerate(managers, seconds=120)
    import flow_storage
    def fail(*args, **kwargs): raise OSError("full")
    monkeypatch.setattr(flow_storage, "check_storage", fail)
    monitor.record({"started":100, "phase": None, "outcome":"success", "elapsed_seconds": .1})
    assert monitor.storage_error and monitor.budget.factor == 1


@pytest.mark.parametrize("payload", [None, {"symbol":"2330","data":[]}, {"symbol":"wrong","data":[{}]},
    {"symbol":"2330","data":[{"date":"2026-10-20","open":10,"high":9,"low":11,"close":12,"volume":1}]}])
def test_invalid_or_missing_history_is_not_a_successful_probe(payload):
    with pytest.raises(ValueError): validate_probe_payload(payload, "2330", "2026-10-10", "2026-10-20")


def test_api_rejects_probe_when_not_ready_and_has_stop(client, monkeypatch):
    import providers
    monitor = SimpleNamespace(status=lambda: {"factor":1,"quota_independence":"unconfirmed"})
    def reject(): raise ValueError("accounts_cooldown_or_telemetry_not_ready")
    monitor.start = reject
    monkeypatch.setattr(providers, "history_quota_monitor", monitor)
    assert client.get("/api/settings/history-quota").status_code == 200
    assert client.post("/api/settings/history-quota/experiment").status_code == 409


@pytest.mark.anyio
async def test_recovery_keeps_secondary_identity_and_does_not_fallback_to_primary():
    from unittest.mock import AsyncMock
    from fubon_provider import FubonSDKManager
    manager = FubonSDKManager()
    manager._active_account_id = 2
    repo = SimpleNamespace(get_active_account=AsyncMock(return_value={"id":1}),
                           get_account_with_secrets=AsyncMock(return_value={"id":2,"is_enabled":True}))
    assert (await manager._get_bound_marketdata_account(repo))["id"] == 2
    repo.get_account_with_secrets.assert_awaited_once_with(2)
    repo.get_active_account.assert_not_awaited()
    repo.get_account_with_secrets.return_value = {"id":2,"is_enabled":False}
    assert await manager._get_bound_marketdata_account(repo) is None


@pytest.mark.anyio
async def test_probe_auth_error_does_not_attempt_a_new_login(clock, monkeypatch):
    from unittest.mock import AsyncMock
    from fubon_provider import FubonSDKManager
    manager = FubonSDKManager()
    manager._active_account_id = 1
    manager.connected = True
    def request(**kwargs): raise RuntimeError("unauthorized")
    monkeypatch.setattr(manager, "ensure_marketdata_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(manager, "get_rest_stock", lambda: SimpleNamespace(historical=SimpleNamespace(candles=request)))
    recovery = AsyncMock(return_value=True)
    monkeypatch.setattr(manager, "_recover_marketdata_session", recovery)
    token = history.HISTORY_PROBE_PHASE.set("baseline")
    try:
        with pytest.raises(RuntimeError, match="unauthorized"):
            await manager.fetch_stock_historical_candles("2330")
    finally:
        history.HISTORY_PROBE_PHASE.reset(token)
    recovery.assert_not_awaited()
