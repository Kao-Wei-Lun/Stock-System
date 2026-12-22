from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional

from data_fetcher import normalize_ticker
from futopt_session import is_futopt_after_hours
from fubon_quote_provider import build_fubon_quote_payload
from fubon_symbols import (
    is_exact_futopt_contract,
    supports_fubon_stock_realtime_ticker,
    tw_ticker_to_fubon,
)
from fubon_provider import FubonSDKManager, classify_fubon_error
from fubon_history_pool import StockCandleBudget


log = logging.getLogger(__name__)

WATCHLIST_SOURCE = "watchlist"
WS_SOURCE = "ws"


@dataclass(slots=True)
class RealtimeAssignment:
    requested_ticker: str
    resolved_ticker: str
    market_type: str
    symbol: str
    channels: tuple[str, ...]
    account_id: int
    after_hours: bool = False


class FubonRealtimeSubscriptionPool:
    def __init__(
        self,
        primary_manager: FubonSDKManager,
        *,
        resolve_futopt_contract: Optional[Callable[[str], Awaitable[Optional[dict]]]] = None,
        store_quote: Optional[Callable[[dict], Awaitable[Any]]] = None,
        notification_ttl_seconds: float = 600.0,
        subscription_timeout_seconds: float = 2.5,
        full_quote_stale_seconds: float = 20.0,
        recovery_failure_threshold: int = 5,
        recovery_cooldown_seconds: float = 300.0,
        orphan_recovery_cooldown_seconds: float = 120.0,
        utcnow: Optional[Callable[[], datetime]] = None,
    ):
        self._primary_manager = primary_manager
        self.stock_candle_budget = getattr(primary_manager, "stock_candle_budget", None) or StockCandleBudget()
        primary_manager.stock_candle_budget = self.stock_candle_budget
        self._history_enabled_ids: set[int] | None = None
        self._resolve_futopt_contract = resolve_futopt_contract
        self._store_quote = store_quote
        self._notification_ttl_seconds = notification_ttl_seconds
        self._subscription_timeout_seconds = subscription_timeout_seconds
        self._full_quote_stale_seconds = max(1.0, float(full_quote_stale_seconds))
        self._recovery_failure_threshold = max(1, int(recovery_failure_threshold))
        self._recovery_cooldown_seconds = max(1.0, float(recovery_cooldown_seconds))
        self._orphan_recovery_cooldown_seconds = max(
            30.0,
            float(orphan_recovery_cooldown_seconds),
        )
        self._utcnow = utcnow or (lambda: datetime.now(timezone.utc))
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self._db = None
        self._managers: Dict[int, FubonSDKManager] = {}
        self._manager_bridge_handlers: Dict[int, Callable[[dict], None]] = {}
        self._message_handlers: list[Callable[[dict], None]] = []
        self._source_tickers: dict[str, set[str]] = defaultdict(set)
        self._assignments: dict[str, RealtimeAssignment] = {}
        # Multiple user-facing aliases may resolve to one physical contract. Keep
        # one SDK subscription per account/contract/channel set and reference-count it.
        self._physical_subscriptions: dict[tuple, int] = {}
        self._resolved_to_requested: dict[str, set[str]] = defaultdict(set)
        self._assignment_lock = asyncio.Lock()
        from weakref import WeakValueDictionary
        self._ticker_assignment_locks = WeakValueDictionary()
        self._futures_assignment_locks = WeakValueDictionary()
        self._account_assignment_locks = {}
        self._subscription_failures = {}
        # Key by physical target so aliases share a retry budget, while a
        # stalled stock ACK cannot delay an independent futures subscription.
        self._ack_backoff: dict[tuple, tuple[int, float, int]] = {}
        self._session_epochs = defaultdict(int)
        self._assignment_confirmed_at = {}
        self._pending_tasks: dict[str, asyncio.Task] = {}
        self._last_shortage_notifications: dict[str, float] = {}
        self._ws_diagnostics: dict[str, dict[str, Any]] = {}
        self._reconnect_tasks: dict[int, asyncio.Task] = {}
        self._recovery_notification_tasks: set[asyncio.Task] = set()
        self._account_reconnect_locks: dict[int, asyncio.Lock] = {}
        self._account_recovery: dict[int, dict[str, Any]] = {}
        self._orphan_recovery_last_attempt: dict[tuple[int, str], float] = {}
        self._reload_lock = asyncio.Lock()
        self._warmup_task: asyncio.Task | None = None
        self._warmup_state = "idle"
        self._warmup_started_at: str | None = None
        self._warmup_completed_at: str | None = None
        self._warmup_error: str | None = None

    @property
    def connected(self) -> bool:
        return any(manager.connected for manager in self._managers.values())

    @property
    def active_account_ids(self) -> tuple[int, ...]:
        return tuple(sorted(self._managers.keys()))

    def get_stock_history_managers(self) -> dict[int, FubonSDKManager]:
        """Existing sessions only; never log in merely to serve a history read."""
        return {
            key: manager for key, manager in self._managers.items()
            if manager.connected
            and (self._history_enabled_ids is None or key in self._history_enabled_ids)
        }

    def register_message_handler(self, handler: Callable[[dict], None]) -> None:
        if handler in self._message_handlers:
            return
        self._message_handlers.append(handler)

    def unregister_message_handler(self, handler: Callable[[dict], None]) -> None:
        self._message_handlers = [item for item in self._message_handlers if item is not handler]

    def configure_store_quote(self, handler: Optional[Callable[[dict], Awaitable[Any]]]) -> None:
        self._store_quote = handler

    def get_futures_manager(self) -> FubonSDKManager | None:
        """Return a connected manager whose login includes a futures-capable account."""
        candidates = [
            manager
            for manager in self._managers.values()
            if manager.connected
            and (
                not hasattr(manager, "supports_account_capability")
                or manager.supports_account_capability("futures")
            )
        ]
        if self._primary_manager in candidates:
            return self._primary_manager
        return candidates[0] if candidates else None

    def _record_recovery_success(self, account_id: int) -> None:
        recovery = self._account_recovery.setdefault(int(account_id), {})
        recovery.update(
            {
                "state": "ready",
                "attempt": 0,
                "consecutive_failures": 0,
                "next_retry_at": None,
                "next_retry_monotonic": 0.0,
                "error_category": None,
                "last_error": None,
                "last_success_at": self._utcnow().isoformat(),
                "circuit_state": "closed",
                "cooldown_until": None,
            }
        )

    def _record_recovery_failure(
        self,
        account_id: int,
        category: str | None,
        message: Any,
    ) -> dict[str, Any]:
        normalized_category = str(category or "unknown")
        recovery = self._account_recovery.setdefault(int(account_id), {})
        attempt = int(recovery.get("attempt") or 0) + 1
        now = self._utcnow()
        recovery.update(
            {
                "state": "configuration_error" if normalized_category == "configuration_error" else "backoff",
                "attempt": attempt,
                "consecutive_failures": attempt,
                "error_category": normalized_category,
                "last_error": str(message or "reconnect failed")[:300],
                "last_failure_at": now.isoformat(),
            }
        )
        if normalized_category == "configuration_error":
            recovery["next_retry_monotonic"] = 0.0
            recovery["next_retry_at"] = None
            recovery["circuit_state"] = "blocked"
            recovery["cooldown_until"] = None
            return recovery

        circuit_open = attempt >= self._recovery_failure_threshold
        delay = (
            self._recovery_cooldown_seconds
            if circuit_open
            else min(60.0, 2.0 ** min(attempt, 6))
        )
        delay += random.uniform(0.0, min(1.0, delay * 0.2))
        recovery["next_retry_monotonic"] = time.monotonic() + delay
        recovery["next_retry_at"] = datetime.fromtimestamp(
            now.timestamp() + delay,
            tz=timezone.utc,
        ).isoformat()
        recovery["state"] = "cooldown" if circuit_open else "backoff"
        recovery["circuit_state"] = "open" if circuit_open else "closed"
        recovery["cooldown_until"] = recovery["next_retry_at"] if circuit_open else None
        return recovery

    def get_warmup_status(self) -> dict[str, Any]:
        configured_count = len(self._managers)
        connected_count = sum(1 for manager in self._managers.values() if manager.connected)
        return {
            "state": self._warmup_state,
            "started_at": self._warmup_started_at,
            "completed_at": self._warmup_completed_at,
            "error": self._warmup_error,
            "configured_account_count": configured_count,
            "connected_account_count": connected_count,
            "connected": connected_count > 0,
            "complete": self._warmup_state in {"ready", "failed", "cancelled", "stopped"},
        }

    def start_background_warmup(self, db) -> asyncio.Task:
        """Start provider initialization without blocking FastAPI readiness."""
        self._event_loop = asyncio.get_running_loop()
        self._db = db
        task = self._warmup_task
        if task is not None and not task.done():
            return task
        self._warmup_state = "scheduled"
        self._warmup_started_at = None
        self._warmup_completed_at = None
        self._warmup_error = None
        self._warmup_task = asyncio.create_task(
            self._run_background_warmup(db),
            name="fubon-provider-warmup",
        )
        return self._warmup_task

    async def _run_background_warmup(self, db) -> bool:
        self._warmup_state = "running"
        self._warmup_started_at = self._utcnow().isoformat()
        try:
            connected = await self.init_from_db(db)
            await self.sync_watchlist_from_db(db)
        except asyncio.CancelledError:
            self._warmup_state = "cancelled"
            self._warmup_completed_at = self._utcnow().isoformat()
            raise
        except Exception as exc:
            self._warmup_state = "failed"
            self._warmup_error = str(exc)[:300]
            self._warmup_completed_at = self._utcnow().isoformat()
            log.exception(
                "Fubon provider warmup failed category=%s message=%s",
                classify_fubon_error(exc),
                exc,
            )
            return False
        self._warmup_state = "ready"
        self._warmup_completed_at = self._utcnow().isoformat()
        return bool(connected)

    async def wait_for_warmup(self, timeout: float | None = None) -> bool:
        task = self._warmup_task
        if task is None:
            return bool(self.connected)
        try:
            if timeout is None:
                return bool(await asyncio.shield(task))
            return bool(await asyncio.wait_for(asyncio.shield(task), timeout=max(0.0, float(timeout))))
        except asyncio.TimeoutError:
            return False
        except asyncio.CancelledError:
            if task.cancelled():
                return False
            raise

    async def init_from_db(self, db) -> bool:
        self._db = db
        return await self.reload_from_db(db)

    async def reload_from_db(self, db=None) -> bool:
        self._event_loop = asyncio.get_running_loop()
        async with self._reload_lock:
            return await self._reload_from_db_locked(db)

    async def _reload_from_db_locked(self, db=None) -> bool:
        from repositories.fubon_accounts import FubonAccountRepository

        self._db = db or self._db
        if self._db is None:
            return False

        repo = FubonAccountRepository(self._db)
        accounts = await repo.list_enabled_accounts_with_secrets()
        accounts_by_id = {int(account["id"]): account for account in accounts if account.get("id") is not None}
        desired_ids = set(accounts_by_id.keys())
        # Exclude disabled/deleted accounts before warmup awaits another login.
        self._history_enabled_ids = desired_ids

        primary_account = next((account for account in accounts if account.get("is_active")), None)
        if primary_account is None and accounts:
            primary_account = accounts[0]
        primary_id = int(primary_account["id"]) if primary_account and primary_account.get("id") is not None else None

        if primary_account and primary_id is not None:
            self._managers[primary_id] = self._primary_manager
            self._primary_manager.stock_candle_budget = self.stock_candle_budget
            self._attach_bridge_handler(primary_id, self._primary_manager)
            try:
                initialized = await self._primary_manager._init_with_account(primary_account, repo)
                if initialized:
                    self._record_recovery_success(primary_id)
                else:
                    self._record_recovery_failure(
                        primary_id,
                        getattr(self._primary_manager, "last_init_error_category", None),
                        getattr(self._primary_manager, "last_init_error", None),
                    )
            except Exception as exc:
                category = classify_fubon_error(exc)
                self._record_recovery_failure(primary_id, category, exc)
                log.warning(
                    "Fubon primary connection warmup failed category=%s message=%s",
                    category,
                    exc,
                )

        removed_ids = [account_id for account_id in list(self._managers.keys()) if account_id not in desired_ids]
        for account_id in removed_ids:
            manager = self._managers.pop(account_id, None)
            handler = self._manager_bridge_handlers.pop(account_id, None)
            if manager and handler:
                manager.unregister_message_handler(handler)
            if manager and hasattr(manager, "set_ws_recovery_handler"):
                manager.set_ws_recovery_handler(None)
            if manager and (manager is not self._primary_manager or account_id not in desired_ids):
                manager.shutdown()

        for account in accounts:
            account_id = int(account["id"])
            if primary_id is not None and account_id == primary_id:
                continue
            manager = self._managers.get(account_id)
            if manager is None:
                manager = FubonSDKManager()
                self._managers[account_id] = manager
                self._attach_bridge_handler(account_id, manager)
            manager.stock_candle_budget = self.stock_candle_budget
            try:
                initialized = await manager._init_with_account(account, repo)
                if initialized:
                    self._record_recovery_success(account_id)
                else:
                    self._record_recovery_failure(
                        account_id,
                        getattr(manager, "last_init_error_category", None),
                        getattr(manager, "last_init_error", None),
                    )
            except Exception as exc:
                category = classify_fubon_error(exc)
                self._record_recovery_failure(account_id, category, exc)
                log.warning(
                    "Fubon secondary connection warmup failed category=%s message=%s",
                    category,
                    exc,
                )

        await self._rebalance_assignments()
        return self.connected

    async def shutdown_async(self, *, shutdown_primary: bool = False) -> None:
        notification_tasks = [
            task for task in self._recovery_notification_tasks if not task.done()
        ]
        for notification_task in notification_tasks:
            notification_task.cancel()
        if notification_tasks:
            await asyncio.gather(*notification_tasks, return_exceptions=True)
        self._recovery_notification_tasks.clear()
        reconnect_tasks = [task for task in self._reconnect_tasks.values() if not task.done()]
        for reconnect_task in reconnect_tasks:
            reconnect_task.cancel()
        if reconnect_tasks:
            await asyncio.gather(*reconnect_tasks, return_exceptions=True)
        self._reconnect_tasks.clear()
        task = self._warmup_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self.shutdown(shutdown_primary=shutdown_primary)
        self._warmup_state = "stopped"
        self._warmup_completed_at = self._utcnow().isoformat()

    def shutdown(self, *, shutdown_primary: bool = False) -> None:
        for account_id in self._managers:self._session_epochs[account_id] += 1
        for task in list(self._pending_tasks.values()):
            if not task.done():
                task.cancel()
        self._pending_tasks.clear()

        for account_id, manager in list(self._managers.items()):
            handler = self._manager_bridge_handlers.pop(account_id, None)
            if handler:
                manager.unregister_message_handler(handler)
            if hasattr(manager, "set_ws_recovery_handler"):
                manager.set_ws_recovery_handler(None)
            if manager is self._primary_manager and not shutdown_primary:
                continue
            manager.shutdown()
        if shutdown_primary:
            self._managers.clear()
        else:
            self._managers = {
                account_id: manager for account_id, manager in self._managers.items() if manager is self._primary_manager
            }
        self._assignments.clear()
        self._assignment_confirmed_at.clear()
        self._physical_subscriptions.clear()
        self._resolved_to_requested.clear()
        self._source_tickers.clear()
        self._ws_diagnostics.clear()

    async def sync_watchlist_from_db(self, db=None) -> None:
        database = db or self._db
        if database is None:
            return
        try:
            groups = await database.get_watchlist_groups()
        except Exception as exc:
            log.warning("Realtime watchlist sync skipped: %s", exc)
            return
        tickers = []
        for group in groups:
            for item in group.get("items", []):
                ticker = normalize_ticker(item.get("ticker"))
                if ticker:
                    tickers.append(ticker)
        await self.set_source_tickers(WATCHLIST_SOURCE, tickers, wait_for_assignments=False)

    async def set_source_tickers(
        self,
        source: str,
        tickers: list[str] | set[str] | tuple[str, ...],
        *,
        wait_for_assignments: bool = True,
    ) -> None:
        normalized_source = str(source or "").strip().lower() or WATCHLIST_SOURCE
        desired = {normalize_ticker(ticker) for ticker in tickers if normalize_ticker(ticker)}
        current = set(self._source_tickers.get(normalized_source, set()))
        self._source_tickers[normalized_source] = desired

        removed = current - desired
        added = desired - current

        for ticker in sorted(removed):
            if wait_for_assignments:
                await self._refresh_ticker_assignment(ticker)
            else:
                self._schedule_task(ticker, self._refresh_ticker_assignment(ticker))
        for ticker in sorted(added):
            if wait_for_assignments:
                await self._ensure_assignment(ticker)
            else:
                self._schedule_task(ticker, self._ensure_assignment(ticker))

    async def ensure_source_tickers(
        self,
        source: str,
        tickers: list[str] | set[str] | tuple[str, ...],
    ) -> dict[str, Any]:
        """Register a source and synchronously verify all of its assignments.

        Session-bound consumers such as the futures candle recorder must know
        whether subscriptions actually exist before reporting themselves ready.
        Calling this method also retries tickers that were already registered
        but lost their assignment during an SDK/websocket rebuild.
        """
        normalized_source = str(source or "").strip().lower() or WATCHLIST_SOURCE
        desired = {normalize_ticker(ticker) for ticker in tickers if normalize_ticker(ticker)}
        await self.set_source_tickers(
            normalized_source,
            desired,
            wait_for_assignments=True,
        )
        for ticker in sorted(desired):
            if ticker not in self._assignments:
                await self._ensure_assignment(ticker)
        return self.get_source_assignment_status(normalized_source, desired)

    def get_source_assignment_status(
        self,
        source: str,
        tickers: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        normalized_source = str(source or "").strip().lower() or WATCHLIST_SOURCE
        desired = (
            {normalize_ticker(ticker) for ticker in tickers if normalize_ticker(ticker)}
            if tickers is not None
            else set(self._source_tickers.get(normalized_source, set()))
        )
        assigned = sorted(ticker for ticker in desired if ticker in self._assignments)
        healthy = sorted(
            ticker
            for ticker in assigned
            if self._assignment_channel_is_healthy(self._assignments[ticker])
        )
        received=[];fresh=[]
        candle_tickers = []
        fresh_candle_tickers = []
        for ticker in healthy:
            assignment=self._assignments[ticker]
            if "candles" in assignment.channels:
                candle_tickers.append(ticker)
            confirmed=self._assignment_confirmed_at.get(ticker)
            channels=(self._ws_diagnostics.get(ticker) or {}).get('channels',{})
            for channel, item in channels.items():
                stamp=item.get('last_seen_at')
                # Old-session messages or another account's alias are not
                # evidence of delivery for the current confirmed subscription.
                if not confirmed or not stamp or stamp<confirmed or item.get('account_id')!=assignment.account_id:continue
                if item.get('source_ticker')!=assignment.resolved_ticker:continue
                received.append(ticker)
                if self._channel_fresh(channel, item, self._utcnow()):
                    fresh.append(ticker)
                    if channel == "candles" and "candles" in assignment.channels:
                        fresh_candle_tickers.append(ticker)
        return {
            "source": normalized_source,
            "desired_tickers": sorted(desired),
            "assigned_tickers": assigned,
            "healthy_tickers": healthy,
            "confirmed_tickers":healthy,
            "received_tickers":sorted(set(received)),
            "fresh_tickers":sorted(set(fresh)),
            "awaiting_data_tickers":sorted(set(healthy)-set(received)),
            "data_ready":bool(desired) and len(set(fresh))==len(desired),
            "candle_channel_tickers": candle_tickers,
            "fresh_candle_tickers": fresh_candle_tickers,
            "freshness_seconds":self._full_quote_stale_seconds,
            "data_notice":"訂閱確認與實際訊息分開；沒有新訊息可能是疏量成交，不單憑此反覆重連。收到訊息不代表區間側別完整。",
            "missing_tickers": sorted(desired - set(assigned)),
            "failure_details": {t:self._subscription_failures[t] for t in desired if t in self._subscription_failures},
            "unhealthy_tickers": sorted(set(assigned) - set(healthy)),
            "ready": bool(desired) and len(healthy) == len(desired),
        }

    def track_ticker(self, ticker: str, *, source: str = WS_SOURCE) -> None:
        normalized = normalize_ticker(ticker)
        if not normalized:
            return
        normalized_source = str(source or "").strip().lower() or WS_SOURCE
        if normalized in self._source_tickers[normalized_source]:
            return
        self._source_tickers[normalized_source].add(normalized)
        self._schedule_task(normalized, self._ensure_assignment(normalized))

    def untrack_ticker(self, ticker: str, *, source: str = WS_SOURCE) -> None:
        normalized = normalize_ticker(ticker)
        if not normalized:
            return
        normalized_source = str(source or "").strip().lower() or WS_SOURCE
        self._source_tickers.get(normalized_source, set()).discard(normalized)
        self._schedule_task(normalized, self._refresh_ticker_assignment(normalized))

    def matches_stock_assignment(self, ticker: str, account_id: int, channel: str) -> bool:
        """Only the current stock assignment may update a per-symbol stream."""
        assignment = self._assignments.get(ticker)
        return bool(
            assignment
            and assignment.market_type == "stock"
            and assignment.account_id == account_id
            and channel in assignment.channels
        )

    def resolve_broadcast_tickers(self, ticker: str) -> tuple[str, ...]:
        normalized = normalize_ticker(ticker)
        requested = set(self._resolved_to_requested.get(normalized, set()))
        requested.add(normalized)
        return tuple(sorted(requested))

    def record_ws_message(
        self,
        ticker: str,
        channel: str,
        *,
        market_type: str | None = None,
        account_id: int | None = None,
        target_tickers: tuple[str, ...] | list[str] | set[str] = (),
        source_at: str | None = None,
        dispatch_lag_seconds: float | None = None,
    ) -> None:
        normalized = normalize_ticker(ticker)
        normalized_channel = str(channel or "").strip().lower()
        if not normalized or not normalized_channel:
            return

        processed = self._utcnow()
        now = processed.isoformat()
        source_lag = None
        if source_at:
            try:
                source_lag = (processed - datetime.fromisoformat(source_at)).total_seconds()
            except (TypeError, ValueError):
                pass
        keys = {normalized}
        for item in target_tickers:
            target = normalize_ticker(item)
            if target:
                keys.add(target)

        for key in keys:
            diagnostic = self._ws_diagnostics.setdefault(
                key,
                {
                    "ticker": key,
                    "last_seen_at": None,
                    "last_channel": None,
                    "channels": {},
                },
            )
            channel_state = diagnostic["channels"].setdefault(
                normalized_channel,
                {
                    "count": 0,
                    "last_seen_at": None,
                    "market_type": None,
                    "account_id": None,
                    "source_ticker": None,
                },
            )
            channel_state["count"] += 1
            channel_state["last_seen_at"] = now
            channel_state["market_type"] = market_type
            channel_state["account_id"] = account_id
            channel_state["source_ticker"] = normalized
            channel_state["source_at"] = source_at
            channel_state["dispatch_lag_seconds"] = dispatch_lag_seconds
            channel_state["source_to_receipt_seconds"] = (
                source_lag - (dispatch_lag_seconds or 0) if source_lag is not None else None
            )
            diagnostic["last_seen_at"] = now
            diagnostic["last_channel"] = normalized_channel

    def _channel_fresh(self, channel, state, now) -> bool:
        age = self._age_seconds(state.get("last_seen_at"), now)
        if age is None or age > self._full_quote_stale_seconds:
            return False
        dispatch = state.get("dispatch_lag_seconds")
        receipt = state.get("source_to_receipt_seconds")
        if receipt is None:
            # Legacy callers supplied receipt time only. Current live feeds
            # always pass a queue delay, even if the source stamp is invalid.
            return dispatch is None and not state.get("source_at")
        # One-minute candles are stamped at the START of the minute. A
        # revision can be current for that bar but must itself be recent.
        span = 60 if channel == "candles" else 0
        return -1 <= receipt and receipt + (dispatch or 0) + age <= span + self._full_quote_stale_seconds

    def get_ws_diagnostics(self) -> dict[str, dict[str, Any]]:
        now = self._utcnow()
        result: dict[str, dict[str, Any]] = {}
        for ticker, payload in sorted(self._ws_diagnostics.items()):
            channels: dict[str, dict[str, Any]] = {}
            for channel, channel_payload in sorted(payload.get("channels", {}).items()):
                age_seconds = self._age_seconds(channel_payload.get("last_seen_at"), now)
                channels[channel] = {
                    **channel_payload,
                    "age_seconds": age_seconds,
                    "is_fresh": self._channel_fresh(channel, channel_payload, now),
                }
            last_seen_age_seconds = self._age_seconds(payload.get("last_seen_at"), now)
            result[ticker] = {
                **payload,
                "age_seconds": last_seen_age_seconds,
                "is_fresh": any(item["is_fresh"] for item in channels.values()),
                "channels": channels,
            }
        return result

    @staticmethod
    def _age_seconds(value: Any, now: datetime) -> float | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, (now - parsed.astimezone(timezone.utc)).total_seconds())

    def _has_fresh_quote_channel(self, ticker: str) -> bool:
        diagnostic = self._ws_diagnostics.get(normalize_ticker(ticker)) or {}
        quote_state = (diagnostic.get("channels") or {}).get("quote") or {}
        return self._channel_fresh("quote", quote_state, self._utcnow())

    def supports_full_ws_quotes_for_ticker(self, ticker: str) -> bool:
        assignment = self._assignments.get(normalize_ticker(ticker))
        if not assignment:
            return False
        manager = self._managers.get(assignment.account_id)
        return bool(
            manager
            and manager.connected
            and manager.ws_mode == "Normal"
            and self._has_fresh_quote_channel(ticker)
        )

    def get_account_runtime_statuses(self) -> dict[int, dict[str, Any]]:
        assigned_by_account: dict[int, list[RealtimeAssignment]] = defaultdict(list)
        for assignment in self._assignments.values():
            assigned_by_account[assignment.account_id].append(assignment)

        result: dict[int, dict[str, Any]] = {}
        for account_id, manager in self._managers.items():
            assignments = sorted(
                assigned_by_account.get(account_id, []),
                key=lambda item: (item.requested_ticker, item.resolved_ticker),
            )
            recovery = self._account_recovery.get(account_id, {})
            capabilities = (
                list(manager.account_capabilities)
                if hasattr(manager, "account_capabilities")
                else ["unknown"]
            )
            result[account_id] = {
                "connection_status": (
                    "connected"
                    if manager.connected
                    else ("error" if recovery.get("error_category") else "disconnected")
                ),
                "realtime_assigned_count": len(assignments),
                "realtime_physical_subscription_count": sum(
                    1
                    for key, reference_count in self._physical_subscriptions.items()
                    if key[0] == account_id and reference_count > 0
                ),
                "realtime_assigned_tickers": [item.requested_ticker for item in assignments],
                "realtime_resolved_tickers": sorted({item.resolved_ticker for item in assignments}),
                "realtime_afterhours_tickers": [
                    item.requested_ticker
                    for item in assignments
                    if item.market_type == "futopt" and item.after_hours
                ],
                "realtime_ws_mode": manager.ws_mode,
                "realtime_connected": bool(manager.connected),
                "account_capabilities": capabilities,
                "recovery_state": recovery.get("state", "ready" if manager.connected else "disconnected"),
                "recovery_attempt": int(recovery.get("attempt", 0)),
                "recovery_consecutive_failures": int(
                    recovery.get("consecutive_failures", recovery.get("attempt", 0))
                ),
                "recovery_next_retry_at": recovery.get("next_retry_at"),
                "recovery_error_category": recovery.get("error_category"),
                "recovery_last_error": recovery.get("last_error"),
                "recovery_circuit_state": recovery.get("circuit_state", "closed"),
                "recovery_cooldown_until": recovery.get("cooldown_until"),
                "recovery_last_request_at": recovery.get("last_request_at"),
                "recovery_last_request_market": recovery.get("last_request_market"),
                "recovery_last_request_source": recovery.get("last_request_source"),
                "recovery_last_success_at": recovery.get("last_success_at"),
                "realtime_reconnect": manager.get_reconnect_status()
                if hasattr(manager, "get_reconnect_status")
                else {},
            }
        return result

    async def reconnect_account(
        self,
        account_id: int,
        market_type: str | None = None,
        *,
        manual: bool = True,
    ) -> dict[str, Any]:
        """Recover one configured account with per-account single-flight semantics."""
        self._event_loop = asyncio.get_running_loop()
        normalized_market = str(market_type or "").strip().lower() or None
        if normalized_market not in {None, "stock", "futopt"}:
            raise ValueError("market_type must be stock or futopt")

        account_id = int(account_id)
        recovery = self._account_recovery.setdefault(account_id, {})
        if manual:
            recovery.update(
                {
                    "state": "connecting",
                    "attempt": 0,
                    "consecutive_failures": 0,
                    "next_retry_at": None,
                    "next_retry_monotonic": 0.0,
                    "error_category": None,
                    "last_error": None,
                    "circuit_state": "closed",
                    "cooldown_until": None,
                    "last_request_at": self._utcnow().isoformat(),
                    "last_request_market": normalized_market or "all",
                    "last_request_source": "manual",
                }
            )
        else:
            if recovery.get("error_category") == "configuration_error":
                return {
                    "success": False,
                    "account_id": account_id,
                    "deferred": True,
                    "error_category": "configuration_error",
                    "message": "automatic reconnect stopped until account settings are corrected",
                }
            if time.monotonic() < float(recovery.get("next_retry_monotonic") or 0.0):
                return {
                    "success": False,
                    "account_id": account_id,
                    "deferred": True,
                    "error_category": recovery.get("error_category"),
                    "next_retry_at": recovery.get("next_retry_at"),
                    "message": "automatic reconnect is in backoff",
                }

        # A full SDK rebuild restores both stock and futopt channels, therefore
        # all channel failures for one account share a single recovery task.
        key = account_id
        existing = self._reconnect_tasks.get(key)
        if existing is not None and not existing.done():
            return await asyncio.shield(existing)

        task = asyncio.create_task(
            self._run_account_reconnect_serialized(account_id, normalized_market),
            name=f"fubon-reconnect:{account_id}:all",
        )
        self._reconnect_tasks[key] = task
        try:
            result = await asyncio.shield(task)
        finally:
            if self._reconnect_tasks.get(key) is task:
                self._reconnect_tasks.pop(key, None)

        if result.get("success"):
            self._record_recovery_success(account_id)
            return result

        category = str(result.get("error_category") or "unknown")
        recovery = self._record_recovery_failure(
            account_id,
            category,
            result.get("message"),
        )
        return {**result, "error_category": category, "next_retry_at": recovery.get("next_retry_at")}

    async def _run_account_reconnect_serialized(
        self,
        account_id: int,
        normalized_market: str | None,
    ) -> dict[str, Any]:
        lock = self._account_reconnect_locks.setdefault(account_id, asyncio.Lock())
        async with lock:
            # Account recovery and configuration reload both replace manager
            # instances and SDK sessions. Serializing them prevents a watchdog
            # tick from rebuilding a manager that is still being initialized by
            # startup warmup or an explicit settings reload.
            async with self._reload_lock:
                return await self._reconnect_account_once(account_id, normalized_market)

    async def _reconnect_account_once(
        self,
        account_id: int,
        normalized_market: str | None,
    ) -> dict[str, Any]:
        """Execute one account recovery attempt; caller owns retry policy."""
        from repositories.fubon_accounts import FubonAccountRepository

        if self._db is None:
            return {"success": False, "account_id": account_id, "message": "database is not configured"}

        try:
            manager = self._managers.get(int(account_id))
            repo = FubonAccountRepository(self._db)
            account = await repo.get_account_with_secrets(int(account_id))
            if not account:
                return {"success": False, "account_id": int(account_id), "message": "account not found"}
            if not account.get("is_enabled"):
                return {"success": False, "account_id": int(account_id), "message": "account is disabled"}

            if manager is None:
                manager = self._primary_manager if account.get("is_active") else FubonSDKManager()
                self._managers[int(account_id)] = manager

            account_lock = self._account_assignment_locks.setdefault(account_id, asyncio.Lock())
            async with account_lock:
                bridge = self._manager_bridge_handlers.pop(account_id, None)
                if bridge:
                    manager.unregister_message_handler(bridge)
                if hasattr(manager, "set_ws_recovery_handler"):
                    manager.set_ws_recovery_handler(None)
                self._session_epochs[account_id] += 1
                async with self._assignment_lock:
                    affected_tickers = {
                        ticker for ticker, assignment in self._assignments.items()
                        if assignment.account_id == account_id
                    }
                    for ticker in affected_tickers:
                        self._remove_assignment_locked(ticker, unsubscribe=False)
                close = getattr(manager, "shutdown_async", None)
                if callable(close):
                    await close()
                else:
                    manager.shutdown()

                success = await manager._init_with_account(account, repo)
                self._attach_bridge_handler(account_id, manager)

            # A lost socket invalidates this account's subscriptions only.
            # Rebuilding all subscriptions also interrupts healthy accounts.
            desired = set().union(*self._source_tickers.values())
            for ticker in sorted(desired.difference(self._assignments)):
                await self._ensure_assignment(ticker)
            missing_tickers = sorted(
                ticker for ticker in affected_tickers
                if self._has_any_source(ticker) and ticker not in self._assignments
            )
            if success and missing_tickers:
                return {
                    "success": False,
                    "account_id": int(account_id),
                    "market_type": "all",
                    "requested_market_type": normalized_market,
                    "error_category": "transient",
                    "message": (
                        "account session rebuilt but realtime subscriptions "
                        f"were not restored ({len(missing_tickers)} missing)"
                    ),
                }
            return {
                "success": bool(success),
                "account_id": int(account_id),
                "market_type": "all",
                "requested_market_type": normalized_market,
                "error_category": (
                    getattr(manager, "last_init_error_category", None)
                    if not success
                    else None
                ),
                "message": "account reconnected" if success else "account reconnect failed",
            }
        except Exception as exc:
            log.warning(
                "Fubon isolated reconnect failed category=%s message=%s",
                classify_fubon_error(exc),
                exc,
            )
            return {
                "success": False,
                "account_id": int(account_id),
                "market_type": normalized_market or "all",
                "error_category": classify_fubon_error(exc),
                "message": str(exc)[:300],
            }

    async def refresh_session_assignments(self) -> None:
        """Refresh active futures/options streams for session and contract rollover."""
        if self._warmup_state in {"scheduled", "running"}:
            # The listener starts independently from provider warmup so the API
            # can become available quickly. Do not treat partially initialized
            # managers as failed accounts during that overlap.
            return

        disconnected_ids = [
            account_id for account_id, manager in list(self._managers.items()) if not manager.connected
        ]
        for account_id in disconnected_ids:
            log.warning("Fubon connection is disconnected; attempting isolated recovery")
            try:
                await self.reconnect_account(account_id, manual=False)
            except Exception as exc:
                log.warning(
                    "Fubon isolated recovery failed category=%s message=%s",
                    classify_fubon_error(exc),
                    exc,
                )

        futopt_tickers = [
            ticker
            for ticker, assignment in list(self._assignments.items())
            if assignment.market_type == "futopt"
            and self._has_any_source(ticker)
        ]
        # Dynamic aliases must be resolved again even when the day/night flag has
        # not changed.  On expiry day the nearest tradable contract can roll from
        # H6 to I6 while the process remains online.
        for ticker in futopt_tickers:
            await self._ensure_assignment(ticker)
        await self.recover_stalled_ws_channels()

    def get_unhealthy_subscription_channels(self) -> list[dict[str, Any]]:
        """Return only disconnected channels that currently carry desired subscriptions."""
        unhealthy: list[dict[str, Any]] = []
        for account_id, manager in list(self._managers.items()):
            if not manager.connected:
                continue
            get_status = getattr(manager, "get_reconnect_status", None)
            if not callable(get_status):
                continue
            reconnect_status = get_status() or {}
            for market_type in ("stock", "futopt"):
                channel = reconnect_status.get(market_type) or {}
                desired_count = max(0, int(channel.get("desired_subscription_count") or 0))
                state = str(channel.get("state") or "disconnected").strip().lower()
                if desired_count <= 0 or state == "connected":
                    continue
                unhealthy.append(
                    {
                        "account_id": int(account_id),
                        "market_type": market_type,
                        "state": state,
                        "pending": bool(channel.get("pending")),
                        "desired_subscription_count": desired_count,
                        "last_error_category": channel.get("last_error_category"),
                    }
                )
        return unhealthy

    async def recover_stalled_ws_channels(self) -> list[dict[str, Any]]:
        """Restart unhealthy channels and restore desired tickers with no assignment."""
        results: list[dict[str, Any]] = []
        for channel in self.get_unhealthy_subscription_channels():
            if channel["pending"]:
                continue
            account_id = int(channel["account_id"])
            market_type = str(channel["market_type"])
            log.warning(
                "Fubon %s channel stalled with %s desired subscriptions; "
                "attempting isolated recovery",
                market_type,
                channel["desired_subscription_count"],
            )
            try:
                result = await self.reconnect_account(
                    account_id,
                    market_type=market_type,
                    manual=False,
                )
            except Exception as exc:
                log.warning(
                    "Fubon %s channel watchdog recovery failed category=%s message=%s",
                    market_type,
                    classify_fubon_error(exc),
                    exc,
                )
                result = {
                    "success": False,
                    "account_id": account_id,
                    "market_type": market_type,
                    "error_category": classify_fubon_error(exc),
                }
            results.append(result)
        results.extend(await self._recover_missing_assignments())
        return results

    async def _recover_missing_assignments(self) -> list[dict[str, Any]]:
        desired = set()
        for items in self._source_tickers.values():
            desired.update(items)
        missing = sorted(ticker for ticker in desired if ticker not in self._assignments)
        if not missing:
            return []

        # First try a normal assignment. This is enough when a healthy channel
        # still has capacity and avoids rebuilding an SDK session unnecessarily.
        for ticker in missing:
            await self._ensure_assignment(ticker)
        missing = sorted(ticker for ticker in desired
                         if self._has_any_source(ticker) and ticker not in self._assignments)
        if not missing:
            return [
                {
                    "success": True,
                    "reason": "missing_assignments_restored",
                    "restored_tickers": sorted(desired),
                }
            ]

        missing_by_market: dict[str, list[str]] = defaultdict(list)
        for ticker in missing:
            target = await self._resolve_target(ticker)
            if target:
                missing_by_market[str(target["market_type"])].append(ticker)

        results: list[dict[str, Any]] = []
        for market_type, tickers in sorted(missing_by_market.items()):
            candidate = self._select_orphan_recovery_manager(market_type)
            if candidate is None:
                results.append(
                    {
                        "success": False,
                        "reason": "missing_assignments_no_recovery_account",
                        "market_type": market_type,
                        "missing_tickers": sorted(tickers),
                    }
                )
                continue

            account_id, _manager = candidate
            self._orphan_recovery_last_attempt[(account_id, market_type)] = time.monotonic()
            log.warning(
                "Fubon %s has %s desired tickers without realtime assignments; "
                "rebuilding account %s",
                market_type,
                len(tickers),
                account_id,
            )
            try:
                reconnect_result = await self.reconnect_account(
                    account_id,
                    market_type=market_type,
                    manual=False,
                )
            except Exception as exc:
                reconnect_result = {
                    "success": False,
                    "account_id": account_id,
                    "market_type": market_type,
                    "error_category": classify_fubon_error(exc),
                    "message": str(exc)[:300],
                }

            for ticker in tickers:
                if ticker not in self._assignments:
                    await self._ensure_assignment(ticker)
            remaining = sorted(ticker for ticker in tickers if ticker not in self._assignments)
            results.append(
                {
                    **reconnect_result,
                    "success": bool(reconnect_result.get("success")) and not remaining,
                    "reason": "missing_assignments_recovery",
                    "restored_tickers": sorted(set(tickers) - set(remaining)),
                    "missing_tickers": remaining,
                }
            )
        return results

    def _select_orphan_recovery_manager(
        self,
        market_type: str,
    ) -> tuple[int, FubonSDKManager] | None:
        candidates: list[tuple[int, FubonSDKManager, int]] = []
        for account_id, manager in self._managers.items():
            if not manager or not manager.connected:
                continue
            channel = self._manager_channel_status(manager, market_type)
            if bool(channel.get("pending")):
                continue
            recovery = self._account_recovery.get(int(account_id), {})
            if time.monotonic() < float(recovery.get("next_retry_monotonic") or 0.0):
                continue
            last_orphan_attempt = self._orphan_recovery_last_attempt.get(
                (int(account_id), market_type),
                0.0,
            )
            if (
                time.monotonic() - last_orphan_attempt
                < self._orphan_recovery_cooldown_seconds
            ):
                continue
            if not channel:
                continue
            state = str(channel.get("state") or "disconnected").strip().lower()
            # A missing assignment on an otherwise healthy channel usually
            # means subscription capacity or an unsupported symbol. Rebuilding
            # that SDK session would disrupt healthy streams without helping.
            if state == "connected":
                continue
            # A channel can be unopened because it has never been needed.
            # A missing stock subscription alone is not a session failure.
            if (state == "disconnected" and not channel.get("last_disconnect_at")
                    and not channel.get("last_error_category")):
                continue
            # Do not tear down a healthy channel in the other market on
            # speculation. Actual disconnects with desired subscriptions
            # are independently handled by recover_stalled_ws_channels.
            other = "futopt" if market_type == "stock" else "stock"
            peer = self._manager_channel_status(manager, other)
            if peer.get("state") == "connected" and peer.get("desired_subscription_count"):
                continue
            candidates.append((int(account_id), manager, 0))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[2], item[0]))
        account_id, manager, _priority = candidates[0]
        return account_id, manager

    def _attach_bridge_handler(self, account_id: int, manager: FubonSDKManager) -> None:
        existing = self._manager_bridge_handlers.get(account_id)
        if existing:
            manager.unregister_message_handler(existing)

        def _bridge(message: dict, aid: int = account_id) -> None:
            payload = dict(message or {})
            if payload.get("market_type") == "futopt" and payload.get("event") == "data":
                data = payload.get("data")
                symbol = str(data.get("symbol") or "").strip().upper() if isinstance(data, dict) else ""
                channel = payload.get("channel")
                if symbol and channel in {"aggregates", "books", "candles", "trades"}:
                    # A late ACK or an in-flight replacement can keep emitting
                    # after handover. Do not feed paper bots both Speed trades
                    # and another session's bars for the same contract.
                    aliases = self._resolved_to_requested.get(symbol, set()).copy()
                    if not any(
                        (lease := self._assignments.get(alias)) is not None
                        and lease.account_id == aid and lease.symbol == symbol
                        and channel in lease.channels
                        for alias in aliases
                    ):
                        return
            payload.setdefault("account_id", aid)
            for handler in list(self._message_handlers):
                try:
                    handler(payload)
                except Exception as exc:
                    log.warning(
                        "Fubon realtime handler failed category=handler message=%s",
                        exc,
                    )

        self._manager_bridge_handlers[account_id] = _bridge
        manager.register_message_handler(_bridge)
        if hasattr(manager, "set_ws_recovery_handler"):
            manager.set_ws_recovery_handler(
                lambda market_type, aid=int(account_id), owner=manager: (
                    self._notify_manager_recovery(aid, owner, market_type)
                )
            )

    def _notify_manager_recovery(
        self,
        account_id: int,
        manager: FubonSDKManager,
        market_type: str,
    ) -> bool:
        """Move an SDK-thread recovery signal onto the owning asyncio loop."""
        loop = self._event_loop
        if loop is None or loop.is_closed():
            return False
        try:
            loop.call_soon_threadsafe(
                self._schedule_manager_recovery,
                int(account_id),
                manager,
                str(market_type),
            )
        except RuntimeError:
            return False
        return True

    def _schedule_manager_recovery(
        self,
        account_id: int,
        manager: FubonSDKManager,
        market_type: str,
    ) -> None:
        if self._managers.get(int(account_id)) is not manager:
            manager.complete_ws_recovery_request(market_type)
            return
        task = asyncio.create_task(
            self._recover_manager_notification(account_id, manager, market_type),
            name=f"fubon-recovery-notification:{account_id}:{market_type}",
        )
        self._recovery_notification_tasks.add(task)
        task.add_done_callback(self._recovery_notification_tasks.discard)

    async def _recover_manager_notification(
        self,
        account_id: int,
        manager: FubonSDKManager,
        market_type: str,
    ) -> dict[str, Any]:
        recovery = self._account_recovery.setdefault(int(account_id), {})
        recovery.update(
            {
                "last_request_at": self._utcnow().isoformat(),
                "last_request_market": str(market_type),
                "last_request_source": "sdk_callback",
            }
        )
        try:
            result = await self.reconnect_account(
                account_id,
                market_type=market_type,
                manual=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            result = {
                "success": False,
                "account_id": int(account_id),
                "market_type": str(market_type),
                "error_category": classify_fubon_error(exc),
                "message": str(exc)[:300],
            }
        current = self._managers.get(int(account_id))
        if current is manager and hasattr(manager, "complete_ws_recovery_request"):
            if result.get("success"):
                manager.complete_ws_recovery_request(market_type)
            else:
                manager.complete_ws_recovery_request(
                    market_type,
                    state=(
                        "cooldown"
                        if self._account_recovery.get(int(account_id), {}).get("circuit_state")
                        == "open"
                        else "backoff"
                    ),
                    next_retry_at=result.get("next_retry_at"),
                )
        return result

    async def _rebalance_assignments(self) -> None:
        desired = set()
        for items in self._source_tickers.values():
            desired.update(items)

        for ticker in list(self._assignments.keys()):
            await self._remove_assignment(ticker)
        for ticker in sorted(desired):
            await self._ensure_assignment(ticker)

    def _schedule_task(self, ticker: str, coroutine) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            close = getattr(coroutine, "close", None)
            if callable(close):
                close()
            return
        existing = self._pending_tasks.get(ticker)
        if existing and not existing.done():
            existing.cancel()
        task = loop.create_task(coroutine, name=f"fubon-realtime:{ticker}")
        self._pending_tasks[ticker] = task

        def _cleanup(_task: asyncio.Task, key: str = ticker) -> None:
            if self._pending_tasks.get(key) is _task:
                self._pending_tasks.pop(key, None)
            if _task.cancelled():
                return
            try:
                error = _task.exception()
            except asyncio.CancelledError:
                return
            if error is not None:
                log.warning(
                    "Fubon realtime background assignment failed for %s "
                    "category=%s message=%s",
                    key,
                    classify_fubon_error(error),
                    error,
                )

        task.add_done_callback(_cleanup)

    def _has_any_source(self, ticker: str) -> bool:
        return any(ticker in items for items in self._source_tickers.values())

    async def _release_ticker_if_unused(self, ticker: str) -> None:
        normalized = normalize_ticker(ticker)
        if not normalized or self._has_any_source(normalized):
            return
        await self._remove_assignment(normalized)
        self._subscription_failures.pop(normalized,None)

    async def _refresh_ticker_assignment(self, ticker: str) -> None:
        normalized = normalize_ticker(ticker)
        if not normalized:
            return
        if not self._has_any_source(normalized):
            await self._remove_assignment(normalized)
            return
        await self._ensure_assignment(normalized)

    async def _remove_assignment(self, ticker: str) -> None:
        normalized = normalize_ticker(ticker)
        if not normalized:
            return
        async with self._assignment_lock:
            self._remove_assignment_locked(normalized)

    async def _ensure_assignment(self, ticker: str) -> None:
        normalized = normalize_ticker(ticker)
        if not normalized or not self._has_any_source(normalized):return
        lock=self._ticker_assignment_locks.setdefault(normalized,asyncio.Lock())
        async with lock:
            await self._ensure_assignment_once(normalized)

    async def _ensure_assignment_once(self, normalized):
        target=await self._resolve_target(normalized)
        if not target:return
        if target["market_type"] == "futopt":
            # Aliases and the exact contract may be requested concurrently.
            # Serialize just this contract so a pending ACK cannot cause the
            # next alias to subscribe on a different, idle account.
            lock = self._futures_assignment_locks.setdefault(target["symbol"], asyncio.Lock())
            async with lock:
                target["after_hours"] = is_futopt_after_hours()
                await self._assign_target(normalized, target)
            return
        await self._assign_target(normalized, target)

    async def _assign_target(self, normalized, target):
        # Network waits are serialized per account, never under the global
        # assignment lock. Distinct accounts can restore independent tickers.
        keep_existing = False
        async with self._assignment_lock:
            if not self._has_any_source(normalized):return
            existing=self._assignments.get(normalized)
            if existing:
                manager=self._managers.get(existing.account_id)
                if manager and manager.connected and self._assignment_matches_target(existing,target) and self._assignment_satisfies_preference(normalized,existing):return
                # Keep live books and trades while negotiating a replacement
                # candle channel on an already authenticated Normal session.
                keep_existing = (
                    self._assignment_matches_target(existing, target)
                    and self._assignment_channel_is_healthy(existing)
                )
                if not keep_existing:
                    self._remove_assignment_locked(normalized)
        errors=[]
        candidates=self._candidate_managers(normalized,target=target)
        if keep_existing:
            preferred = self._preferred_ws_modes_for_ticker(normalized)[0]
            candidates = [
                (aid, candidate) for aid, candidate in candidates
                if aid != existing.account_id and (
                    self._can_provide_futures_candles(candidate)
                    if existing.market_type == "futopt" else candidate.ws_mode == preferred
                )
            ]
        # Preserve an existing contract lease even when its account is busy
        # with unrelated stock work. Normal must precede Speed for a recorder.
        prefer_normal = target["market_type"] == "futopt" and any(
            self._preferred_ws_modes_for_ticker(alias)[0] == "Normal"
            for alias in {normalized, *self._resolved_to_requested.get(target["resolved_ticker"], ())}
        )

        def assignment_priority(pair):
            account_id, manager = pair
            lock = self._account_assignment_locks.get(account_id)
            busy = bool(lock and lock.locked())
            if target["market_type"] != "futopt":
                return (busy,)
            shared = self._target_is_subscribed_on_manager(account_id, manager, target)
            candles = (shared or prefer_normal) and self._can_provide_futures_candles(manager)
            return (not candles, not shared, busy)

        candidates.sort(key=assignment_priority)
        for account_id,manager in candidates:
            account_lock=self._account_assignment_locks.setdefault(account_id,asyncio.Lock())
            async with account_lock:
                if not self._has_any_source(normalized):return
                if self._managers.get(account_id) is not manager or not manager.connected:continue
                epoch=self._session_epochs[account_id]
                lease = self._physical_subscription_key(
                    account_id, target["market_type"], target["symbol"],
                    bool(target.get("after_hours")), self._channels_for(manager, target["market_type"]),
                )
                attempts, until, failed_epoch = self._ack_backoff.get(lease, (0, 0, epoch))
                if failed_epoch != epoch:
                    attempts = 0
                elif until > time.monotonic() and not self._physical_subscriptions.get(lease):
                    errors.append("ack_backoff")
                    continue
                try:
                    channels=await self._subscribe_target_on_manager(account_id,manager,target)
                except Exception as exc:
                    category='ack_timeout' if isinstance(exc,TimeoutError) else classify_fubon_error(exc)
                    if category == "ack_timeout":
                        # Multiple periodic tasks retry the same leases. A timeout
                        # must not create a burst of identical network requests.
                        if len(self._ack_backoff) >= 1024:
                            self._ack_backoff.pop(next(iter(self._ack_backoff)))
                        delay = min(120, 10 * 2 ** min(attempts, 4))
                        self._ack_backoff[lease] = (attempts + 1, time.monotonic() + delay, epoch)
                    self._subscription_failures[normalized]={'reason':category,'exception_type':type(exc).__name__,
                        'checked_at':self._utcnow().isoformat()}
                    log.warning('Fubon realtime subscription failed category=%s exception_type=%s',category,type(exc).__name__)
                    errors.append(category);continue
                assignment=RealtimeAssignment(requested_ticker=normalized,resolved_ticker=target['resolved_ticker'],
                    market_type=target['market_type'],symbol=target['symbol'],channels=channels,
                    account_id=account_id,after_hours=bool(target.get('after_hours')))
                # No await between ACK validation and publication. A removed
                # ticker must release its lease instead of being resurrected.
                if self._session_epochs[account_id]!=epoch or self._managers.get(account_id) is not manager or not manager.connected:continue
                self._ack_backoff.pop(lease, None)
                if keep_existing and self._assignments.get(normalized) is existing:
                    self._remove_assignment_locked(normalized)
                self._assignments[normalized]=assignment
                self._assignment_confirmed_at[normalized]=self._utcnow().isoformat()
                self._resolved_to_requested[target['resolved_ticker']].add(normalized)
                if not self._has_any_source(normalized):
                    self._remove_assignment_locked(normalized);return
                if assignment.market_type == "futopt" and "candles" in channels:
                    self._share_confirmed_futures_assignment(assignment, target)
                self._subscription_failures.pop(normalized,None)
            await self._prime_assignment_quote(manager,assignment)
            return
        if normalized not in self._assignments:
            await self._notify_shortage(normalized,errors)

    def _share_confirmed_futures_assignment(self, owner: RealtimeAssignment, target: dict) -> None:
        # Only a fully acknowledged Normal route can replace a working Speed
        # lease. Switch all aliases together and release the old channel set
        # exactly once when its final reference goes away.
        key = self._physical_subscription_key(
            owner.account_id, owner.market_type, owner.symbol, owner.after_hours, owner.channels
        )
        for alias in tuple(self._resolved_to_requested[owner.resolved_ticker]):
            previous = self._assignments.get(alias)
            if (not previous or previous.account_id == owner.account_id
                    or not self._assignment_matches_target(previous, target)):
                continue
            self._remove_assignment_locked(alias)
            self._physical_subscriptions[key] += 1
            self._assignments[alias] = replace(owner, requested_ticker=alias)
            self._assignment_confirmed_at[alias] = self._assignment_confirmed_at[owner.requested_ticker]
            self._resolved_to_requested[owner.resolved_ticker].add(alias)
            self._subscription_failures.pop(alias, None)

    @staticmethod
    def _assignment_matches_target(
        assignment: RealtimeAssignment,
        target: dict[str, str],
    ) -> bool:
        return (
            assignment.resolved_ticker == target["resolved_ticker"]
            and assignment.market_type == target["market_type"]
            and assignment.symbol == target["symbol"]
            and assignment.after_hours == bool(target.get("after_hours"))
        )

    async def _prime_assignment_quote(
        self,
        manager: FubonSDKManager,
        assignment: RealtimeAssignment,
    ) -> None:
        if assignment.market_type != "stock" or not callable(self._store_quote):
            return

        try:
            response = await manager.fetch_stock_quote(assignment.symbol)
            payload = build_fubon_quote_payload(
                assignment.requested_ticker,
                response or {},
                source="fubon_neo",
            )
            if payload:
                await self._store_quote(payload)
        except Exception as exc:
            log.debug(
                "Fubon realtime prime quote failed for %s via account %s: %s",
                assignment.requested_ticker,
                assignment.account_id,
                exc,
            )

    async def _resolve_target(self, ticker: str) -> Optional[dict[str, str]]:
        normalized = normalize_ticker(ticker)
        if supports_fubon_stock_realtime_ticker(normalized):
            symbol = tw_ticker_to_fubon(normalized)
            if not symbol:
                return None
            return {
                "requested_ticker": normalized,
                "resolved_ticker": normalized,
                "market_type": "stock",
                "symbol": symbol,
            }

        if is_exact_futopt_contract(normalized):
            return {
                "requested_ticker": normalized,
                "resolved_ticker": normalized,
                "market_type": "futopt",
                "symbol": normalized,
                "after_hours": is_futopt_after_hours(),
            }

        if not callable(self._resolve_futopt_contract):
            return None

        resolved = await self._resolve_futopt_contract(normalized)
        resolved_symbol = str((resolved or {}).get("resolved_symbol") or "").strip().upper()
        if not resolved_symbol:
            return None
        return {
            "requested_ticker": normalized,
            "resolved_ticker": resolved_symbol,
            "market_type": "futopt",
            "symbol": resolved_symbol,
            "after_hours": is_futopt_after_hours(),
        }

    def _preferred_ws_modes_for_ticker(self, ticker: str) -> tuple[str, ...]:
        active_sources = {
            source
            for source, items in self._source_tickers.items()
            if ticker in items
        }
        # Any active source beyond the passive watchlist should prefer Normal mode,
        # because downstream consumers may require candle/aggregate channels.
        # The flow collector supports complete Speed trades. Only its small
        # explicit Normal cohort requires aggregates; existing active consumers
        # retain their original Normal preference.
        if active_sources - {WATCHLIST_SOURCE,'stock-capital-flow'}:
            return ("Normal", "Speed")
        if WATCHLIST_SOURCE in active_sources:
            return ("Speed", "Normal")
        return ("Speed", "Normal")

    @staticmethod
    def _mode_priority(ws_mode: str | None, preferred_modes: tuple[str, ...]) -> int:
        normalized = str(ws_mode or "").strip()
        try:
            return preferred_modes.index(normalized)
        except ValueError:
            return len(preferred_modes) + 1

    def _assignment_satisfies_preference(self, ticker: str, assignment: RealtimeAssignment) -> bool:
        manager = self._managers.get(assignment.account_id)
        if not manager or not manager.connected:
            return False
        if not self._assignment_channel_is_healthy(assignment):
            return False
        if assignment.market_type == "futopt":
            if assignment.after_hours != is_futopt_after_hours():
                return False
            # A passive alias must not tear down the common candle stream
            # just because its own watchlist would normally prefer Speed.
            if "candles" in assignment.channels:
                return True

        candidates = self._candidate_managers(ticker)
        if not candidates:
            return False

        preferred_modes = self._preferred_ws_modes_for_ticker(ticker)
        current_priority = self._mode_priority(manager.ws_mode, preferred_modes)
        best_priority = min(
            self._mode_priority(candidate_manager.ws_mode, preferred_modes)
            for _, candidate_manager in candidates
        )
        return current_priority == best_priority

    @staticmethod
    def _manager_channel_status(
        manager: FubonSDKManager,
        market_type: str,
    ) -> dict[str, Any]:
        get_status = getattr(manager, "get_reconnect_status", None)
        if not callable(get_status):
            return {}
        return dict((get_status() or {}).get(market_type) or {})

    def _assignment_channel_is_healthy(self, assignment: RealtimeAssignment) -> bool:
        manager = self._managers.get(assignment.account_id)
        if not manager or not manager.connected:
            return False
        channel = self._manager_channel_status(manager, assignment.market_type)
        # Test doubles and older manager implementations may not expose channel
        # health. Connected SDK state remains the backward-compatible fallback.
        if not channel:
            return True
        return (
            str(channel.get("state") or "disconnected").strip().lower() == "connected"
            and not bool(channel.get("pending"))
        )

    def _can_provide_futures_candles(self, manager: FubonSDKManager) -> bool:
        if manager.ws_mode != "Normal":
            return False
        channel = self._manager_channel_status(manager, "futopt")
        # An unused socket on the current SDK can be opened by the existing
        # subscriber. Failed sockets remain under the recovery policy.
        return not channel.get("pending") and channel.get("state", "disconnected") in {
            "connected", "disconnected"
        }

    def _candidate_managers(
        self,
        ticker: str,
        *,
        target: dict[str, str] | None = None,
    ) -> list[tuple[int, FubonSDKManager]]:
        loads = defaultdict(int)
        for key, reference_count in self._physical_subscriptions.items():
            if reference_count > 0:
                loads[key[0]] += 1

        primary_id = self._primary_manager.active_account_id
        preferred_modes = self._preferred_ws_modes_for_ticker(ticker)
        # Login account capabilities describe order-routing accounts. They do
        # not restrict the marketdata websocket exposed by the same SDK login;
        # a stock-labelled login can still provide futopt quotes/candles.
        candidates = [
            (account_id, manager)
            for account_id, manager in self._managers.items()
            if manager and manager.connected
        ]
        return sorted(
            candidates,
            key=lambda item: (
                # A small flow verification cohort explicitly needs Normal
                # aggregates. A healthy logged-in but unopened socket can be
                # started by _subscribe_target_on_manager; do not forever prefer
                # an already-open Speed connection in this specific cohort.
                0 if ((target or {}).get("market_type") == "futopt"
                      and preferred_modes[0] == "Normal"
                      and self._can_provide_futures_candles(item[1]))
                     or (ticker in self._source_tickers.get('stock-capital-flow-normal',set())
                         and item[1].ws_mode=='Normal'
                         and str(self._manager_channel_status(item[1],'stock').get('state') or 'disconnected') in ('connected','disconnected')) else 1,
                0
                if str(
                    self._manager_channel_status(
                        item[1],
                        str((target or {}).get("market_type") or "stock"),
                    ).get("state")
                    or "connected"
                ).strip().lower()
                == "connected"
                else 1,
                self._mode_priority(item[1].ws_mode, preferred_modes),
                0 if target and self._target_is_subscribed_on_manager(item[0], item[1], target) else 1,
                loads[item[0]],
                0 if primary_id is not None and item[0] == primary_id else 1,
                item[0],
            ),
        )

    def _target_is_subscribed_on_manager(
        self,
        account_id: int,
        manager: FubonSDKManager,
        target: dict[str, str],
    ) -> bool:
        channels = self._channels_for(manager, target["market_type"])
        key = self._physical_subscription_key(
            account_id,
            target["market_type"],
            target["symbol"],
            bool(target.get("after_hours")),
            channels,
        )
        return self._physical_subscriptions.get(key, 0) > 0

    @staticmethod
    def _channels_for(manager: FubonSDKManager, market_type: str) -> tuple[str, ...]:
        if market_type == "stock":
            return ("aggregates", "books", "candles") if manager.ws_mode == "Normal" else ("trades", "books")
        return ("aggregates", "books", "candles") if manager.ws_mode == "Normal" else ("trades", "books")

    @staticmethod
    def _physical_subscription_key(
        account_id: int,
        market_type: str,
        symbol: str,
        after_hours: bool,
        channels: tuple[str, ...],
    ) -> tuple:
        return (account_id, market_type, symbol, after_hours, channels)

    async def _subscribe_target_on_manager(
        self,
        account_id: int,
        manager: FubonSDKManager,
        target: dict[str, str],
    ) -> tuple[str, ...]:
        async_start = getattr(
            manager,
            (
                "start_ws_stock_async"
                if target["market_type"] == "stock"
                else "start_ws_futopt_async"
            ),
            None,
        )
        if callable(async_start):
            started = await async_start()
        else:
            started = (
                manager.start_ws_stock()
                if target["market_type"] == "stock"
                else manager.start_ws_futopt()
            )
        if started is False:
            raise RuntimeError(f"{target['market_type']} websocket failed to start")
        channels = self._channels_for(manager, target["market_type"])
        subscribed: list[str] = []
        after_hours = bool(target.get("after_hours"))
        subscription_key = self._physical_subscription_key(
            account_id,
            target["market_type"],
            target["symbol"],
            after_hours,
            channels,
        )
        epoch = self._session_epochs[account_id]
        reference_count = self._physical_subscriptions.get(subscription_key, 0)
        if reference_count > 0:
            self._physical_subscriptions[subscription_key] = reference_count + 1
            return channels

        try:
            for channel in channels:
                if target["market_type"] == "stock":
                    await manager.subscribe_stock_async(
                        target["symbol"],
                        channel,
                        timeout=self._subscription_timeout_seconds,
                    )
                else:
                    await manager.subscribe_futopt_async(
                        target["symbol"],
                        channel,
                        after_hours=after_hours,
                        timeout=self._subscription_timeout_seconds,
                    )
                if self._session_epochs[account_id] != epoch or self._managers.get(account_id) is not manager or not manager.connected:
                    raise RuntimeError('subscription_session_changed')
                subscribed.append(channel)
        except BaseException:
            for channel in subscribed if self._session_epochs[account_id] == epoch else ():
                if target["market_type"] == "stock":
                    manager.unsubscribe_stock(target["symbol"], channel)
                else:
                    manager.unsubscribe_futopt(target["symbol"], channel, after_hours=after_hours)
            raise

        self._physical_subscriptions[subscription_key] = 1
        return channels

    async def _notify_shortage(self, ticker: str, errors: list[str]) -> None:
        if self._db is None:
            return
        normalized = normalize_ticker(ticker)
        reason_key = "no_connected_accounts" if not any(manager.connected for manager in self._managers.values()) else normalized
        now = time.monotonic()
        last_sent = self._last_shortage_notifications.get(reason_key, 0.0)
        if now - last_sent < self._notification_ttl_seconds:
            return

        message = (
            f"{normalized} 無法再分配到可用的富邦即時行情帳號。"
            " 請查看訂閱確認、連線狀態與容量；系統會依既有恢復排程補訂閱。"
        )
        if errors:
            message = f"{message} 最後錯誤：{errors[-1]}"

        try:
            await self._db.create_notification(
                {
                    "category": "system",
                    "level": "warning",
                    "title": "即時行情訂閱未完成",
                    "message": message,
                    "payload": {
                        "ticker": normalized,
                        "reason": "realtime_subscription_exhausted",
                        "errors": errors,
                    },
                }
            )
            self._last_shortage_notifications[reason_key] = now
        except Exception as exc:
            log.warning("Failed to persist realtime shortage notification for %s: %s", normalized, exc)

    def _remove_assignment_locked(self, ticker: str, *, unsubscribe: bool = True) -> None:
        self._assignment_confirmed_at.pop(ticker,None)
        assignment = self._assignments.pop(ticker, None)
        if not assignment:
            return
        self._resolved_to_requested.get(assignment.resolved_ticker, set()).discard(assignment.requested_ticker)
        if not self._resolved_to_requested.get(assignment.resolved_ticker):
            self._resolved_to_requested.pop(assignment.resolved_ticker, None)
        manager = self._managers.get(assignment.account_id)
        subscription_key = self._physical_subscription_key(
            assignment.account_id,
            assignment.market_type,
            assignment.symbol,
            assignment.after_hours,
            assignment.channels,
        )
        reference_count = self._physical_subscriptions.get(subscription_key, 0)
        if reference_count > 1:
            self._physical_subscriptions[subscription_key] = reference_count - 1
            return
        self._physical_subscriptions.pop(subscription_key, None)
        if not manager or not unsubscribe:
            return
        for channel in assignment.channels:
            if assignment.market_type == "stock":
                manager.unsubscribe_stock(assignment.symbol, channel)
            else:
                manager.unsubscribe_futopt(assignment.symbol, channel, after_hours=assignment.after_hours)
