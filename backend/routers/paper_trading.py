"""
QuantVision Pro — Paper Trading API Routes

TMF 模擬交易 API：
- Bot 管理（CRUD）
- 帳戶管理
- 回放執行
- 狀態查詢（部位、委託、成交、權益、風控事件）
- 即時 Bot 啟動/停止
"""

import asyncio
import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import wraps
from uuid import uuid4
from weakref import WeakKeyDictionary
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query

from database import DEFAULT_OWNER_ID, db
from futopt_history_service import (
    date_range_to_futopt_period,
    intraday_end_bound,
    sync_futopt_intraday_ohlc,
)
from providers import fubon_futopt_provider
from schemas import (
    FuturesOrderValidatePayload,
    FuturesPositionSizePayload,
    PaperTradingAccountCreate,
    PaperTradingMarginEstimatePayload,
    PaperTradingBotCreate,
    PaperTradingBotUpdate,
    PaperTradingReplayPayload,
)
from paper_trading.cost_model import CostModel, get_product_spec
from paper_trading.research import independent_experiment_summary
from paper_trading.futures_risk_sizing import (
    FuturesPositionSizingInput,
    calculate_futures_position_sizing,
)
from paper_trading.risk_engine import RiskConfig
from paper_trading.roster_recovery import PendingRoster, RosterProbe, RosterUnavailable, defer
from paper_trading.strategy_engine import DAY_FORWARD_TYPES, REPLAY_ONLY_STRATEGIES, StrategyConfig
from paper_trading.replay_engine import ReplayEngine
from workload_executor import BoundedWorkloadExecutor, WorkloadTimeoutError
from paper_trading.margin_sync import (
    build_margin_update,
    ensure_account_margin_current,
    sync_all_paper_trading_account_margins,
    sync_paper_trading_account_margin,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/paper-trading", tags=["paper-trading"])

# 全域 bot 實例管理
_active_bots: dict[int, "PaperTradingBot"] = {}
_pending_rollovers: dict[int, str] = {}
_settlement_cache: tuple[datetime, str] | None = None
_bot_lifecycle_locks = WeakKeyDictionary()


def serialized_bot_lifecycle(method):
    """Hold ownership across provider/DB awaits, shared by manual and auto start.

    Scope locks to their event loop so test/service lifespans cannot reuse an
    asyncio lock bound to a previous loop. Different bot IDs remain independent.
    """
    @wraps(method)
    async def locked(bot_id, *args, **kwargs):
        locks = _bot_lifecycle_locks.setdefault(asyncio.get_running_loop(), {})
        lock = locks.setdefault(bot_id, asyncio.Lock())
        async with lock:
            return await method(bot_id, *args, **kwargs)
    return locked


_bot_autostart_task: asyncio.Task | None = None
_bot_autostart_state: dict = {
    "enabled": False,
    "state": "disabled",
    "attempt": 0,
    "started_at": None,
    "completed_at": None,
    "total_count": 0,
    "started_count": 0,
    "already_running_count": 0,
    "failed_count": 0,
    "last_error": None,
}
_REALTIME_POOL_UNSET = object()
REALTIME_WARMUP_LOOKBACK_BARS = 420
APP_TZ = ZoneInfo("Asia/Taipei")
ROSTER_WAIT_MESSAGE = "富邦近月合約名冊尚未就緒，等待核對微臺與台指後自動續接"


@dataclass(frozen=True)
class _RosterRequest:
    wait: PendingRoster
    config_hash: str
    pool: object
    had_checkpoint: bool


# Only an actual start request can enqueue a bot. Never infer intent from a
# generic database error, a translated error string, or an old replay.
_pending_rosters: dict[int, _RosterRequest] = {}
_roster_polling = False


def _waiting_state(bot_id, request):
    return {
        "bot_id": bot_id, "status": "waiting", "error_message": ROSTER_WAIT_MESSAGE,
        "roster_recovery": {
            "phase": "waiting", "attempts": request.wait.attempts,
            "reason": request.wait.reason, "next_check_at": request.wait.next_check_at.isoformat(),
        },
    }


replay_executor = BoundedWorkloadExecutor(name='paper-replay', executor_kind='process', timeout_seconds=120)
_replay_jobs: dict = {}
_legacy_replay_running = False


async def _resolve_nearest_futopt_contract(symbol: str, *, role: str) -> dict:
    # Match the currently tradable session so a bot restarted after the expiry
    # close does not keep binding itself to the expired daytime contract.
    resolved = await fubon_futopt_provider.resolve_contract(symbol, session="AUTO")
    if not resolved:
        raise HTTPException(502, f"Unable to resolve nearest futures contract for {role}: {symbol}")
    if str(resolved.get("instrument_type") or "future").lower() != "future":
        raise HTTPException(400, f"{role} must resolve to a futures contract")
    return resolved


async def _load_realtime_warmup_bars(
    *,
    requested_symbol: str,
    resolved_symbol: str,
    interval: str = "1m",
    lookback_bars: int = REALTIME_WARMUP_LOOKBACK_BARS,
    allow_alias_fallback: bool = True,
    raise_on_error: bool = False,
) -> list[dict]:
    now = datetime.now(APP_TZ)
    # Read a bounded number of actual contract observations across closures.
    # Calendar-day subtraction drops Friday bars on Monday; aliases remain
    # forbidden during rollover/recovery. Completed-bar validation is below.
    candidate_symbols = list(dict.fromkeys([resolved_symbol, requested_symbol])) if allow_alias_fallback else [resolved_symbol]

    async def _read_rows() -> list[dict]:
        for symbol in candidate_symbols:
            rows = await db.get_ohlcv(symbol, period="max", interval=interval, limit=lookback_bars)
            if rows:
                return rows
        return []

    rows = await _read_rows()
    if not rows:
        try:
            await asyncio.wait_for(sync_futopt_intraday_ohlc(
                fubon_futopt_provider, db, resolved_symbol, period="1d", interval=interval), 15)
            rows = await _read_rows()
        except Exception as exc:
            log.warning("paper realtime warmup sync failed for %s: %s", resolved_symbol, exc)
            if raise_on_error: raise

    rows = sorted(rows, key=lambda item: str(item.get("date") or item.get("timestamp") or ""))
    return rows[-lookback_bars:]


async def _build_position_sizing_input(payload: FuturesPositionSizePayload) -> FuturesPositionSizingInput:
    account = None
    if payload.account_id is not None:
        account = await db.get_paper_trading_account(payload.account_id, owner_id=DEFAULT_OWNER_ID)
        if not account:
            raise HTTPException(404, "Paper trading account not found")

    product = get_product_spec(payload.product_symbol)
    futures_capital = (
        payload.futures_capital
        if payload.futures_capital is not None
        else float((account or {}).get("starting_equity", 100_000))
    )
    initial_margin = (
        payload.initial_margin
        if payload.initial_margin is not None
        else float((account or {}).get("initial_margin_per_contract") or product.initial_margin or 0)
    )
    maintenance_margin = (
        payload.maintenance_margin
        if payload.maintenance_margin is not None
        else float(product.maintenance_margin or 0)
    )

    open_contracts = payload.open_contracts
    if open_contracts is None:
        open_contracts = 0
        if payload.account_id is not None:
            positions = await db.get_paper_trading_positions(payload.account_id, owner_id=DEFAULT_OWNER_ID)
            open_contracts = sum(
                abs(int(row.get("qty") or 0))
                for row in positions
                if get_product_spec(row.get("symbol") or payload.product_symbol).symbol == product.symbol
            )

    margin_used = (
        payload.margin_used
        if payload.margin_used is not None
        else float(open_contracts or 0) * initial_margin
    )

    return FuturesPositionSizingInput(
        futures_capital=futures_capital,
        point_value=payload.point_value or product.point_value,
        initial_margin=initial_margin,
        maintenance_margin=maintenance_margin,
        stop_loss_points=payload.stop_loss_points,
        stress_points=payload.stress_points,
        margin_usage_limit=payload.margin_usage_limit,
        single_trade_risk_pct=payload.single_trade_risk_pct,
        total_position_risk_pct=payload.total_position_risk_pct,
        user_max_contracts=payload.user_max_contracts,
        open_contracts=int(open_contracts or 0),
        margin_used=float(margin_used or 0),
        estimated_cost_per_contract=(payload.estimated_cost_per_contract
            if payload.estimated_cost_per_contract is not None else
            CostModel().total_estimated_cost(1, product=product, price=payload.reference_price)
            if payload.reference_price is not None else 0.0),
    )


@router.post("/risk/position-size")
async def calculate_futures_position_size(payload: FuturesPositionSizePayload):
    sizing_input = await _build_position_sizing_input(payload)
    result = calculate_futures_position_sizing(sizing_input)
    return {"sizing": {**result.to_dict(),
        "estimated_cost_per_contract": sizing_input.estimated_cost_per_contract,
        "cost_included": payload.reference_price is not None or payload.estimated_cost_per_contract is not None,
        "cost_note": "含所提供／v2日盤估計成本；夜盤或跳空請提高估值。" if payload.reference_price is not None or payload.estimated_cost_per_contract is not None
            else "未提供價格與成本，此預覽未含費稅滑價；實際模擬仍會扣除成本。"}}


@router.post("/orders/validate")
async def validate_paper_trading_order(payload: FuturesOrderValidatePayload):
    sizing_input = await _build_position_sizing_input(payload)
    result = calculate_futures_position_sizing(sizing_input)
    allowed = payload.requested_qty <= result.addable_contracts
    return {
        "allowed": allowed,
        "deny_reasons": [] if allowed else ["order_size_exceeded"],
        "requested_qty": payload.requested_qty,
        "allowed_qty": result.addable_contracts,
        "sizing": result.to_dict(),
    }


# ─── Accounts ─────────────────────────────────────────────────

@router.post("/accounts")
async def create_paper_trading_account(payload: PaperTradingAccountCreate):
    data = payload.model_dump()
    margin_update, _ = await build_margin_update(
        fubon_futopt_provider,
        data.get("product_symbol") or "TMF",
        current_margin=data.get("initial_margin_per_contract"),
        app_tz=APP_TZ,
    )
    data.update(margin_update)
    account = await db.create_paper_trading_account(data, owner_id=DEFAULT_OWNER_ID)
    return account


@router.get("/accounts")
async def list_paper_trading_accounts():
    return {"items": await db.list_paper_trading_accounts(owner_id=DEFAULT_OWNER_ID)}


@router.post("/accounts/margin/estimate")
async def estimate_paper_trading_margin(payload: PaperTradingMarginEstimatePayload):
    margin_update, ok = await build_margin_update(
        fubon_futopt_provider,
        payload.product_symbol,
        current_margin=None,
        app_tz=APP_TZ,
    )
    return {"ok": ok, **margin_update}


@router.post("/accounts/margins/refresh")
async def refresh_all_paper_trading_margins():
    return await sync_all_paper_trading_account_margins(
        db,
        fubon_futopt_provider,
        owner_id=DEFAULT_OWNER_ID,
        app_tz=APP_TZ,
        reason="manual-api",
    )


@router.post("/accounts/{account_id}/margin/refresh")
async def refresh_paper_trading_account_margin(account_id: int):
    account = await db.get_paper_trading_account(account_id, owner_id=DEFAULT_OWNER_ID)
    if not account:
        raise HTTPException(404, "Paper trading account not found")
    return await sync_paper_trading_account_margin(
        db,
        fubon_futopt_provider,
        account,
        owner_id=DEFAULT_OWNER_ID,
        app_tz=APP_TZ,
    )


@router.get("/accounts/{account_id}")
async def get_paper_trading_account(account_id: int):
    account = await db.get_paper_trading_account(account_id, owner_id=DEFAULT_OWNER_ID)
    if not account:
        raise HTTPException(404, "Paper trading account not found")
    return account


@router.delete("/accounts/{account_id}")
async def delete_paper_trading_account(account_id: int):
    account_bots = await db.list_paper_trading_bots(
        owner_id=DEFAULT_OWNER_ID,
        account_id=account_id,
    )
    running_bot_ids = [
        int(bot["id"])
        for bot in account_bots
        if int(bot.get("id") or 0) in _active_bots or int(bot.get("id") or 0) in _pending_rosters
    ]
    if running_bot_ids:
        raise HTTPException(409, f"Stop running paper trading bots before deleting account: {running_bot_ids}")

    deleted = await db.delete_paper_trading_account(account_id, owner_id=DEFAULT_OWNER_ID)
    if not deleted:
        raise HTTPException(404, "Paper trading account not found")
    return {"ok": True, "account_id": account_id}


# ─── Bots ─────────────────────────────────────────────────────

@router.post("/bots")
async def create_paper_trading_bot(payload: PaperTradingBotCreate):
    data = payload.model_dump()
    # 驗證帳戶存在
    account = await db.get_paper_trading_account(data["account_id"], owner_id=DEFAULT_OWNER_ID)
    if not account:
        raise HTTPException(400, "Paper trading account not found")
    if (data.get("strategy_config") or {}).get("strategy_type") in DAY_FORWARD_TYPES:
        if (data["product_symbol"], data["direction_symbol"], data["holding_policy"], account.get("product_symbol")) != ("TMF", "TXF", "day_only", "TMF"):
            raise HTTPException(400, "日盤趨勢模擬只支援 TMF 與 TXF 近月，且不得隔夜")
    bot = await db.create_paper_trading_bot(data, owner_id=DEFAULT_OWNER_ID)
    return bot


@router.get("/bots")
async def list_paper_trading_bots(
    account_id: int | None = Query(None),
):
    records = await db.list_paper_trading_bots(owner_id=DEFAULT_OWNER_ID, account_id=account_id)
    return {"items": [await _sync_bot_runtime(record) for record in records]}


async def _sync_bot_runtime(record, state=None):
    """A successful start is not evidence that a restored bot remains healthy.

    Persist runtime failures when polled so list/detail/status agree. Never
    repair missing-price evidence by marking the bot running or resetting funds.
    """
    instance = _active_bots.get(record['id'])
    from paper_trading import gap_recovery
    recovery = gap_recovery.status(record['id'])
    recovery_policy=gap_recovery.policy()
    if recovery or recovery_policy!='pause':
        record = {**record, 'recovery':recovery, 'recovery_policy':recovery_policy}
    if state is None and instance is not None:
        state = instance.get_state()
    if state is None:
        if request := _pending_rosters.get(record['id']):
            return {**record, **_waiting_state(record['id'], request)}
        return record
    patch = {'status': state['status'], 'bar_count': state.get('bar_count', 0),
             'error_message': ((state.get('checkpoint') or {}).get('error') or '模擬執行失敗，請查看狀態')
                              if state['status'] == 'error' else None}
    changed = {key: value for key, value in patch.items() if record.get(key) != value}
    if changed:
        await db.update_paper_trading_bot(record['id'], changed, owner_id=DEFAULT_OWNER_ID)
    return {**record, **patch}


@router.get("/bots/{bot_id}")
async def get_paper_trading_bot(bot_id: int):
    bot = await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
    if not bot:
        raise HTTPException(404, "Paper trading bot not found")
    return await _sync_bot_runtime(bot)


@router.patch("/bots/{bot_id}")
@serialized_bot_lifecycle
async def update_paper_trading_bot(bot_id: int, payload: PaperTradingBotUpdate):
    existing = await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
    if not existing:
        raise HTTPException(404, "Paper trading bot not found")
    data = payload.model_dump(exclude_none=True)
    if bot_id in _pending_rosters:
        if data.get("status") != "stopped":
            raise HTTPException(409, "請先取消等待近月合約，再修改模擬 Bot")
        data["error_message"] = None
    updated = await db.update_paper_trading_bot(bot_id, data, owner_id=DEFAULT_OWNER_ID)
    if data.get("status") == "stopped":
        _pending_rosters.pop(bot_id, None)
    return updated


@router.delete("/bots/{bot_id}")
@serialized_bot_lifecycle
async def delete_paper_trading_bot(bot_id: int):
    if bot_id in _active_bots or bot_id in _pending_rollovers or bot_id in _pending_rosters:
        raise HTTPException(409, "Stop the paper trading bot before deleting it")

    deleted = await db.delete_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
    if not deleted:
        raise HTTPException(404, "Paper trading bot not found")
    return {"ok": True, "bot_id": bot_id}


# ─── Bot Start/Stop ───────────────────────────────────────────

@serialized_bot_lifecycle
async def _start_paper_trading_bot_by_id(
    bot_id: int,
    *,
    realtime_pool=_REALTIME_POOL_UNSET,
    _recover_only=False,
    _expiry=None,
    _probe=None,
    _automatic=False,
) -> dict:
    """Start one realtime paper trading bot and return the API payload."""
    if request := _pending_rosters.get(bot_id):
        return _waiting_state(bot_id, request)
    bot_record = await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
    if not bot_record:
        raise HTTPException(404, "Paper trading bot not found")
    if _automatic and (bot_record.get("status") == "stopped" or bot_record.get("mode") != "realtime"):
        return {"status": "skipped"}
    return await _start_locked(bot_record, realtime_pool, _recover_only, _expiry, _probe)


async def _start_locked(bot_record, realtime_pool, _recover_only=False, _expiry=None, _probe=None):
    """Caller owns the lifecycle lock, including during roster recovery."""
    from paper_trading.bot_runner import PaperTradingBot, BotStatus
    bot_id = bot_record["id"]

    previous = _active_bots.get(bot_id)
    if _expiry is None and previous and previous.status == BotStatus.RUNNING:
        return {"status": "already_running", "bot": _active_bots[bot_id].get_state()}

    requested_product_symbol = str(bot_record.get("product_symbol") or "TMF").strip().upper()
    requested_direction_symbol = str(bot_record.get("direction_symbol") or "TXF").strip().upper()
    resolved_pair = None
    if _expiry is not None:
        old_symbol=_expiry['symbol']
        if requested_product_symbol!='TMF' or not (
            (previous and previous.status==BotStatus.RUNNING and previous.tmf_symbol==old_symbol)
            or _pending_rollovers.get(bot_id)==old_symbol
        ):
            return {'status':'skipped'}
        product=await _resolve_nearest_futopt_contract(requested_product_symbol,role='paper rollover product')
        direction=await _resolve_nearest_futopt_contract(requested_direction_symbol,role='paper rollover direction')
        if product['resolved_symbol']==old_symbol:
            return {'status':'waiting'}
        resolved_pair = (product, direction)
        _pending_rollovers[bot_id]=old_symbol

    from paper_trading import gap_recovery
    previous_state = previous.get_state() if previous else {}
    meta = gap_recovery.read(bot_id)
    has_gap = previous_state.get('checkpoint',{}).get('error_code') == 'exposure_price_gap'
    pending = meta.get('phase') in ('pending','ready')
    if _recover_only and (gap_recovery.policy()!='restart_experiment' or not (has_gap or pending)):
        return {'status':'skipped'}  # A manual stop won the lifecycle lock.
    recovering = gap_recovery.policy()=='restart_experiment' and (has_gap or pending)
    if pending and not recovering:
        raise HTTPException(409,'模擬重設尚未完成；恢復原政策後才能繼續，未載入舊資金。')
    if recovering and not gap_recovery.eligible(meta):
        raise HTTPException(409,'行情中斷恢復冷卻中；每小時最多3次，請檢查來源穩定性。')
    if previous is not None:
        # Failed instances may still own SDK callbacks. Retire and persist them
        # before restoring a replacement; never leave a second writer behind.
        previous.stop()
        _active_bots.pop(bot_id, None)

    if recovering:
        if not pending:
            meta=gap_recovery.begin(bot_id,bot_record,previous_state['checkpoint'].get('gap'))
        meta=gap_recovery.attempted(bot_id,meta)
    reset_pending = recovering and meta['phase'] == 'pending'

    # 取得帳戶設定
    account = await db.get_paper_trading_account(
        bot_record["account_id"], owner_id=DEFAULT_OWNER_ID,
    )
    if not account:
        raise HTTPException(400, "Associated account not found")
    # Keep gap resets and expiry settlement under their existing policies.
    # Check the shared pair before any broker margin calls or checkpoint writes.
    if (bot_record.get("mode") == "realtime" and not recovering and _expiry is None
            and bot_id not in _pending_rollovers
            and (requested_product_symbol, requested_direction_symbol) == ("TMF", "TXF")):
        if not account.get("is_active", True):
            raise HTTPException(409, "模擬帳戶已停用")
        kind = (bot_record.get("strategy_config") or account.get("strategy_config") or {}).get("strategy_type")
        if kind in REPLAY_ONLY_STRATEGIES:
            raise HTTPException(400, "此策略目前僅供歷史研究，尚未開放即時 Bot")
        probe = _probe or RosterProbe(fubon_futopt_provider)
        try:
            resolved_pair = await probe.resolve_pair(requested_product_symbol, requested_direction_symbol)
        except RosterUnavailable as exc:
            from paper_trading import checkpoint

            prior = _pending_rosters.get(bot_id)
            wait = defer(datetime.now(APP_TZ), exc.reason, prior.wait if prior else None)
            if prior is None:
                had_checkpoint = (checkpoint.DEFAULT_DIR / f"{bot_id}.json").is_file()
                # Keep the existing DB status vocabulary. Only a live request
                # can display 'waiting' or authorize the periodic start below.
                await db.update_paper_trading_bot(bot_id, {
                    "status": "error", "error_message": ROSTER_WAIT_MESSAGE,
                }, owner_id=DEFAULT_OWNER_ID)
                request = _RosterRequest(wait, gap_recovery.config_hash(bot_record), realtime_pool, had_checkpoint)
            else:
                request = replace(prior, wait=wait)
            _pending_rosters[bot_id] = request
            return _waiting_state(bot_id, request)
    account = await ensure_account_margin_current(
        db,
        fubon_futopt_provider,
        account,
        owner_id=DEFAULT_OWNER_ID,
        app_tz=APP_TZ,
    )

    # 建立 bot 實例
    risk_config = RiskConfig.from_dict(account.get("risk_config", {}) or {})
    # 用帳戶層級的 starting_equity / initial_margin_per_contract 覆蓋 risk_config 預設值
    risk_config.starting_equity = float(account.get("starting_equity", risk_config.starting_equity))
    risk_config.initial_margin_per_contract = float(
        account.get("initial_margin_per_contract", risk_config.initial_margin_per_contract)
    )
    strategy_config = StrategyConfig.from_dict(
        bot_record.get("strategy_config") or account.get("strategy_config") or {},
    )
    if strategy_config.strategy_type in REPLAY_ONLY_STRATEGIES:
        raise HTTPException(400, '此策略目前僅供歷史研究，尚未開放即時 Bot')
    cost_model = CostModel.for_new_run(account.get("cost_model", {}))
    if resolved_pair:
        product_resolution, direction_resolution = resolved_pair
    else:
        product_resolution = await _resolve_nearest_futopt_contract(requested_product_symbol, role="paper trading product")
        direction_resolution = await _resolve_nearest_futopt_contract(requested_direction_symbol, role="direction filter")
    resolved_product_symbol = product_resolution["resolved_symbol"]
    resolved_direction_symbol = direction_resolution["resolved_symbol"]
    product = get_product_spec(requested_product_symbol)
    if strategy_config.strategy_type in DAY_FORWARD_TYPES and (
            requested_product_symbol != "TMF" or requested_direction_symbol != "TXF"
            or not resolved_product_symbol.startswith("TMF") or len(resolved_product_symbol) != 5
            or "TXF" + resolved_product_symbol[3:] != resolved_direction_symbol
            or risk_config.holding_policy.value != "day_only" or bot_record.get("holding_policy") == "overnight_allowed"):
        raise HTTPException(400, "日盤趨勢模擬需要同到期月的 TMF、TXF 及日內風控")

    bot_instance = PaperTradingBot(
        bot_id=bot_id,
        risk_config=risk_config,
        strategy_config=strategy_config,
        cost_model=cost_model,
        product=product,
        tx_symbol=resolved_direction_symbol,
        tmf_symbol=resolved_product_symbol,
        tx_requested_symbol=requested_direction_symbol,
        tmf_requested_symbol=requested_product_symbol,
        data_source="fubon_neo",
    )
    bot_instance.experiment = meta or None

    # Restore before warmup; failures must never silently create fresh capital.
    from paper_trading.checkpoint import enable as enable_checkpoint
    from paper_trading.expiry import fetch_final_settlement
    try:
        def lookup(symbol):
            if _expiry is not None and _expiry['symbol']==symbol:
                return _expiry
            return fetch_final_settlement(symbol)
        # A pending reset still has the old journal. Warm a separate instance
        # before committing the reset. A ready journal can restore an already
        # published new checkpoint after an interruption.
        if not reset_pending:
            restored = await asyncio.to_thread(enable_checkpoint, bot_instance, settlement_lookup=lookup,
                allow_margin_update=account.get('margin_source') in ('taifex_index_margin', 'fubon_query_estimate_margin'))
            # A disappearing checkpoint must not turn a retry into a new account.
            request = _pending_rosters.get(bot_id)
            if request and request.had_checkpoint and not restored:
                raise ValueError("等待名冊期間原續接檔已遺失，請核對備份")
    except Exception as exc:
        log.warning('Paper bot %s checkpoint restore rejected: %s', bot_id, exc)
        detail = str(exc) if isinstance(exc, ValueError) else '續接檔格式或欄位異常，請檢查備份'
        raise HTTPException(409, f'模擬帳戶續接失敗：{detail}；未重設帳戶。') from exc
    rollover_required = bot_instance._checkpoint_rollover_pending
    if bot_instance.uses_opening_feed:
        from paper_trading.day_trend import paired_windows, seed_history
        opening_now = datetime.now(APP_TZ)
        if bot_instance.uses_hourly_feed:
            opening_rows = await db.get_paper_opening_rows(opening_now.date(), opening_now.date(), hourly=True)
        else:
            opening_rows = await db.get_paper_opening_rows(opening_now.date() - timedelta(days=28), opening_now.date())
            seed_history(bot_instance.strategy, paired_windows(opening_rows, opening_now), opening_now.date().isoformat())
            if rollover_required and len(bot_instance.strategy.history) < 5:
                raise HTTPException(409, "換月時缺少五個合格日盤，保留原續接檔")
        bot_instance._checkpoint_rollover_pending = False
    else:
        warmup_options = {'allow_alias_fallback': False, 'raise_on_error':recovering} if rollover_required or recovering else {}
        try:
            tx_warmup_bars = await _load_realtime_warmup_bars(
                requested_symbol=requested_direction_symbol,
                resolved_symbol=resolved_direction_symbol,
                **warmup_options,
            )
            tmf_warmup_bars = await _load_realtime_warmup_bars(
                requested_symbol=requested_product_symbol,
                resolved_symbol=resolved_product_symbol,
                **warmup_options,
            )
            if recovering or rollover_required:
                # Only distinct completed bars qualify a new contract or experiment.
                cutoff=datetime.now(APP_TZ).replace(second=0,microsecond=0)
                def completed(rows,symbol):
                    values={}
                    for raw in rows:
                        bar=bot_instance._parse_candle(raw,symbol)
                        if bar and bar.time<cutoff:values[bar.time]=bar.to_dict()
                    return [values[t] for t in sorted(values)]
                tx_warmup_bars=completed(tx_warmup_bars,resolved_direction_symbol)
                tmf_warmup_bars=completed(tmf_warmup_bars,resolved_product_symbol)
                aligned=len({r['time'] for r in tx_warmup_bars}&{r['time'] for r in tmf_warmup_bars})
                if recovering and aligned<30:
                    raise gap_recovery.WarmupPending(aligned)
            warmed = bot_instance.warm_up(tx_warmup_bars, tmf_warmup_bars)
            if recovering and (not tx_warmup_bars or warmed < 30):
                raise gap_recovery.WarmupPending(warmed)
            log.info(
                "Paper trading bot %s warmed up with %s bars (%s/%s)",
                bot_id,
                warmed,
                resolved_direction_symbol,
                resolved_product_symbol,
            )
        except gap_recovery.WarmupPending as exc:
            gap_recovery.waiting_for_warmup(bot_id,exc)
            raise HTTPException(409,str(exc)+'；每分鐘檢查，不計入故障重試次數。') from exc
        except Exception as exc:
            if recovering:
                gap_recovery.failed(bot_id,str(exc))
                raise HTTPException(409,'新一輪模擬預熱尚未完成，等待來源恢復後自動重試。') from exc
            if rollover_required:
                log.warning('Paper bot %s rollover warmup failed: %s', bot_id, exc)
                raise HTTPException(409, '新契約預熱失敗，原模擬帳戶與續接檔已保留，請待新契約資料就緒後重試。') from exc
            log.warning("Paper trading bot %s warmup skipped: %s", bot_id, exc)

    if reset_pending:
        meta = await gap_recovery.prepare(db, bot_record, meta, DEFAULT_OWNER_ID)
        await asyncio.to_thread(enable_checkpoint, bot_instance)

    # API 呼叫維持既有行為；lifespan 自動啟動則明確注入同一個 pool，
    # 避免啟動階段循環 import 或綁到錯誤的 runtime instance。
    if realtime_pool is _REALTIME_POOL_UNSET:
        try:
            from main import fubon_realtime_pool
            resolved_realtime_pool = fubon_realtime_pool
        except (ImportError, AttributeError):
            resolved_realtime_pool = None
    else:
        resolved_realtime_pool = realtime_pool
    if bot_id in _pending_rosters and resolved_realtime_pool is None and not bot_instance.uses_opening_feed:
        raise HTTPException(409, "即時行情連線池尚未建立，無法續接模擬 Bot")
    bot_instance.start(resolved_realtime_pool)
    if bot_instance.uses_opening_feed:
        from paper_trading.day_trend import advance
        advance(bot_instance, opening_rows, opening_now, starting=True)
        if bot_instance.status != BotStatus.RUNNING:
            raise HTTPException(409, bot_instance._checkpoint_error or "日盤模擬尚未就緒")

    # A failed or cancelled DB update must not leave an unowned live handler.
    try:
        if recovering:
            meta={**meta,'phase':'started','started_at':datetime.now(APP_TZ).isoformat(),'last_error':None}
            gap_recovery.write(bot_id,meta)
            bot_instance.experiment=meta
        updated = await db.update_paper_trading_bot(bot_id, {
            "status": "running",
            "started_at": bot_instance.started_at.isoformat() if bot_instance.started_at else None,
            "stopped_at": None,
            "error_message": None,
        }, owner_id=DEFAULT_OWNER_ID)
        if not updated or updated.get("status") != "running":
            raise HTTPException(409, "模擬 Bot 啟動狀態未成功儲存，已停止行情追蹤")
    except (Exception, asyncio.CancelledError):
        bot_instance.stop()
        raise
    _active_bots[bot_id] = bot_instance
    _pending_rollovers.pop(bot_id,None)

    return {"status": "started", "bot": bot_instance.get_state()}


async def _persist_bot(bot,account_id):
    batch=bot.persistence_batch()
    if any(batch.values()):
        await db.persist_paper_bot_batch(bot.bot_id,account_id,DEFAULT_OWNER_ID,batch)
        bot.mark_persisted(batch)
    return sum(map(len,batch.values()))


@serialized_bot_lifecycle
async def persist_active_bot(bot_id):
    instance=_active_bots.get(bot_id)
    if not instance:
        return 0
    row=await db.get_paper_trading_bot(bot_id,owner_id=DEFAULT_OWNER_ID)
    return await _persist_bot(instance,row['account_id']) if row else 0


@serialized_bot_lifecycle
async def advance_day_trend(bot_id, now, cache=None):
    """與停止、重啟、換月共用生命週期鎖，只處理當天已完成的同月分鐘線。"""
    from paper_trading.day_trend import advance
    bot = _active_bots.get(bot_id)
    if not bot or bot.status.value != "running" or not getattr(bot, "uses_opening_feed", False):
        return
    day = now.date().isoformat()
    new_day = bot.strategy.observation_day != day
    minute = now.hour * 60 + now.minute
    hourly = bot.uses_hourly_feed
    if minute < 525 or (minute > (825 if hourly else 585) and not (bot.account.position or bot.broker.pending_orders)):
        return
    # 盤前啟動或缺棒時，觀察日已更新，最後收棒可能仍是前一交易日。
    # 只有當日完整的結束分鐘才能略過後續輪詢。
    end_time = "13:30" if hourly else "09:30"
    if not new_day and bot._last_processed_minute.get(bot.tmf_symbol) == f"{day} {end_time}":
        return
    start = now.date() - timedelta(days=28 if new_day and not hourly else 0)
    # 同一輪各帳戶共用同一份報價快照，不共用策略狀態、資金或委託。
    cache = {} if cache is None else cache
    key = (start, now.date(), hourly)
    if key not in cache:
        cache[key] = await db.get_paper_opening_rows(start, now.date(), hourly=hourly)
    advance(bot, cache[key], now)


@serialized_bot_lifecycle
async def _resume_roster_bot(bot_id, request, probe):
    """Recheck intent after the shared provider await, while holding the start/stop lock."""
    from paper_trading import gap_recovery

    if _pending_rosters.get(bot_id) is not request:
        return "skipped"
    row = await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
    if (not row or bot_id in _active_bots or bot_id in _pending_rollovers
            or row.get("status") != "error" or row.get("error_message") != ROSTER_WAIT_MESSAGE):
        _pending_rosters.pop(bot_id, None)
        return "skipped"
    try:
        if gap_recovery.config_hash(row) != request.config_hash:
            raise HTTPException(409, "模擬 Bot 設定已改變，請重新確認後啟動")
        if gap_recovery.status(bot_id).get("phase") in ("invalid", "pending", "ready"):
            raise HTTPException(409, "模擬帳戶另有待核對的缺棒紀錄，停止名冊續接")
        # Never request a reset. Use the original warmup, margin and checkpoint checks.
        result = await _start_locked(row, request.pool, _probe=probe)
    except HTTPException as exc:
        message = str(exc.detail)[:1000]
    except Exception:
        log.exception("Paper bot %s could not resume after contract resolution", bot_id)
        message = "近月合約已恢復，模擬 Bot 續接失敗，請檢查紀錄"
    else:
        if result["status"] != "waiting":
            _pending_rosters.pop(bot_id, None)
        return result["status"]

    # A checkpoint, account or warmup failure is not another roster miss.
    _pending_rosters.pop(bot_id, None)
    await db.update_paper_trading_bot(bot_id, {"status": "error", "error_message": message},
                                      owner_id=DEFAULT_OWNER_ID)
    return "blocked"


async def recover_roster_bots(now=None):
    """One shared lookup per due maintenance round. Idle rounds never query the broker."""
    global _roster_polling
    now = now or datetime.now(APP_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=APP_TZ)
    counts = dict(attempted=0, recovered=0, blocked=0, waiting=len(_pending_rosters))
    if _roster_polling or (_bot_autostart_task and not _bot_autostart_task.done()):
        return counts
    due = [(n, req) for n, req in _pending_rosters.items() if req.wait.next_check_at <= now]
    if not due:
        return counts
    _roster_polling = True
    try:
        probe = RosterProbe(fubon_futopt_provider)
        try:
            # No bot lock during the network check. Stop can cancel immediately.
            await probe.resolve_pair("TMF", "TXF")
        except RosterUnavailable as exc:
            for n, req in due:
                if _pending_rosters.get(n) is req:
                    _pending_rosters[n] = replace(req, wait=defer(now, exc.reason, req.wait))
            log.info("Paper roster not ready (%s), waiting=%s", exc.reason, len(_pending_rosters))
        else:
            for n, req in due:
                try:
                    status = await _resume_roster_bot(n, req, probe)
                except Exception:
                    log.exception("Paper roster recovery could not access bot %s", n)
                    status = "blocked"
                counts["attempted"] += int(status != "skipped")
                counts["recovered"] += int(status == "started")
                counts["blocked"] += int(status == "blocked")
            log.info("Paper roster recovery: recovered=%s blocked=%s waiting=%s",
                     counts["recovered"], counts["blocked"], len(_pending_rosters))
    finally:
        _roster_polling = False
    counts["waiting"] = len(_pending_rosters)
    return counts


async def maintain_paper_bots(now=None):
    from paper_trading.expiry import final_settlement, receipt_due, settlement_document
    from paper_trading.bot_runner import BotStatus
    global _settlement_cache
    now=now or datetime.now(APP_TZ)
    persisted=0
    persistence_failures=0
    candidates=dict(_pending_rollovers)
    minute_rows = {}
    for identity,bot in list(_active_bots.items()):
        if getattr(bot, "uses_opening_feed", False):
            try:
                await advance_day_trend(identity, now, minute_rows)
            except Exception:
                bot.strategy.message = "已收棒行情或紀錄更新失敗，等待重試"
                log.exception("Day trend paper update deferred for %s", identity)
        try:
            persisted+=await persist_active_bot(identity)
        except Exception:
            persistence_failures+=1
            log.warning('Paper bot %s ledger persistence deferred',identity,exc_info=True)
        if bot.status==BotStatus.RUNNING and bot.tmf_requested_symbol=='TMF' and receipt_due(bot.tmf_symbol,now):
            candidates[identity]=bot.tmf_symbol
    if candidates and (not _settlement_cache or now-_settlement_cache[0]>=timedelta(minutes=5)):
        _settlement_cache=(now,await asyncio.to_thread(settlement_document))
    pending=0
    for identity,symbol in candidates.items():
        try:
            receipt=final_settlement(_settlement_cache[1],symbol,now=now)
        except ValueError:
            # Most days no matching expiration exists yet.
            pending+=int(identity in _pending_rollovers)
            continue
        try:
            result=await _start_paper_trading_bot_by_id(identity,_expiry=receipt)
            pending+=int(result['status']=='waiting')
        except (HTTPException,ValueError) as exc:
            pending+=1
            log.warning('Paper bot %s expiry rollover is waiting: %s',identity,type(exc).__name__)
    roster = await recover_roster_bots(now)
    status = 'partial' if persistence_failures or roster['blocked'] else (
        'waiting' if pending or roster['waiting'] else 'ready')
    return {'status':status,'persisted':persisted,'pending_rollovers':pending,
            'persistence_failures':persistence_failures, **roster}


async def recover_paper_gap_bots():
    """Bounded recovery of known gaps only. Unknown/corrupt state stays closed."""
    from paper_trading import gap_recovery
    if gap_recovery.policy()!='restart_experiment':return {'status':'disabled'}
    rows=await db.list_paper_trading_bots(owner_id=DEFAULT_OWNER_ID)
    result={'attempted':0,'recovered':0,'waiting':0,'blocked':0}
    for record in rows:
        if record.get('mode')!='realtime':continue
        bot_id=record['id'];instance=_active_bots.get(bot_id)
        state=instance.get_state() if instance else {}
        try:meta=gap_recovery.read(bot_id)
        except (OSError,ValueError,TypeError):
            result['blocked']+=1
            continue
        if state.get('checkpoint',{}).get('error_code')!='exposure_price_gap' and meta.get('phase') not in ('pending','ready'):continue
        if not gap_recovery.eligible(meta):result['waiting']+=1;continue
        result['attempted']+=1
        try:
            response=await _start_paper_trading_bot_by_id(bot_id,_recover_only=True)
            result['recovered']+=int(response['status']=='started')
        except Exception as exc:
            gap_recovery.failed(bot_id,exc.detail if isinstance(exc,HTTPException) else type(exc).__name__)
            result['waiting']+=1
        if result['attempted']>=2:break
    if result['blocked']:raise ValueError('paper_gap_recovery_journal_invalid')
    return result


async def _start_all_paper_trading_bots(
    *,
    account_id: int | None = None,
    realtime_only: bool = False,
    realtime_pool=_REALTIME_POOL_UNSET,
) -> dict:
    """啟動符合條件的 Bot；單一 Bot 失敗時會繼續處理下一個。"""
    bots = await db.list_paper_trading_bots(
        owner_id=DEFAULT_OWNER_ID,
        account_id=account_id,
    )
    if realtime_only:
        bots = [
            bot
            for bot in bots
            if str(bot.get("mode") or "realtime").strip().lower() == "realtime"
            and bot.get("status") != "stopped"
        ]
    probe = RosterProbe(fubon_futopt_provider)
    items = []
    started_count = 0
    already_running_count = 0
    waiting_count = 0
    failed_count = 0

    for bot_record in bots:
        bot_id = int(bot_record.get("id") or 0)
        if bot_id <= 0:
            continue
        try:
            result = await _start_paper_trading_bot_by_id(
                bot_id,
                realtime_pool=realtime_pool,
                _probe=probe,
                _automatic=realtime_only,
            )
            status = str(result.get("status") or "")
            if status == "started":
                started_count += 1
            elif status == "already_running":
                already_running_count += 1
            elif status == "waiting":
                waiting_count += 1
            items.append({
                "bot_id": bot_id,
                "status": status,
                "bot": result.get("bot"),
                **({"roster_recovery": result["roster_recovery"]} if "roster_recovery" in result else {}),
            })
        except HTTPException as exc:
            failed_count += 1
            try:
                await db.update_paper_trading_bot(
                    bot_id,
                    {"status": "error", "error_message": str(exc.detail)[:1000]},
                    owner_id=DEFAULT_OWNER_ID,
                )
            except Exception:
                log.exception("Failed to persist paper trading bot %s start error", bot_id)
            items.append({
                "bot_id": bot_id,
                "status": "error",
                "detail": exc.detail,
            })
        except Exception as exc:
            failed_count += 1
            log.exception("Failed to start paper trading bot %s in bulk start", bot_id)
            try:
                await db.update_paper_trading_bot(
                    bot_id,
                    {"status": "error", "error_message": str(exc)[:1000]},
                    owner_id=DEFAULT_OWNER_ID,
                )
            except Exception:
                log.exception("Failed to persist paper trading bot %s start error", bot_id)
            items.append({
                "bot_id": bot_id,
                "status": "error",
                "detail": str(exc),
            })

    if failed_count:
        status = "completed_with_errors"
    elif waiting_count:
        status = "waiting"
    elif started_count:
        status = "started"
    elif already_running_count:
        status = "already_running"
    else:
        status = "no_bots"

    return {
        "status": status,
        "total_count": len(items),
        "started_count": started_count,
        "already_running_count": already_running_count,
        "waiting_count": waiting_count,
        "failed_count": failed_count,
        "items": items,
    }


@router.post("/bots/start-all")
async def start_all_paper_trading_bots(account_id: int | None = Query(None)):
    """啟動所有尚未執行的 Bot；單一 Bot 失敗時會繼續處理下一個。"""
    return await _start_all_paper_trading_bots(account_id=account_id)


def get_paper_trading_bot_autostart_state() -> dict:
    result = dict(_bot_autostart_state)
    due = min((item.wait.next_check_at for item in _pending_rosters.values()), default=None)
    result["roster_recovery"] = {
        "waiting_count": len(_pending_rosters),
        "next_check_at": due.isoformat() if due else None,
    }
    if due and result["state"] == "completed":
        result["state"] = "waiting_for_roster"
    return result


async def _run_paper_trading_bot_autostart(
    realtime_pool,
    *,
    warmup_timeout_seconds: float,
    max_attempts: int,
    retry_delay_seconds: float,
    sleep=asyncio.sleep,
) -> dict:
    """等待行情暖機後，自動恢復所有即時模擬交易 Bot。"""
    _bot_autostart_state.update({
        "enabled": True,
        "state": "waiting_for_provider",
        "attempt": 0,
        "started_at": datetime.now(APP_TZ).isoformat(),
        "completed_at": None,
        "total_count": 0,
        "started_count": 0,
        "already_running_count": 0,
        "failed_count": 0,
        "last_error": None,
    })
    try:
        wait_for_warmup = getattr(realtime_pool, "wait_for_warmup", None)
        if callable(wait_for_warmup):
            warmed = await wait_for_warmup(timeout=max(0.0, warmup_timeout_seconds))
            if not warmed:
                log.warning(
                    "Paper trading bot autostart continuing after provider warmup "
                    "timeout or incomplete connection"
                )

        summary: dict = {}
        attempts = max(1, int(max_attempts))
        for attempt in range(1, attempts + 1):
            _bot_autostart_state.update({
                "state": "starting",
                "attempt": attempt,
                "last_error": None,
            })
            summary = await _start_all_paper_trading_bots(
                realtime_only=True,
                realtime_pool=realtime_pool,
            )
            _bot_autostart_state.update({
                "total_count": int(summary.get("total_count") or 0),
                "started_count": int(summary.get("started_count") or 0),
                "already_running_count": int(summary.get("already_running_count") or 0),
                "failed_count": int(summary.get("failed_count") or 0),
            })
            if not summary.get("failed_count"):
                _bot_autostart_state.update({
                    "state": "completed",
                    "completed_at": datetime.now(APP_TZ).isoformat(),
                })
                log.info(
                    "Paper trading bot autostart completed: total=%s started=%s "
                    "already_running=%s",
                    summary.get("total_count", 0),
                    summary.get("started_count", 0),
                    summary.get("already_running_count", 0),
                )
                return summary

            _bot_autostart_state["last_error"] = (
                f"{summary.get('failed_count', 0)} paper trading bot(s) failed to start"
            )
            if attempt < attempts:
                log.warning(
                    "Paper trading bot autostart attempt %s/%s had %s failure(s); retrying",
                    attempt,
                    attempts,
                    summary.get("failed_count", 0),
                )
                await sleep(max(0.0, retry_delay_seconds))

        _bot_autostart_state.update({
            "state": "completed_with_errors",
            "completed_at": datetime.now(APP_TZ).isoformat(),
        })
        return summary
    except asyncio.CancelledError:
        _bot_autostart_state.update({
            "state": "cancelled" if _bot_autostart_state["enabled"] else "disabled",
            "completed_at": datetime.now(APP_TZ).isoformat(),
        })
        raise
    except Exception as exc:
        _bot_autostart_state.update({
            "state": "failed",
            "completed_at": datetime.now(APP_TZ).isoformat(),
            "last_error": str(exc)[:300],
        })
        log.exception("Paper trading bot autostart failed before completion")
        return {
            "status": "failed",
            "total_count": 0,
            "started_count": 0,
            "already_running_count": 0,
            "failed_count": 0,
            "items": [],
        }


def schedule_paper_trading_bot_autostart(
    realtime_pool,
    *,
    enabled: bool = True,
    warmup_timeout_seconds: float = 120,
    max_attempts: int = 3,
    retry_delay_seconds: float = 15,
) -> asyncio.Task | None:
    """建立單一、不阻塞 FastAPI readiness 的 Bot 自動恢復工作。"""
    global _bot_autostart_task
    if not enabled:
        if _bot_autostart_task is not None and not _bot_autostart_task.done():
            _bot_autostart_task.cancel()
        _pending_rosters.clear()
        _bot_autostart_state.update({"enabled": False, "state": "disabled"})
        return None
    if _bot_autostart_task is not None and not _bot_autostart_task.done():
        return _bot_autostart_task
    _bot_autostart_state.update({"enabled": True, "state": "scheduled"})
    _bot_autostart_task = asyncio.create_task(
        _run_paper_trading_bot_autostart(
            realtime_pool,
            warmup_timeout_seconds=warmup_timeout_seconds,
            max_attempts=max_attempts,
            retry_delay_seconds=retry_delay_seconds,
        ),
        name="paper-trading-bot-autostart",
    )
    return _bot_autostart_task


async def shutdown_paper_trading_runtime(realtime_pool=None) -> None:
    """停止背景恢復與 handler，但保留 DB 的 logical running 狀態供下次恢復。"""
    global _bot_autostart_task
    task = _bot_autostart_task
    _bot_autostart_task = None
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    _pending_rosters.clear()

    for bot_id, bot_instance in list(_active_bots.items()):
        try:
            bot_instance.stop(realtime_pool)
        except Exception:
            log.exception("Failed to detach paper trading bot %s during shutdown", bot_id)
        try:
            row = await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
            if row:
                async with asyncio.timeout(3):
                    while await _persist_bot(bot_instance, row['account_id']):
                        pass
        except Exception:
            log.warning("Paper bot %s will retry ledger persistence from its checkpoint", bot_id, exc_info=True)
    _active_bots.clear()


@router.get("/research/health")
async def get_strategy_research_health():
    """唯讀獨立模擬評估，不聚合為真實組合資產。"""
    return independent_experiment_summary([bot.get_state() for bot in _active_bots.values()])


@router.get("/research/strategies")
async def get_available_research_strategies():
    """Capability check prevents new clients silently falling back on old servers."""
    return {'strategy_types': ['tmf_regime_pullback_v1', *DAY_FORWARD_TYPES, *REPLAY_ONLY_STRATEGIES], 'cost_model_version': 'v2.0',
            'replay_only': list(REPLAY_ONLY_STRATEGIES),
            'paper_forward': list(DAY_FORWARD_TYPES),
            'mode': 'paper_research', 'auto_activation': False}


@router.get("/runtime/autostart")
async def get_paper_trading_autostart_status():
    from paper_trading import gap_recovery

    summary = get_paper_trading_bot_autostart_state()
    records = await db.list_paper_trading_bots(owner_id=DEFAULT_OWNER_ID)
    counts = {'running': 0, 'error': 0, 'waiting': 0, 'inactive': 0}
    for record in records:
        if str(record.get('mode') or 'realtime').lower() != 'realtime':
            continue
        instance = _active_bots.get(record['id'])
        recovery = gap_recovery.status(record['id']).get('phase')
        if instance is not None and instance.status.value == 'running':
            counts['running'] += 1
        elif record['id'] in _pending_rosters or recovery in ('pending', 'ready'):
            counts['waiting'] += 1
        elif recovery == 'invalid' or (instance.status.value if instance else record.get('status')) == 'error':
            counts['error'] += 1
        else:
            counts['inactive'] += 1
    return {**summary, 'current_counts': counts}


@router.post("/bots/{bot_id}/start")
async def start_paper_trading_bot(bot_id: int):
    """啟動即時模擬交易 Bot"""
    return await _start_paper_trading_bot_by_id(bot_id)


@router.post("/bots/{bot_id}/stop")
@serialized_bot_lifecycle
async def stop_paper_trading_bot(bot_id: int):
    """停止即時模擬交易 Bot"""
    if bot_id in _pending_rosters:
        await db.update_paper_trading_bot(bot_id, {
            "status": "stopped", "error_message": None,
            "stopped_at": datetime.now(APP_TZ).replace(tzinfo=None, microsecond=0),
        }, owner_id=DEFAULT_OWNER_ID)
        _pending_rosters.pop(bot_id, None)
        return {"status": "stopped", "bot_id": bot_id}
    pending_expiry=_pending_rollovers.pop(bot_id,None)
    bot_instance = _active_bots.get(bot_id)
    if not bot_instance:
        from paper_trading import gap_recovery
        if pending_expiry or gap_recovery.read(bot_id).get('phase') in ('pending','ready'):
            gap_recovery.cancel(bot_id)
            await db.update_paper_trading_bot(bot_id,{'status':'stopped'},owner_id=DEFAULT_OWNER_ID)
            return {'status':'stopped','bot_id':bot_id}
        raise HTTPException(404, "Bot is not running")

    try:
        from main import fubon_realtime_pool
        bot_instance.stop(fubon_realtime_pool)
    except (ImportError, AttributeError):
        bot_instance.stop(None)

    # 更新 DB 狀態
    from paper_trading import gap_recovery
    gap_recovery.cancel(bot_id)
    await db.update_paper_trading_bot(bot_id, {
        "status": "stopped",
        "stopped_at": bot_instance.stopped_at.isoformat() if bot_instance.stopped_at else None,
        "bar_count": bot_instance._bar_count,
    }, owner_id=DEFAULT_OWNER_ID)

    account_id = (await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID) or {}).get("account_id")
    if account_id:
        while await _persist_bot(bot_instance,account_id):
            await asyncio.sleep(0)

    state = bot_instance.get_state()
    _active_bots.pop(bot_id, None)

    return {"status": "stopped", "bot": state}


@router.get("/bots/{bot_id}/state")
async def get_paper_trading_bot_state(bot_id: int):
    """取得即時 Bot 的當前狀態"""
    bot_instance = _active_bots.get(bot_id)
    from paper_trading import gap_recovery
    recovery=gap_recovery.status(bot_id)
    if not bot_instance:
        if request := _pending_rosters.get(bot_id):
            return _waiting_state(bot_id, request)
        record = await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
        if record and record.get("status") == "error" and recovery.get("phase") not in ("pending", "ready"):
            return {"status": "error", "bot_id": bot_id, "error_message": record.get("error_message"),
                    "recovery": recovery, "recovery_policy": gap_recovery.policy()}
        return {"status": "not_running", "bot_id": bot_id,'recovery':recovery,'recovery_policy':gap_recovery.policy()}
    state = {**bot_instance.get_state(),'recovery':recovery,'recovery_policy':gap_recovery.policy()}
    record = await db.get_paper_trading_bot(bot_id, owner_id=DEFAULT_OWNER_ID)
    if record:
        await _sync_bot_runtime(record, state)
    return state


# ─── Positions / Orders / Fills ───────────────────────────────

@router.get("/positions")
async def list_paper_trading_positions(account_id: int = Query(...)):
    return {"items": await db.get_paper_trading_positions(account_id, owner_id=DEFAULT_OWNER_ID)}


@router.get("/orders")
async def list_paper_trading_orders(
    account_id: int = Query(...),
    limit: int = Query(200, ge=1, le=1000),
):
    return {"items": await db.list_paper_trading_orders(account_id, owner_id=DEFAULT_OWNER_ID, limit=limit)}


@router.get("/fills")
async def list_paper_trading_fills(
    account_id: int = Query(...),
    bot_id: int | None = Query(None),
    limit: int = Query(200, ge=1, le=1000),
):
    return {
        "items": await db.list_paper_trading_fills(
            account_id, owner_id=DEFAULT_OWNER_ID, bot_id=bot_id, limit=limit,
        )
    }


@router.get("/equity")
async def list_paper_trading_equity(
    account_id: int = Query(...),
    replay_run_id: int | None = Query(None),
    limit: int = Query(500, ge=1, le=2000),
):
    return {
        "items": await db.list_paper_trading_equity_snapshots(
            account_id, owner_id=DEFAULT_OWNER_ID,
            replay_run_id=replay_run_id, limit=limit,
        )
    }


@router.get("/risk-events")
async def list_paper_trading_risk_events(
    account_id: int = Query(...),
    limit: int = Query(100, ge=1, le=500),
):
    return {
        "items": await db.list_paper_trading_risk_events(
            account_id, owner_id=DEFAULT_OWNER_ID, limit=limit,
        )
    }


# ─── Replay ──────────────────────────────────────────────────

@router.post("/replay/run")
async def run_paper_trading_replay(payload: PaperTradingReplayPayload):
    """
    執行歷史回放模擬交易。

    需要 DB 中有 TMF 和 TXF 的 1m K 棒資料。
    """
    global _legacy_replay_running
    _ensure_replay_slot()
    _legacy_replay_running = True
    try:
        return await _run_replay(payload)
    finally:
        _legacy_replay_running = False


async def _run_replay(payload: PaperTradingReplayPayload, stage=lambda _: None):
    if payload.start_date > payload.end_date:
        raise HTTPException(400, "start_date must be before end_date")

    account = await db.get_paper_trading_account(payload.account_id, owner_id=DEFAULT_OWNER_ID)
    if not account:
        raise HTTPException(404, "Paper trading account not found")
    account = await ensure_account_margin_current(
        db,
        fubon_futopt_provider,
        account,
        owner_id=DEFAULT_OWNER_ID,
        app_tz=APP_TZ,
    )

    product_symbol = str(account.get("product_symbol") or payload.product_symbol or "TMF").strip().upper()
    direction_symbol = str(payload.direction_symbol or "TXF").strip().upper()
    replay_end_bound = intraday_end_bound(payload.end_date)

    # 從 DB 取得 K 棒資料
    tmf_bars = await db.get_ohlcv_range(
        product_symbol,
        start_date=payload.start_date,
        end_date=replay_end_bound,
        interval="1m",
    )
    tx_bars = await db.get_ohlcv_range(
        direction_symbol,
        start_date=payload.start_date,
        end_date=replay_end_bound,
        interval="1m",
    )

    # 若資料庫缺少期貨分鐘 K，先嘗試用富邦 futopt intraday candles 補齊近期資料。
    sync_period = date_range_to_futopt_period(payload.start_date, payload.end_date)
    if not tmf_bars:
        try:
            await sync_futopt_intraday_ohlc(
                fubon_futopt_provider,
                db,
                product_symbol,
                period=sync_period,
                interval="1m",
            )
            tmf_bars = await db.get_ohlcv_range(
                product_symbol,
                start_date=payload.start_date,
                end_date=replay_end_bound,
                interval="1m",
            )
        except Exception as exc:
            log.warning("paper replay futopt sync failed for %s: %s", product_symbol, exc)

    if not tx_bars:
        try:
            await sync_futopt_intraday_ohlc(
                fubon_futopt_provider,
                db,
                direction_symbol,
                period=sync_period,
                interval="1m",
            )
            tx_bars = await db.get_ohlcv_range(
                direction_symbol,
                start_date=payload.start_date,
                end_date=replay_end_bound,
                interval="1m",
            )
        except Exception as exc:
            log.warning("paper replay futopt sync failed for %s: %s", direction_symbol, exc)

    if not tmf_bars:
        raise HTTPException(400, f"No {product_symbol} 1m bar data found for the given date range")
    if not tx_bars:
        raise HTTPException(400, f"No {direction_symbol} 1m bar data found for the given date range")

    tmf_contracts = await db.get_replay_contract_rows(product_symbol, payload.start_date, replay_end_bound)
    tx_contracts = await db.get_replay_contract_rows(direction_symbol, payload.start_date, replay_end_bound)

    # 建立回放引擎
    risk_config = RiskConfig.from_dict(account.get("risk_config", {}) or {})
    risk_config.starting_equity = float(
        account.get("starting_equity")
        or payload.starting_equity
        or risk_config.starting_equity
    )
    risk_config.initial_margin_per_contract = float(
        account.get("initial_margin_per_contract")
        or payload.initial_margin_per_contract
        or risk_config.initial_margin_per_contract
    )
    strategy_config = StrategyConfig.from_dict(payload.strategy_config)
    cost_model = CostModel.for_new_run(account.get("cost_model", {}), payload.cost_model)
    product = get_product_spec(product_symbol)

    engine = ReplayEngine(
        risk_config=risk_config,
        strategy_config=strategy_config,
        cost_model=cost_model,
        product=product,
    )

    stage('computing')
    try:
        result = await replay_executor.run(engine.run_from_repository_rows,tx_bars,tmf_bars,tx_contracts,tmf_contracts)
    except WorkloadTimeoutError as exc:
        raise HTTPException(504, '回放計算逾時，請縮短日期區間。') from exc

    if result.error:
        raise HTTPException(400, result.error)

    stage('saving')
    # 儲存回放結果
    run_data = {
        "account_id": payload.account_id,
        "product_symbol": product_symbol,
        "direction_symbol": direction_symbol,
        "start_date": payload.start_date,
        "end_date": payload.end_date,
        "bar_count": result.bar_count,
        "starting_equity": risk_config.starting_equity,
        "total_fees": result.account_final.get("total_fees", 0),
        "summary": result.summary,
        "risk_config": risk_config.to_dict(),
        "strategy_config": strategy_config.to_dict(),
        "cost_model": cost_model.to_dict(),
    }
    async with db.transaction():
        saved_run = await db.save_paper_trading_replay_run(run_data, owner_id=DEFAULT_OWNER_ID)
        run_id = saved_run['id']
        await db.save_paper_trading_fills(result.fills, payload.account_id, DEFAULT_OWNER_ID)
        await db.save_paper_trading_equity_snapshots(result.equity_curve, payload.account_id,
                                                     DEFAULT_OWNER_ID, replay_run_id=run_id)
        await db.save_paper_trading_risk_events(result.risk_events, payload.account_id,
                                               DEFAULT_OWNER_ID, replay_run_id=run_id)

    return {
        "run": saved_run,
        "result": result.to_dict(),
    }


class ReplayCancelled(Exception):
    pass


def _replay_job(job_id):
    job = _replay_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, '找不到回放工作。')
    return job


def _replay_job_view(job_id, job):
    return {'job_id': job_id, **{key: job[key] for key in ('status','result','error') if key in job}}


def _ensure_replay_slot():
    if (_legacy_replay_running or any(not job['task'].done() for job in _replay_jobs.values())
            or replay_executor.metrics()['active']):
        raise HTTPException(409, '已有回放執行中，完成後可再提交。')


@router.post('/replay/jobs', status_code=202)
async def enqueue_paper_replay(payload: PaperTradingReplayPayload):
    if payload.start_date > payload.end_date:
        raise HTTPException(400, '起始日期須早於或等於結束日期。')
    _ensure_replay_slot()
    if len(_replay_jobs) >= 4:
        del _replay_jobs[next(iter(_replay_jobs))]
    job_id = uuid4().hex
    job = _replay_jobs[job_id] = {'status':'queued'}

    def advance(status):
        if job['status'] == 'cancelling':
            raise ReplayCancelled()
        job['status'] = status

    async def run():
        try:
            advance('reading')
            job['result'] = await _run_replay(payload, advance)
            job['status'] = 'completed'
        except ReplayCancelled:
            job['status'] = 'cancelled'
        except Exception as exc:
            if job['status'] == 'cancelling':
                job['status'] = 'cancelled'
                return
            job['status'] = 'failed'
            job['error'] = exc.detail if isinstance(exc, HTTPException) else '回放執行失敗，請查閱後端日誌。'
            if not isinstance(exc, HTTPException):
                log.exception('Paper replay job %s failed',job_id)

    job['task'] = asyncio.create_task(run(), name=f'paper-replay-{job_id}')
    return _replay_job_view(job_id,job)


@router.get('/replay/jobs/{job_id}')
async def get_paper_replay_job(job_id: str):
    return _replay_job_view(job_id,_replay_job(job_id))


@router.post('/replay/jobs/{job_id}/cancel')
async def cancel_paper_replay_job(job_id: str):
    job = _replay_job(job_id)
    if job['status'] == 'saving':
        raise HTTPException(409, '結果正在存檔，請等待完成。')
    if job['status'] in ('queued','reading','computing'):
        job['status'] = 'cancelling'
    return _replay_job_view(job_id,job)


async def shutdown_paper_replays():
    active = []
    for job in _replay_jobs.values():
        if not job['task'].done():
            if job['status'] != 'saving':
                job['task'].cancel()
            active.append(job['task'])
    await asyncio.gather(*active, return_exceptions=True)
    _replay_jobs.clear()
    await replay_executor.shutdown()


@router.get("/replay/runs")
async def list_paper_trading_replay_runs(
    limit: int = Query(50, ge=1, le=200),
):
    return {
        "items": await db.list_paper_trading_replay_runs(
            owner_id=DEFAULT_OWNER_ID, limit=limit,
        )
    }


@router.get("/replay/runs/{run_id}")
async def get_paper_trading_replay_run(run_id: int):
    run = await db.get_paper_trading_replay_run(run_id, owner_id=DEFAULT_OWNER_ID)
    if not run:
        raise HTTPException(404, "Replay run not found")

    # 附加 equity curve 和 risk events
    equity = await db.list_paper_trading_equity_snapshots(
        run.get("account_id", 0), owner_id=DEFAULT_OWNER_ID,
        replay_run_id=run_id, limit=2000,
    )
    run["equity_curve"] = equity
    return run
