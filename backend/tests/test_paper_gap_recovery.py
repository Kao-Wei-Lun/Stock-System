import asyncio
from contextlib import asynccontextmanager
from datetime import datetime,timedelta
from unittest.mock import AsyncMock
import pytest
from paper_trading import gap_recovery as recovery, checkpoint
from paper_trading.bot_runner import PaperTradingBot,BotStatus
from paper_trading.cost_model import OrderSide
from routers import paper_trading as api
from test_paper_trading_realtime_contracts import FakeDb,FakeRealtimePool,fake_resolve_contract,fake_ensure_account_margin_current


@pytest.mark.parametrize('before,after,gap',[
    ('13:44','15:00',False),('04:59','08:45',False),
    ('13:43','15:00',True),('04:58','08:45',True),('09:00','09:02',True)])
def test_known_daily_breaks_do_not_count_as_missing_bars(before,after,gap):
    from paper_trading.bot_runner import has_unobserved_trade_minute
    assert has_unobserved_trade_minute(datetime.fromisoformat('2026-11-09T'+before),datetime.fromisoformat('2026-11-09T'+after)) is gap


class Db(FakeDb):
    def __init__(self):super().__init__();self.deleted=[];self.fail=False
    async def get_paper_trading_bot(self,bot_id,owner_id=1):
        return {**await super().get_paper_trading_bot(bot_id,owner_id),'mode':'realtime','owner_id':1}
    async def _fetchall(self,sql,params):return [await self.get_paper_trading_bot(params[0])]
    async def _execute(self,sql,params):
        if self.fail:raise OSError('database unavailable')
        self.deleted.append((sql,params))
    @asynccontextmanager
    async def transaction(self):yield


@pytest.fixture
def runtime(monkeypatch):
    db=Db();pool=FakeRealtimePool()
    monkeypatch.setenv('PAPER_BOT_GAP_POLICY','restart_experiment')
    monkeypatch.setattr(api,'db',db);monkeypatch.setattr(api,'_active_bots',{})
    monkeypatch.setattr(api,'ensure_account_margin_current',fake_ensure_account_margin_current)
    monkeypatch.setattr(api.fubon_futopt_provider,'resolve_contract',fake_resolve_contract)
    bars=[{'date':f'2026-11-09T09:{n:02}:00+08:00','open':20000,'high':20010,'low':19990,'close':20000,'volume':10} for n in range(40)]
    monkeypatch.setattr(api,'_load_realtime_warmup_bars',AsyncMock(return_value=bars))
    return db,pool


def failed_bot(bot_id=42):
    bot=PaperTradingBot(bot_id,tmf_symbol='TMFE6',tx_symbol='TXFE6')
    checkpoint.enable(bot);bot.start()
    bot.broker.create_market_order('TMFE6',OrderSide.BUY,1)
    bot._last_processed_minute={'TMFE6':'2026-11-09 09:00'}
    bot.process_candle('TMFE6',{'date':'2026-11-09T09:05:00+08:00','open':20000,'high':20010,'low':19990,'close':20000,'volume':10})
    return bot


def test_live_gap_is_structured_and_never_fills_unknown_prices():
    bot=failed_bot()
    assert bot.status==BotStatus.ERROR and not bot.broker.all_fills
    assert bot.get_state()['checkpoint']['error_code']=='exposure_price_gap'
    assert bot.get_state()['checkpoint']['gap']['gap_seconds']==300


@pytest.mark.anyio
async def test_targeted_recovery_keeps_other_bot_and_starts_new_experiment(runtime):
    db,pool=runtime;old=failed_bot();api._active_bots[42]=old
    other=checkpoint.DEFAULT_DIR/'43.json';other.write_bytes(b'other state')
    result=await api._start_paper_trading_bot_by_id(42,realtime_pool=pool,_recover_only=True)
    bot=api._active_bots[42]
    assert result['status']=='started' and bot.status==BotStatus.RUNNING
    assert bot._bar_count==0 and bot.account.cash==100000 and not bot.broker.pending_orders
    assert other.read_bytes()==b'other state' and old._handler_ref is None
    assert len(db.deleted)==6 and all(p==(1,42) for _,p in db.deleted)
    assert bot.experiment['performance_continuity']=='new_experiment'
    assert recovery.read(42)['phase']=='started' and len(pool.handlers)==1


@pytest.mark.anyio
async def test_pending_reset_retries_after_db_failure_without_erasing_other_state(runtime):
    db,pool=runtime;bot=failed_bot();record=await db.get_paper_trading_bot(42)
    meta=recovery.begin(42,record,bot._price_gap);original=checkpoint.DEFAULT_DIR/'42.json'
    db.fail=True
    with pytest.raises(OSError):await recovery.prepare(db,record,meta,1)
    assert original.exists() and recovery.read(42)['phase']=='pending'
    db.fail=False
    ready=await recovery.prepare(db,record,recovery.read(42),1)
    assert ready['phase']=='ready' and not original.exists()
    original.write_bytes(b'new experiment')
    await recovery.prepare(db,record,ready,1)
    assert original.read_bytes()==b'new experiment' and len(db.deleted)==6


@pytest.mark.anyio
async def test_warmup_failure_is_retryable_but_does_not_attach_handler(runtime,monkeypatch):
    db,pool=runtime;api._active_bots[42]=failed_bot()
    monkeypatch.setattr(api,'_load_realtime_warmup_bars',AsyncMock(return_value=[]))
    with pytest.raises(api.HTTPException):await api._start_paper_trading_bot_by_id(42,realtime_pool=pool)
    assert recovery.read(42)['phase']=='pending' and not pool.handlers
    assert not db.deleted and (checkpoint.DEFAULT_DIR/'42.json').exists()
    assert recovery.read(42)['attempts']==[]
    assert recovery.read(42)['waiting_reason']=='warmup_pending'
    assert recovery.read(42)['warmup_complete_bars']==0
    assert not recovery.eligible(recovery.read(42))
    await api.stop_paper_trading_bot(42)
    assert recovery.read(42)['phase']=='cancelled'
    assert (await api._start_paper_trading_bot_by_id(42,realtime_pool=pool,_recover_only=True))['status']=='skipped'


def test_retry_ceiling_and_unknown_errors_are_not_reset():
    assert not recovery.eligible({'attempts':[99,100,101]},now=102)
    assert recovery.eligible({'attempts':[99,100,101]},now=4000)


@pytest.mark.anyio
async def test_true_warmup_network_failure_still_counts_against_retry_ceiling(runtime,monkeypatch):
    _,pool=runtime;api._active_bots[42]=failed_bot()
    monkeypatch.setattr(api,'_load_realtime_warmup_bars',AsyncMock(side_effect=TimeoutError('network')))
    with pytest.raises(api.HTTPException):await api._start_paper_trading_bot_by_id(42,realtime_pool=pool)
    assert len(recovery.read(42)['attempts'])==1
    assert recovery.read(42).get('waiting_reason') is None
    assert not pool.handlers


@pytest.mark.anyio
async def test_data_wait_does_not_remove_earlier_faults(runtime,monkeypatch):
    import time
    _,pool=runtime;bot=failed_bot();api._active_bots[42]=bot
    record=await api.db.get_paper_trading_bot(42)
    meta=recovery.begin(42,record,bot._price_gap)
    meta['attempts']=[time.time()-120];recovery.write(42,meta)
    monkeypatch.setattr(api,'_load_realtime_warmup_bars',AsyncMock(return_value=[]))
    with pytest.raises(api.HTTPException):await api._start_paper_trading_bot_by_id(42,realtime_pool=pool)
    assert recovery.read(42)['attempts']==meta['attempts']


@pytest.mark.anyio
async def test_unknown_error_and_manual_stop_do_not_trigger_recovery(runtime):
    db,pool=runtime;bot=PaperTradingBot(42);bot.status=BotStatus.ERROR
    bot._checkpoint_error='disk error';api._active_bots[42]=bot
    result=await api._start_paper_trading_bot_by_id(42,realtime_pool=pool,_recover_only=True)
    assert result['status']=='skipped' and not db.deleted
    bot.status=BotStatus.STOPPED
    assert (await api._start_paper_trading_bot_by_id(42,realtime_pool=pool,_recover_only=True))['status']=='skipped'


@pytest.mark.anyio
async def test_concurrent_recovery_requests_reset_once(runtime):
    db,pool=runtime;api._active_bots[42]=failed_bot()
    result=await asyncio.gather(*(api._start_paper_trading_bot_by_id(42,realtime_pool=pool,_recover_only=True) for _ in range(2)))
    assert {x['status'] for x in result}=={'started','already_running'}
    assert len(db.deleted)==6 and len(pool.handlers)==1 and recovery.read(42)['generation']==1


@pytest.mark.anyio
async def test_duplicate_warmup_cannot_pretend_to_be_thirty_minutes(runtime,monkeypatch):
    _,pool=runtime;api._active_bots[42]=failed_bot()
    row={'date':'2026-11-09T09:00:00+08:00','open':20000,'high':20010,'low':19990,'close':20000,'volume':1}
    monkeypatch.setattr(api,'_load_realtime_warmup_bars',AsyncMock(return_value=[row]*50))
    with pytest.raises(api.HTTPException):await api._start_paper_trading_bot_by_id(42,realtime_pool=pool)
    assert not pool.handlers and recovery.read(42)['phase']=='pending'


@pytest.mark.anyio
async def test_corrupt_recovery_journal_is_visible_and_never_resets(runtime):
    db,pool=runtime;api._active_bots[42]=failed_bot()
    target=recovery.path(42);target.parent.mkdir(parents=True);target.write_text('{bad')
    assert recovery.status(42)['phase']=='invalid'
    with pytest.raises(ValueError):await api._start_paper_trading_bot_by_id(42,realtime_pool=pool)
    assert not db.deleted and (checkpoint.DEFAULT_DIR/'42.json').exists()
