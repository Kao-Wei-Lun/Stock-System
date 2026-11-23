import asyncio
from unittest.mock import AsyncMock

import pytest

from routers import paper_trading as api
from paper_trading.bot_runner import BotStatus
from test_paper_trading_realtime_contracts import (
    FakeDb, FakeRealtimePool, fake_resolve_contract, fake_ensure_account_margin_current,
)


@pytest.fixture
def runtime(monkeypatch):
    db = FakeDb()
    db.save_paper_trading_fills = AsyncMock()
    db.save_paper_trading_equity_snapshots = AsyncMock()
    db.save_paper_trading_risk_events = AsyncMock()
    pool = FakeRealtimePool()
    monkeypatch.setattr(api, 'db', db)
    monkeypatch.setattr(api, '_active_bots', {})
    monkeypatch.setattr(api, '_pending_rollovers', {})
    monkeypatch.setattr(api, 'ensure_account_margin_current', fake_ensure_account_margin_current)
    monkeypatch.setattr(api.fubon_futopt_provider, 'resolve_contract', fake_resolve_contract)
    monkeypatch.setattr(api, '_load_realtime_warmup_bars', AsyncMock(return_value=[]))
    return db, pool


@pytest.mark.anyio
async def test_overlapping_starts_create_one_instance_and_one_handler(runtime, monkeypatch):
    _, pool = runtime
    entered, release = asyncio.Event(), asyncio.Event()

    async def warmup(**kwargs):
        entered.set()
        await release.wait()
        return []

    monkeypatch.setattr(api, '_load_realtime_warmup_bars', warmup)
    first = asyncio.create_task(api._start_paper_trading_bot_by_id(42, realtime_pool=pool))
    await asyncio.wait_for(entered.wait(), 2)
    second = asyncio.create_task(api._start_paper_trading_bot_by_id(42, realtime_pool=pool))
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.wait_for(asyncio.gather(first, second), 5)
    assert [r['status'] for r in results] == ['started', 'already_running']
    assert len(pool.handlers) == 1
    assert len(pool.tracked) == 2


@pytest.mark.anyio
async def test_persisted_bot_offsets_advance_only_after_database_commit(runtime):
    from datetime import datetime
    db,pool=runtime
    await api._start_paper_trading_bot_by_id(42,realtime_pool=pool)
    bot=api._active_bots[42]
    bot.account.take_equity_snapshot(datetime(2026,11,20,9))
    db.persist_paper_bot_batch=AsyncMock(side_effect=[OSError('interrupted'),None])
    with pytest.raises(OSError):
        await api.persist_active_bot(42)
    assert await api.persist_active_bot(42)==1
    assert await api.persist_active_bot(42)==0
    assert db.persist_paper_bot_batch.await_args_list[0].args==db.persist_paper_bot_batch.await_args_list[1].args


@pytest.mark.anyio
async def test_online_expiry_retries_warmup_then_keeps_a_single_handler(runtime,monkeypatch):
    from paper_trading.checkpoint import save

    db,pool=runtime
    async def resolve_old(symbol,**kwargs):
        return {**await fake_resolve_contract(symbol,**kwargs),'resolved_symbol':symbol+'D6','end_date':'2026-04-15'}

    monkeypatch.setattr(api.fubon_futopt_provider,'resolve_contract',resolve_old)
    await api._start_paper_trading_bot_by_id(42,realtime_pool=pool)
    bot=api._active_bots[42]
    bot.account.cash=99900
    save(bot)
    monkeypatch.setattr(api.fubon_futopt_provider,'resolve_contract',fake_resolve_contract)
    receipt={'symbol':'TMFD6'}
    with pytest.raises(api.HTTPException,match='新契約預熱失敗'):
        await api._start_paper_trading_bot_by_id(42,realtime_pool=pool,_expiry=receipt)
    assert api._pending_rollovers=={42:'TMFD6'} and not pool.handlers

    async def warmup(**kwargs):
        return db.ohlcv[kwargs['resolved_symbol']]

    monkeypatch.setattr(api,'_load_realtime_warmup_bars',warmup)
    result=await api._start_paper_trading_bot_by_id(42,realtime_pool=pool,_expiry=receipt)
    assert result['status']=='started' and not api._pending_rollovers
    assert api._active_bots[42].account.cash==99900
    assert len(pool.handlers)==1


@pytest.mark.anyio
async def test_stop_waits_for_inflight_start_and_detaches_actual_pool(runtime, monkeypatch):
    _, pool = runtime
    entered, release = asyncio.Event(), asyncio.Event()

    async def warmup(**kwargs):
        entered.set()
        await release.wait()
        return []

    monkeypatch.setattr(api, '_load_realtime_warmup_bars', warmup)
    started = asyncio.create_task(api._start_paper_trading_bot_by_id(42, realtime_pool=pool))
    await asyncio.wait_for(entered.wait(), 2)
    stopped = asyncio.create_task(api.stop_paper_trading_bot(42))
    await asyncio.sleep(0)
    assert not stopped.done()
    release.set()
    results = await asyncio.wait_for(asyncio.gather(started, stopped), 5)
    assert [r['status'] for r in results] == ['started', 'stopped']
    assert not pool.handlers and len(pool.untracked) == 2
    assert 42 not in api._active_bots


@pytest.mark.anyio
async def test_restarting_failed_instance_retires_its_callback(runtime):
    _, pool = runtime
    await api._start_paper_trading_bot_by_id(42, realtime_pool=pool)
    old = api._active_bots[42]
    old.status = BotStatus.ERROR
    await api._start_paper_trading_bot_by_id(42, realtime_pool=pool)
    assert api._active_bots[42] is not old
    assert old.status == BotStatus.STOPPED and old._handler_ref is None
    assert len(pool.handlers) == 1 and len(pool.untracked) == 2


@pytest.mark.anyio
async def test_failed_start_releases_lifecycle_lock_for_retry(runtime, monkeypatch):
    _, pool = runtime
    original = api.db.get_paper_trading_account
    monkeypatch.setattr(api.db, 'get_paper_trading_account', AsyncMock(side_effect=RuntimeError('database unavailable')))
    with pytest.raises(RuntimeError):
        await api._start_paper_trading_bot_by_id(42, realtime_pool=pool)
    monkeypatch.setattr(api.db, 'get_paper_trading_account', original)
    result = await asyncio.wait_for(api._start_paper_trading_bot_by_id(42, realtime_pool=pool), 5)
    assert result['status'] == 'started' and len(pool.handlers) == 1


@pytest.mark.anyio
async def test_partial_subscription_failure_leaves_no_orphan_writer(runtime, monkeypatch):
    _, pool = runtime
    original = pool.track_ticker

    def fail_track(*args, **kwargs):
        raise RuntimeError('subscription failed')

    monkeypatch.setattr(pool, 'track_ticker', fail_track)
    with pytest.raises(RuntimeError, match='subscription failed'):
        await api._start_paper_trading_bot_by_id(42, realtime_pool=pool)
    assert not pool.handlers and 42 not in api._active_bots
    monkeypatch.setattr(pool, 'track_ticker', original)
    result = await api._start_paper_trading_bot_by_id(42, realtime_pool=pool)
    assert result['status'] == 'started' and len(pool.handlers) == 1


@pytest.mark.anyio
async def test_delete_waits_for_recovery_or_start_and_cannot_orphan_a_handler(runtime,monkeypatch):
    _,pool=runtime;entered=asyncio.Event();release=asyncio.Event()
    async def warmup(**kwargs):
        entered.set();await release.wait();return []
    monkeypatch.setattr(api,'_load_realtime_warmup_bars',warmup)
    starting=asyncio.create_task(api._start_paper_trading_bot_by_id(42,realtime_pool=pool))
    await asyncio.wait_for(entered.wait(),2)
    deleting=asyncio.create_task(api.delete_paper_trading_bot(42))
    await asyncio.sleep(0)
    assert not deleting.done()
    release.set();await starting
    with pytest.raises(api.HTTPException) as error:await deleting
    assert error.value.status_code==409 and len(pool.handlers)==1
