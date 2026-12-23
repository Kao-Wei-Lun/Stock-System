"""Reproduce the pre-open roster outage with no live SDK, market, or accounts."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from paper_trading import checkpoint, day_trend, gap_recovery, roster_recovery
from paper_trading.strategy_engine import DAY_FORWARD_TYPES
from routers import paper_trading as api
from test_paper_roster_resolution import NOW, contract
from test_paper_trading_realtime_contracts import FakeRealtimePool


class MemoryDB:
    def __init__(self):
        self.rows = {}
        self.add(4)
        self.get_paper_opening_rows = AsyncMock(return_value=[])
        self.persist_paper_bot_batch = AsyncMock()

    def add(self, n, **other):
        row = dict(id=n, owner_id=1, account_id=n, mode="realtime", product_symbol="TMF",
                   direction_symbol="TXF", status="running", strategy_config={"strategy_type": "v1"})
        self.rows[n] = {**row, **other}

    async def list_paper_trading_bots(self, **kwargs):
        return [dict(r) for r in self.rows.values()]

    async def get_paper_trading_bot(self, n, **kwargs):
        return dict(self.rows[n]) if n in self.rows else None

    async def update_paper_trading_bot(self, n, data, **kwargs):
        self.rows[n].update(data)
        return dict(self.rows[n])

    async def get_paper_trading_account(self, n, **kwargs):
        return dict(id=n, starting_equity=250000, risk_config={"no_open_days_before_expiry": 1})


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    db = MemoryDB()
    env = SimpleNamespace(db=db, pool=FakeRealtimePool(), clock=NOW,
                          resolve=AsyncMock(return_value=None))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return env.clock
    monkeypatch.setattr(api, "datetime", Clock)
    monkeypatch.setattr(roster_recovery, "taipei_now", lambda: env.clock)
    monkeypatch.setattr(api, "db", db)
    monkeypatch.setattr(api, "fubon_futopt_provider", SimpleNamespace(resolve_contract=env.resolve))
    monkeypatch.setattr(api, "ensure_account_margin_current", AsyncMock(side_effect=lambda d, p, a, **kw: a))
    monkeypatch.setattr(api, "_load_realtime_warmup_bars", AsyncMock(return_value=[]))
    monkeypatch.setattr(api, "_active_bots", {})
    monkeypatch.setattr(api, "_pending_rollovers", {})
    monkeypatch.setattr(api, "_pending_rosters", {})
    monkeypatch.setattr(api, "_bot_autostart_task", None)
    monkeypatch.setattr(api, "_bot_autostart_state", {"state": "disabled", "enabled": False})
    monkeypatch.setattr(day_trend, "SIGNAL_ROOT", tmp_path / "signals")
    monkeypatch.setattr("main.fubon_realtime_pool", env.pool)
    return env


def available(symbol, *, session, strict):
    assert session == "AUTO" and strict
    return contract(symbol)


async def boot(env):
    task = api.schedule_paper_trading_bot_autostart(env.pool, retry_delay_seconds=0)
    return await task


@pytest.mark.anyio
async def test_restart_18_bots_wait_share_roster_and_restore_original_state(runtime):
    env = runtime
    for n in range(5, 16):
        env.db.add(n)
    for n, name in enumerate(DAY_FORWARD_TYPES, 16):
        env.db.add(n, strategy_config={"strategy_type": name})
    env.resolve.side_effect = available
    assert (await boot(env))["started_count"] == 18
    assert env.resolve.await_count == 2
    for n, bot in api._active_bots.items():
        bot.account.cash = 243000 + n
        bot._bar_count = 1000 + n
    await api.shutdown_paper_trading_runtime(env.pool)
    assert not env.pool.handlers
    original = {p: p.read_bytes() for p in checkpoint.DEFAULT_DIR.glob("*.json")}
    assert len(original) == 18
    env.resolve.reset_mock(side_effect=True)
    env.resolve.return_value = None
    result = await boot(env)
    assert result["waiting_count"] == 18 and result["failed_count"] == 0
    assert result["status"] == "waiting" and env.resolve.await_count == 1
    assert (await api.start_paper_trading_bot(4))["status"] == "waiting"
    assert (await api._start_all_paper_trading_bots())["waiting_count"] == 18
    assert env.resolve.await_count == 1
    health = await api.get_paper_trading_autostart_status()
    assert health["current_counts"] == dict(running=0, waiting=18, error=0, inactive=0)
    assert health["state"] == "waiting_for_roster"
    assert health["roster_recovery"]["waiting_count"] == 18
    for minutes, calls in [(0, 1), (1, 2), (2, 2), (3, 3), (7, 4), (10, 4)]:
        env.clock = NOW + timedelta(minutes=minutes)
        assert (await api.maintain_paper_bots(env.clock))["waiting"] == 18
        assert env.resolve.await_count == calls
    assert not env.pool.handlers and not api._active_bots
    assert all(p.read_bytes() == raw for p, raw in original.items())
    env.resolve.side_effect = available
    env.clock = NOW + timedelta(minutes=12)
    result = await api.maintain_paper_bots(env.clock)
    assert result["recovered"] == 18 and result["waiting"] == result["blocked"] == 0
    assert result["status"] == "ready" and env.resolve.await_count == 6
    assert len(env.pool.handlers) == 12  # Six strategies read verified local minutes.
    for n, bot in api._active_bots.items():
        assert bot._checkpoint_restored and bot.account.cash == 243000 + n
        assert bot._bar_count == 1000 + n and bot.risk.config.no_open_days_before_expiry == 1
        assert env.db.rows[n]["error_message"] is None
    health = await api.get_paper_trading_autostart_status()
    assert health["state"] == "completed" and health["current_counts"]["running"] == 18
    assert health["roster_recovery"]["waiting_count"] == 0
    assert (await api.recover_roster_bots(env.clock))["attempted"] == 0
    assert env.resolve.await_count == 6


@pytest.mark.anyio
async def test_cancel_while_lookup_inflight_and_no_parallel_retries(runtime):
    env = runtime
    env.db.add(5, mode="replay")
    env.db.add(6, status="stopped")
    env.db.add(7, status="error", error_message="other failure", mode="replay")
    assert (await boot(env))["waiting_count"] == 1
    assert set(api._pending_rosters) == {4}
    env.clock += timedelta(minutes=1)
    started, release = asyncio.Event(), asyncio.Event()

    async def resolve(symbol, **kwargs):
        started.set()
        await release.wait()
        return available(symbol, **kwargs)

    env.resolve.side_effect = resolve
    first = asyncio.create_task(api.recover_roster_bots(env.clock))
    await asyncio.wait_for(started.wait(), timeout=2)
    assert (await api.recover_roster_bots(env.clock))["attempted"] == 0
    await asyncio.wait_for(api.stop_paper_trading_bot(4), timeout=2)
    release.set()
    assert (await first)["recovered"] == 0
    assert not api._active_bots and not env.pool.handlers and not api._pending_rosters
    assert env.db.rows[4]["status"] == "stopped" and not env.db.rows[4]["error_message"]
    assert (await api._start_all_paper_trading_bots(realtime_only=True))["total_count"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("missing", [False, True])
async def test_bad_checkpoint_is_not_retried_and_does_not_block_healthy_peer(runtime, missing):
    env = runtime
    env.db.add(5)
    path = checkpoint.DEFAULT_DIR / "4.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not a checkpoint")
    await boot(env)
    if missing:
        path.unlink()
    env.resolve.side_effect = available
    env.clock += timedelta(minutes=1)
    report = await api.maintain_paper_bots(env.clock)
    assert report["blocked"] == 1 and report["recovered"] == 1 and report["status"] == "partial"
    assert not api._pending_rosters and list(api._active_bots) == [5]
    if missing:
        assert not path.exists() and "遺失" in env.db.rows[4]["error_message"]
    else:
        assert path.read_bytes() == b"not a checkpoint"
    assert (await api.get_paper_trading_bot_state(4))["status"] == "error"
    assert (await api.get_paper_trading_bot(4))["status"] == "error"
    assert (await api.get_paper_trading_autostart_status())["current_counts"]["error"] == 1
    assert (await api.recover_roster_bots(env.clock))["attempted"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["write_error", "missing_row", "missing_pool"])
async def test_failed_activation_does_not_leave_a_live_writer(runtime, failure):
    env = runtime
    update = env.db.update_paper_trading_bot

    async def fail_on_running(n, data, **kwargs):
        if data.get("status") == "running":
            if failure == "write_error":
                raise OSError("write failed")
            return None
        return await update(n, data, **kwargs)

    env.db.update_paper_trading_bot = fail_on_running
    await api.schedule_paper_trading_bot_autostart(None if failure == "missing_pool" else env.pool)
    env.resolve.side_effect = available
    result = await api.recover_roster_bots(NOW + timedelta(minutes=1))
    assert result == dict(attempted=1, waiting=0, blocked=1, recovered=0)
    assert not api._active_bots and not api._pending_rosters and not env.pool.handlers
    assert env.db.rows[4]["status"] == "error"
    if failure == "missing_pool":
        assert "連線池" in env.db.rows[4]["error_message"]
    else:
        assert len(env.pool.tracked) == 2 and env.pool.tracked == env.pool.untracked


@pytest.mark.anyio
async def test_disable_during_warmup_does_not_repopulate_queue(runtime):
    started = asyncio.Event()

    async def wait(**kw):
        started.set()
        await asyncio.Event().wait()

    runtime.pool.wait_for_warmup = wait
    task = api.schedule_paper_trading_bot_autostart(runtime.pool)
    await asyncio.wait_for(started.wait(), timeout=2)
    api.schedule_paper_trading_bot_autostart(runtime.pool, enabled=False)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert api.get_paper_trading_bot_autostart_state()["state"] == "disabled"
    assert not api._pending_rosters and not api._active_bots
    runtime.resolve.assert_not_awaited()


@pytest.mark.anyio
async def test_partial_roster_does_not_authorize_unrelated_failures(runtime):
    env = runtime
    env.resolve.side_effect = lambda symbol, **kw: contract(symbol) if symbol == "TMF" else None
    assert (await boot(env))["waiting_count"] == 1
    env.db.add(5, status="error", error_message="other failure")
    env.db.add(6, status="error", error_message=api.ROSTER_WAIT_MESSAGE)
    assert (await api.recover_roster_bots(NOW + timedelta(minutes=1)))["waiting"] == 1
    assert not api._active_bots
    api.ensure_account_margin_current.assert_not_awaited()
    env.resolve.side_effect = available
    assert (await api.recover_roster_bots((NOW + timedelta(minutes=3)).replace(tzinfo=None)))["recovered"] == 1
    assert list(api._active_bots) == [4]
    assert env.db.rows[5]["status"] == env.db.rows[6]["status"] == "error"


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["strategy", "gap", "stopped", "deleted", "disabled", "shutdown"])
async def test_recheck_before_start_never_restarts_changed_bot(runtime, monkeypatch, change):
    env = runtime
    await boot(env)
    if change == "strategy":
        env.db.rows[4]["strategy_config"] = {"strategy_type": "v2"}
    elif change == "gap":
        monkeypatch.setattr(gap_recovery, "status", lambda n: {"phase": "pending"})
        monkeypatch.setattr(gap_recovery, "prepare", AsyncMock(side_effect=AssertionError("reset")))
    elif change == "stopped":
        env.db.rows[4]["status"] = "stopped"
    elif change == "deleted":
        del env.db.rows[4]
    elif change == "disabled":
        api.schedule_paper_trading_bot_autostart(env.pool, enabled=False)
    else:
        await api.shutdown_paper_trading_runtime(env.pool)
    env.resolve.side_effect = available
    await api.recover_roster_bots(NOW + timedelta(minutes=5))
    assert not api._active_bots and not env.pool.tracked and not api._pending_rosters
    if change == "gap":
        gap_recovery.prepare.assert_not_awaited()


def test_manual_start_reports_wait_and_can_cancel_from_dashboard(client, runtime):
    base = "/api/paper-trading/bots"
    result = client.post(f"{base}/4/start").json()
    assert result["status"] == "waiting"
    for row in [client.get(base).json()["items"][0], client.get(f"{base}/4").json(),
                client.get(f"{base}/4/state").json()]:
        assert row["status"] == "waiting"
        assert row["roster_recovery"]["attempts"] == 1
        assert row["roster_recovery"]["next_check_at"] == (NOW + timedelta(minutes=1)).isoformat()
    assert client.delete(f"{base}/4").status_code == 409
    assert client.delete("/api/paper-trading/accounts/4").status_code == 409
    assert client.patch(f"{base}/4", json={"name": "renamed"}).status_code == 409
    assert client.post(f"{base}/4/stop").json()["status"] == "stopped"
    assert runtime.db.rows[4]["stopped_at"] == NOW.replace(tzinfo=None, microsecond=0)
    assert not api._pending_rosters
    assert client.get(f"{base}/4/state").json()["status"] == "not_running"
