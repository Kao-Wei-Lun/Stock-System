from __future__ import annotations
from isolated_io import run_io

import asyncio
import hashlib
import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from security_sanitizer import redact_sensitive_text, secret_values_from_account
from fubon_history_pool import StockCandleBudget, HISTORY_PROBE_PHASE
from history_diagnostics import history_context, failure_details

try:
    from websocket import WebSocketConnectionClosedException
except ImportError:  # The websocket transport is installed with the broker SDK.
    WebSocketConnectionClosedException = ()

log = logging.getLogger(__name__)


class FubonMarketdataAuthenticationError(RuntimeError):
    """Raised when Fubon/Fugle marketdata credentials remain invalid after retry."""


def classify_fubon_error(error: Any) -> str:
    """Classify provider failures so permanent errors do not enter retry loops."""
    detail = failure_details(error)['error_category']
    if detail == 'authentication':
        return 'session_invalid'
    if detail == 'configuration':
        return 'configuration_error'
    text = str(error or "").strip().lower()
    if not text and detail not in ('timeout','network','server_error','rate_limited'):
        return "unknown"
    if _is_marketdata_auth_error(error if isinstance(error, Exception) else RuntimeError(text)):
        return "session_invalid"
    if any(
        token in text
        for token in (
            "帳號類別錯誤",
            "account type",
            "account category",
            "invalid api key",
            "certificate",
            "憑證",
            "密碼錯誤",
            "login failed",
        )
    ):
        return "configuration_error"
    if "heartbeat" in text or "ping timeout" in text or "pong timeout" in text:
        return "heartbeat_timeout"
    if detail in ('timeout','network','server_error','rate_limited'):
        return 'transient'
    if any(
        token in text
        for token in (
            "timeout",
            "timed out",
            "disconnect",
            "connection reset",
            "connection closed",
            "connection aborted",
            "connectionabortederror",
            "winerror 10053",
            "10053",
            "連線已被您主機上的軟體中止",
            "temporarily unavailable",
            "rate limit",
            "429",
            "502",
            "503",
            "504",
        )
    ):
        return "transient"
    return "unknown"


def _error_code(error: Any) -> str | None:
    for name in ("status", "status_code", "code", "error_code"):
        value = getattr(error, name, None)
        if value not in (None, ""):
            return str(value)[:64]
    return None


def _is_marketdata_auth_error(exc: Exception) -> bool:
    if failure_details(exc)['error_category']=='authentication':
        return True
    status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    response_status = getattr(response, "status", None) or getattr(response, "status_code", None)
    text = " ".join(
        str(part or "")
        for part in (
            exc,
            status,
            response_status,
            getattr(exc, "message", None),
            getattr(exc, "error", None),
        )
    ).lower()
    return (
        status == 401
        or response_status == 401
        or "status: 401" in text
        or "statuscode\":401" in text.replace(" ", "")
        or "token expired" in text
        or "invalid authentication credentials" in text
        or "unauthorized" in text
    )


def _normalize_futopt_session(session: str | None) -> Optional[str]:
    raw = str(session or "").strip().lower()
    if raw in {"afterhours", "night", "night_session"}:
        return "afterhours"
    return None


def _object_field(value: Any, *names: str) -> Any:
    if isinstance(value, dict):
        for name in names:
            if name in value:
                return value.get(name)
        return None
    for name in names:
        if hasattr(value, name):
            return getattr(value, name)
    return None


def _build_futopt_estimate_margin_order(
    symbol: str,
    *,
    price: float,
    lot: int = 1,
    session: str | None = "REGULAR",
):
    try:
        from fubon_neo.constant import (
            BSAction,
            FutOptMarketType,
            FutOptOrderType,
            FutOptPriceType,
            TimeInForce,
        )
        from fubon_neo.sdk import FutOptOrder
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "fubon_neo SDK is not installed. Run scripts/setup.bat to install fubon-neo==2.5.0 in the project venv."
        ) from exc

    numeric_price = float(price)
    price_text = str(int(numeric_price)) if numeric_price.is_integer() else str(numeric_price)
    market_type = (
        FutOptMarketType.FutureNight
        if _normalize_futopt_session(session) == "afterhours"
        else FutOptMarketType.Future
    )
    return FutOptOrder(
        buy_sell=BSAction.Buy,
        symbol=str(symbol).strip().upper(),
        price=price_text,
        lot=max(1, int(lot or 1)),
        market_type=market_type,
        price_type=FutOptPriceType.Limit,
        time_in_force=TimeInForce.ROD,
        order_type=FutOptOrderType.New,
        user_def="QVMargin",
    )


class FubonSDKManager:
    _WS_CONNECT_TIMEOUT_SECONDS = 10.0

    def __init__(self):
        self._sdk = None
        self._active_account_id: Optional[int] = None
        self.history_key_fingerprint = None
        self._ws_mode = "Speed"
        self._ws_stock = None
        self._ws_futopt = None
        self._login_accounts: list[Any] = []
        self._active_futopt_account = None
        self._ws_started_targets: set[str] = set()
        self._subscriptions: Dict[str, str] = {}
        self._subscription_payloads: Dict[str, dict] = {}
        self._subscription_id_to_key: Dict[str, str] = {}
        self._message_handlers: list[Callable[[dict], None]] = []
        self._attached_targets: set[str] = set()
        self._reinit_lock = asyncio.Lock()
        self.stock_candle_budget = StockCandleBudget()
        self._shutting_down = False
        self._pending_subscription_acks: Dict[str, list[asyncio.Future[str]]] = {}
        self._abandoned_subscriptions: set[str] = set()
        self._ws_reconnect_timers: Dict[str, threading.Timer] = {}
        self._ws_reconnect_lock = threading.Lock()
        self._ws_reconnect_attempts: Dict[str, int] = {"stock": 0, "futopt": 0}
        self._ws_reconnect_last_error: Dict[str, str | None] = {"stock": None, "futopt": None}
        self._ws_reconnect_last_success_at: Dict[str, str | None] = {"stock": None, "futopt": None}
        # SDK callbacks run on websocket-client threads. Recovery must be handed
        # to the owning asyncio pool instead of reconnecting a closed SDK client
        # from those callback threads.
        self._ws_recovery_handler: Callable[[str], Any] | None = None
        self._ws_recovery_pending: Dict[str, bool] = {"stock": False, "futopt": False}
        # Every SDK initialization receives a new generation. Late callbacks
        # from a closed session are ignored so they cannot degrade the new one.
        self._ws_generation = 0
        self._last_init_error: str | None = None
        self._last_init_error_category: str | None = None
        self._ws_state: Dict[str, Dict[str, Any]] = {
            market_type: self._new_ws_state()
            for market_type in ("stock", "futopt")
        }
        self.connected = False

    @staticmethod
    def _new_ws_state() -> Dict[str, Any]:
        return {
            "state": "disconnected",
            "last_connected_at": None,
            "last_message_at": None,
            "last_disconnect_at": None,
            "last_error_code": None,
            "last_error_category": None,
            "next_retry_at": None,
        }

    @property
    def enabled(self) -> bool:
        return self.connected and self._sdk is not None

    @property
    def active_account_id(self) -> Optional[int]:
        return self._active_account_id

    @property
    def ws_mode(self) -> str:
        return self._ws_mode

    @property
    def supports_full_ws_quotes(self) -> bool:
        return self._ws_mode == "Normal"

    @property
    def last_init_error(self) -> str | None:
        return self._last_init_error

    @property
    def last_init_error_category(self) -> str | None:
        return self._last_init_error_category

    @staticmethod
    def _account_capability(account: Any) -> str:
        raw = " ".join(
            str(_object_field(account, name) or "")
            for name in ("account_type", "accountType", "type", "market", "category")
        ).lower()
        if any(token in raw for token in ("futopt", "future", "futures", "option", "期貨")):
            return "futures"
        if any(token in raw for token in ("stock", "security", "securities", "equity", "證券")):
            return "stock"
        return "unknown"

    @property
    def account_capabilities(self) -> tuple[str, ...]:
        capabilities = {self._account_capability(account) for account in self._login_accounts}
        return tuple(sorted(capabilities or {"unknown"}))

    def supports_account_capability(self, capability: str) -> bool:
        normalized = str(capability or "").strip().lower()
        capabilities = set(self.account_capabilities)
        return normalized in capabilities or "unknown" in capabilities

    async def init_from_db(self, db) -> bool:
        from repositories.fubon_accounts import FubonAccountRepository

        repo = FubonAccountRepository(db)
        account = await repo.get_active_account()
        if not account:
            log.info("No active Fubon account configured; SDK initialization skipped")
            return False
        return await self._init_with_account(account, repo)

    async def _init_with_account(self, account: dict, repo=None) -> bool:
        account_id = account.get("id")
        if repo and account_id:
            await repo.update_connection_status(account_id, "connecting")

        self._shutting_down = False
        old_targets = (self._ws_stock, self._ws_futopt, self._sdk)
        self._reset_runtime_state()

        try:
            sdk, ws_stock, ws_futopt, login_accounts = await run_io('market-connect', self._login_sync, account)
        except Exception as exc:
            safe_error = redact_sensitive_text(exc, secrets=secret_values_from_account(account))
            for target in old_targets:
                self._best_effort_shutdown(target)
            self.connected = False
            self._last_init_error = safe_error
            self._last_init_error_category = classify_fubon_error(exc)
            if repo and account_id:
                await repo.update_connection_status(account_id, "error", safe_error)
            log.error("Fubon SDK initialization failed: %s", safe_error)
            return False

        for target in old_targets:
            self._best_effort_shutdown(target)
        self._sdk = sdk
        self._active_account_id = account_id
        self.history_key_fingerprint = hashlib.sha256(str(account["api_key"]).encode()).hexdigest() if account.get("api_key") else None
        self._ws_mode = str(account.get("ws_mode") or "Speed")
        self._ws_stock = ws_stock
        self._ws_futopt = ws_futopt
        self._login_accounts = login_accounts
        self._active_futopt_account = self._select_futopt_account(login_accounts)
        self._last_init_error = None
        self._last_init_error_category = None
        self.connected = True
        self._attach_message_handlers()

        if repo and account_id:
            await repo.update_connection_status(account_id, "connected")
        log.info("Fubon SDK initialized with account %s", account.get("label") or account_id)
        return True

    def _login_sync(self, account: dict):
        try:
            from fubon_neo.sdk import FubonSDK, Mode
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "fubon_neo SDK is not installed. Run scripts/setup.bat to install fubon-neo==2.5.0 in the project venv."
            ) from exc

        sdk = FubonSDK()
        login_result = self._login_account(sdk, account)
        if not self._is_login_success(login_result):
            raise RuntimeError(self._login_message(login_result) or "Fubon login failed")

        mode = Mode.Normal if account.get("ws_mode") == "Normal" else Mode.Speed
        try:
            sdk.init_realtime(mode)
        except TypeError:
            sdk.init_realtime()

        websocket_client = getattr(getattr(sdk, "marketdata", None), "websocket_client", None)
        ws_stock = getattr(websocket_client, "stock", None)
        ws_futopt = getattr(websocket_client, "futopt", None)
        return sdk, ws_stock, ws_futopt, self._extract_login_accounts(login_result)

    @staticmethod
    def _login_account(sdk, account: dict):
        cert_path = account.get("cert_path") or ""
        cert_password = account.get("cert_password") or ""
        login_args = [account["user_id"]]

        if account.get("api_key"):
            login_args.append(account["api_key"])
            login_args.append(cert_path)
            if cert_password:
                login_args.append(cert_password)
            return sdk.apikey_login(*login_args)

        login_args.append(account["password"])
        login_args.append(cert_path)
        if cert_password:
            login_args.append(cert_password)
        return sdk.login(*login_args)

    @staticmethod
    def _is_login_success(login_result) -> bool:
        if login_result is None:
            return True
        if isinstance(login_result, dict) and "is_success" in login_result:
            return bool(login_result.get("is_success"))
        if hasattr(login_result, "is_success"):
            return bool(getattr(login_result, "is_success"))
        return True

    @staticmethod
    def _login_message(login_result) -> str:
        if isinstance(login_result, dict):
            return str(login_result.get("message") or "")
        if hasattr(login_result, "message"):
            return str(getattr(login_result, "message") or "")
        return ""

    @staticmethod
    def _extract_login_accounts(login_result) -> list[Any]:
        if login_result is None:
            return []
        if isinstance(login_result, (list, tuple)):
            return list(login_result)
        data = _object_field(login_result, "data", "accounts")
        if isinstance(data, (list, tuple)):
            return list(data)
        if data is not None:
            return [data]
        return []

    @staticmethod
    def _select_futopt_account(login_accounts: list[Any]):
        unknown_accounts = []
        for account in login_accounts:
            capability = FubonSDKManager._account_capability(account)
            if capability == "futures":
                return account
            if capability == "unknown":
                unknown_accounts.append(account)
        # Older SDK responses do not always expose account_type. Preserve
        # compatibility, but never knowingly select a stock-only account.
        return unknown_accounts[0] if unknown_accounts else None

    async def hot_switch(self, account: dict) -> bool:
        old_subscriptions = dict(self._subscription_payloads)

        from database import db as _db
        from repositories.fubon_accounts import FubonAccountRepository

        repo = FubonAccountRepository(_db)
        success = await self._init_with_account(account, repo)
        if not success:
            return False

        self.start_ws_stock()
        self.start_ws_futopt()
        self._restore_ws_subscriptions(old_subscriptions)
        return True

    def register_message_handler(self, handler: Callable[[dict], None]) -> None:
        if handler in self._message_handlers:
            return
        self._message_handlers.append(handler)
        self._attach_message_handlers()

    def unregister_message_handler(self, handler: Callable[[dict], None]) -> None:
        self._message_handlers = [item for item in self._message_handlers if item is not handler]

    def set_ws_recovery_handler(self, handler: Callable[[str], Any] | None) -> None:
        """Register the non-blocking owner callback used to rebuild an SDK session."""
        with self._ws_reconnect_lock:
            self._ws_recovery_handler = handler
            if handler is None:
                self._ws_recovery_pending = {"stock": False, "futopt": False}

    def complete_ws_recovery_request(
        self,
        market_type: str,
        *,
        state: str | None = None,
        next_retry_at: str | None = None,
    ) -> None:
        """Release a queued recovery marker when the owning pool defers or completes it."""
        normalized = str(market_type or "").strip().lower()
        if normalized not in {"stock", "futopt"}:
            return
        with self._ws_reconnect_lock:
            self._ws_recovery_pending[normalized] = False
        if state:
            self._ws_state[normalized]["state"] = str(state)
            self._ws_state[normalized]["next_retry_at"] = next_retry_at

    def _is_ws_recovery_pending(self, market_type: str) -> bool:
        with self._ws_reconnect_lock:
            return bool(self._ws_recovery_pending.get(market_type))

    def subscribe_stock(self, symbol: str, channel: str = "aggregates") -> Optional[str]:
        return self._subscribe(self._ws_stock, "stock", symbol, channel)

    async def subscribe_stock_async(
        self,
        symbol: str,
        channel: str = "aggregates",
        *,
        timeout: float = 2.5,
    ) -> Optional[str]:
        return await self._subscribe_async(self._ws_stock, "stock", symbol, channel, timeout=timeout)

    def unsubscribe_stock(self, symbol: str, channel: str = "aggregates") -> None:
        self._unsubscribe(self._ws_stock, "stock", symbol, channel)

    def subscribe_futopt(
        self,
        symbol: str,
        channel: str = "aggregates",
        *,
        after_hours: bool = False,
    ) -> Optional[str]:
        return self._subscribe(self._ws_futopt, "futopt", symbol, channel, after_hours=after_hours)

    async def subscribe_futopt_async(
        self,
        symbol: str,
        channel: str = "aggregates",
        *,
        after_hours: bool = False,
        timeout: float = 2.5,
    ) -> Optional[str]:
        return await self._subscribe_async(
            self._ws_futopt,
            "futopt",
            symbol,
            channel,
            after_hours=after_hours,
            timeout=timeout,
        )

    def unsubscribe_futopt(
        self,
        symbol: str,
        channel: str = "aggregates",
        *,
        after_hours: bool = False,
    ) -> None:
        self._unsubscribe(self._ws_futopt, "futopt", symbol, channel, after_hours=after_hours)

    def start_ws_stock(self) -> bool:
        return self._start_ws_target(self._ws_stock, "stock")

    def start_ws_futopt(self) -> bool:
        return self._start_ws_target(self._ws_futopt, "futopt")

    async def start_ws_stock_async(self) -> bool:
        return bool(await run_io('market-connect', self.start_ws_stock))

    async def start_ws_futopt_async(self) -> bool:
        return bool(await run_io('market-connect', self.start_ws_futopt))

    def get_rest_stock(self):
        if not self.connected or not self._sdk:
            return None
        marketdata = getattr(self._sdk, "marketdata", None)
        rest_client = getattr(marketdata, "rest_client", None)
        return getattr(rest_client, "stock", None)

    def get_rest_futopt(self):
        if not self.connected or not self._sdk:
            return None
        marketdata = getattr(self._sdk, "marketdata", None)
        rest_client = getattr(marketdata, "rest_client", None)
        return getattr(rest_client, "futopt", None)

    async def _get_bound_marketdata_account(self, repo):
        # A secondary session must recover its own key, not silently become the
        # primary session and invalidate per-key capacity evidence/subscriptions.
        if self._active_account_id is None:
            return await repo.get_active_account()
        account = await repo.get_account_with_secrets(self._active_account_id)
        return account if account and account.get("is_enabled", True) else None

    async def ensure_marketdata_ready(self, *, require_futopt: bool = False) -> bool:
        if self._shutting_down:
            return False
        if self._has_marketdata_ready(require_futopt=require_futopt):
            return True

        async with self._reinit_lock:
            if self._has_marketdata_ready(require_futopt=require_futopt):
                return True

            from database import db as _db
            from repositories.fubon_accounts import FubonAccountRepository

            repo = FubonAccountRepository(_db)
            account = await self._get_bound_marketdata_account(repo)
            if not account:
                self.connected = False
                log.info("No active Fubon account configured; marketdata reinitialization skipped")
                return False

            log.warning(
                "Fubon marketdata client unavailable in memory; reinitializing active account %s",
                account.get("label") or account.get("id"),
            )
            success = await self._init_with_account(account, repo)
            if not success:
                return False

            self.start_ws_stock()
            self.start_ws_futopt()
            return self._has_marketdata_ready(require_futopt=require_futopt)

    async def ensure_trading_ready(self) -> bool:
        if self._shutting_down:
            return False
        if self.connected and self._sdk and self._active_futopt_account is not None:
            return True

        async with self._reinit_lock:
            if self.connected and self._sdk and self._active_futopt_account is not None:
                return True

            from database import db as _db
            from repositories.fubon_accounts import FubonAccountRepository

            repo = FubonAccountRepository(_db)
            account = await repo.get_active_account()
            if not account:
                self.connected = False
                log.info("No active Fubon account configured; trading reinitialization skipped")
                return False

            log.warning(
                "Fubon trading client unavailable in memory; reinitializing active account %s",
                account.get("label") or account.get("id"),
            )
            success = await self._init_with_account(account, repo)
            if not success:
                return False

            self.start_ws_stock()
            self.start_ws_futopt()
            return bool(self.connected and self._sdk and self._active_futopt_account is not None)

    async def _recover_marketdata_session(
        self,
        exc: Exception,
        *,
        require_futopt: bool = False,
    ) -> bool:
        if self._shutting_down or not _is_marketdata_auth_error(exc):
            return False

        old_subscriptions = dict(self._subscription_payloads)
        self.connected = False

        async with self._reinit_lock:
            from database import db as _db
            from repositories.fubon_accounts import FubonAccountRepository

            repo = FubonAccountRepository(_db)
            account = await self._get_bound_marketdata_account(repo)
            if not account:
                log.warning("Fubon marketdata authentication failed and no active account is configured")
                return False

            log.warning(
                "Fubon marketdata authentication failed; reinitializing active account %s",
                account.get("label") or account.get("id"),
            )
            success = await self._init_with_account(account, repo)
            if not success:
                return False

            self.start_ws_stock()
            self.start_ws_futopt()
            self._restore_ws_subscriptions(old_subscriptions)
            return self._has_marketdata_ready(require_futopt=require_futopt)

    async def _call_marketdata_rest(
        self,
        client_getter: Callable[[], Any],
        request: Callable[[Any], Any],
        *,
        require_futopt: bool = False,
        operation: str = "marketdata request",
        candle_budget: StockCandleBudget | None = None,
    ) -> Optional[dict]:
        last_auth_error: Exception | None = None
        for attempt in range(2):
            if candle_budget is not None and HISTORY_PROBE_PHASE.get() is not None:
                if not self._has_marketdata_ready(require_futopt=require_futopt):
                    raise RuntimeError("Fubon probe session unavailable")
            else:
                await self.ensure_marketdata_ready(require_futopt=require_futopt)
            client = client_getter()
            if not client:
                return None

            try:
                async def dispatch():
                    # Re-read after admission; an account may have been removed
                    # while this request waited for the shared quota.
                    current_client = client_getter()
                    if current_client is None:
                        return None
                    return await run_io('market-rest', lambda: request(current_client))

                if candle_budget is not None:
                    return await candle_budget.run(dispatch, account_id=self.active_account_id, operation=operation)
                return await dispatch()
            except Exception as exc:
                if candle_budget is not None and HISTORY_PROBE_PHASE.get() is not None:
                    raise  # A capacity probe stops on auth failures; no extra login.
                if not _is_marketdata_auth_error(exc):
                    raise

                last_auth_error = exc
                if attempt == 0 and await self._recover_marketdata_session(exc, require_futopt=require_futopt):
                    continue
                raise FubonMarketdataAuthenticationError(
                    f"Fubon {operation} failed because marketdata authentication is invalid or expired"
                ) from exc

        if last_auth_error:
            raise FubonMarketdataAuthenticationError(
                f"Fubon {operation} failed because marketdata authentication is invalid or expired"
            ) from last_auth_error
        return None

    def _has_marketdata_ready(self, *, require_futopt: bool = False) -> bool:
        if not self.connected:
            return False
        if self.get_rest_stock() is None:
            return False
        if require_futopt and self.get_rest_futopt() is None:
            return False
        return True

    def get_futopt_account(self):
        if self._active_futopt_account is not None:
            return self._active_futopt_account
        self._active_futopt_account = self._select_futopt_account(self._login_accounts)
        return self._active_futopt_account

    async def query_futopt_estimate_margin(
        self,
        symbol: str,
        *,
        price: float,
        lot: int = 1,
        session: str | None = "REGULAR",
    ):
        if not await self.ensure_trading_ready():
            raise RuntimeError("Fubon trading client is not ready")
        candidates = [
            account
            for account in self._login_accounts
            if self._account_capability(account) == "futures"
        ]
        candidates.extend(
            account
            for account in self._login_accounts
            if self._account_capability(account) == "unknown"
        )
        account = self.get_futopt_account()
        if (
            account is not None
            and self._account_capability(account) != "stock"
            and account not in candidates
        ):
            candidates.insert(0, account)
        if not candidates:
            raise RuntimeError("No Fubon futures/options account returned by login")
        futopt_api = getattr(self._sdk, "futopt", None)
        query_estimate_margin = getattr(futopt_api, "query_estimate_margin", None)
        if not callable(query_estimate_margin):
            raise RuntimeError("Fubon futopt query_estimate_margin API is unavailable")
        order = _build_futopt_estimate_margin_order(
            symbol,
            price=price,
            lot=lot,
            session=session,
        )

        def _query_sync():
            last_response = None
            last_error: Exception | None = None
            for candidate in candidates:
                try:
                    response = query_estimate_margin(candidate, order)
                except Exception as exc:
                    last_error = exc
                    if classify_fubon_error(exc) == "configuration_error":
                        continue
                    raise
                last_response = response
                is_success = _object_field(response, "is_success", "isSuccess")
                message = _object_field(response, "message", "error")
                if is_success is False and classify_fubon_error(message) == "configuration_error":
                    continue
                self._active_futopt_account = candidate
                return response
            if last_error is not None:
                raise last_error
            return last_response

        return await run_io('market-rest', _query_sync)

    async def fetch_stock_quote(self, symbol: str) -> Optional[dict]:
        def _fetch_sync(rest_stock):
            intraday = getattr(rest_stock, "intraday", None)
            quote = getattr(intraday, "quote", None)
            if not callable(quote):
                return None
            return quote(symbol=symbol)

        return await self._call_marketdata_rest(self.get_rest_stock, _fetch_sync, operation="stock quote")

    async def fetch_stock_research_reference(self, kind: str, **parameters) -> Optional[dict]:
        """Allowlisted read-only metadata, sharing the conservative candle budget."""
        if kind not in ('ticker','dividends','capital_changes'):raise ValueError('unsupported_reference_kind')
        def fetch(rest_stock):
            section=getattr(rest_stock,'intraday' if kind=='ticker' else 'corporate_actions',None)
            method=getattr(section,kind,None)
            if not callable(method):raise ValueError('source_reference_unavailable')
            return method(**parameters)
        return await self._call_marketdata_rest(self.get_rest_stock,fetch,operation='stock research '+kind,candle_budget=self.stock_candle_budget)

    async def fetch_stock_intraday_candles(
        self,
        symbol: str,
        *,
        timeframe: str | None = None,
        sort: str | None = None,
    ) -> Optional[dict]:
        def _fetch_sync(rest_stock):
            intraday = getattr(rest_stock, "intraday", None)
            candles = getattr(intraday, "candles", None)
            if not callable(candles):
                return None
            kwargs = {"symbol": symbol}
            if timeframe:
                kwargs["timeframe"] = str(timeframe)
            if sort:
                kwargs["sort"] = str(sort)
            return candles(**kwargs)

        with history_context(symbol=symbol, parameters={'kind':'intraday','timeframe':timeframe,'sort':sort}):
            return await self._call_marketdata_rest(
                self.get_rest_stock, _fetch_sync, operation="stock intraday candles",
                candle_budget=self.stock_candle_budget,
            )

    async def fetch_stock_historical_candles(
        self,
        symbol: str,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
        timeframe: str | None = None,
        adjusted: bool | None = None,
        sort: str | None = None,
    ) -> Optional[dict]:
        def _fetch_sync(rest_stock):
            historical = getattr(rest_stock, "historical", None) or getattr(rest_stock, "history", None)
            candles = getattr(historical, "candles", None)
            if not callable(candles):
                return None
            kwargs = {"symbol": symbol}
            if from_date:
                kwargs["from"] = from_date
            if to_date:
                kwargs["to"] = to_date
            if timeframe:
                kwargs["timeframe"] = str(timeframe)
            if adjusted is not None:
                kwargs["adjusted"] = "true" if adjusted else "false"
            if sort:
                kwargs["sort"] = str(sort)
            return candles(**kwargs)

        with history_context(symbol=symbol, parameters={'kind':'history','from':from_date,'to':to_date,
                                                       'timeframe':timeframe,'adjusted':adjusted,'sort':sort}):
            return await self._call_marketdata_rest(
                self.get_rest_stock, _fetch_sync, operation="stock historical candles",
                candle_budget=self.stock_candle_budget,
            )

    async def fetch_stock_snapshot_quotes(
        self,
        *,
        market: str = "TSE",
    ) -> Optional[dict]:
        def _fetch_sync(rest_stock):
            snapshot = getattr(rest_stock, "snapshot", None)
            quotes = getattr(snapshot, "quotes", None)
            if not callable(quotes):
                return None
            return quotes(market=market)

        return await self._call_marketdata_rest(self.get_rest_stock, _fetch_sync, operation="stock snapshot quotes")

    async def fetch_stock_snapshot_movers(
        self,
        *,
        market: str = "TSE",
        direction: str = "up",
        change: str = "percent",
    ) -> Optional[dict]:
        def _fetch_sync(rest_stock):
            snapshot = getattr(rest_stock, "snapshot", None)
            movers = getattr(snapshot, "movers", None)
            if not callable(movers):
                return None
            return movers(market=market, direction=direction, change=change)

        return await self._call_marketdata_rest(self.get_rest_stock, _fetch_sync, operation="stock snapshot movers")

    async def fetch_stock_snapshot_actives(
        self,
        *,
        market: str = "TSE",
        trade: str = "value",
    ) -> Optional[dict]:
        def _fetch_sync(rest_stock):
            snapshot = getattr(rest_stock, "snapshot", None)
            actives = getattr(snapshot, "actives", None)
            if not callable(actives):
                return None
            return actives(market=market, trade=trade)

        return await self._call_marketdata_rest(self.get_rest_stock, _fetch_sync, operation="stock snapshot actives")

    async def fetch_futopt_products(
        self,
        *,
        type: str = "FUTURE",
        exchange: str = "TAIFEX",
        session: str = "REGULAR",
        contractType: str = "I",
    ) -> Optional[dict]:
        def _fetch_sync(rest_futopt):
            intraday = getattr(rest_futopt, "intraday", None)
            products = getattr(intraday, "products", None)
            if not callable(products):
                return None
            return products(
                type=type,
                exchange=exchange,
                session=session,
                contractType=contractType,
            )

        return await self._call_marketdata_rest(
            self.get_rest_futopt,
            _fetch_sync,
            require_futopt=True,
            operation="futopt products",
        )

    async def fetch_futopt_quote(
        self,
        symbol: str,
        *,
        session: str | None = None,
    ) -> Optional[dict]:
        def _fetch_sync(rest_futopt):
            intraday = getattr(rest_futopt, "intraday", None)
            quote = getattr(intraday, "quote", None)
            if not callable(quote):
                return None
            kwargs = {"symbol": symbol}
            normalized_session = _normalize_futopt_session(session)
            if normalized_session:
                kwargs["session"] = normalized_session
            return quote(**kwargs)

        return await self._call_marketdata_rest(
            self.get_rest_futopt,
            _fetch_sync,
            require_futopt=True,
            operation="futopt quote",
        )

    async def fetch_futopt_tickers(
        self,
        *,
        type: str = "FUTURE",
        exchange: str = "TAIFEX",
        session: str = "REGULAR",
        contractType: str = "I",
        product: str | None = None,
    ) -> Optional[dict]:
        def _fetch_sync(rest_futopt):
            intraday = getattr(rest_futopt, "intraday", None)
            tickers = getattr(intraday, "tickers", None)
            if not callable(tickers):
                return None
            kwargs = dict(
                type=type,
                exchange=exchange,
                session=session,
                contractType=contractType,
            )
            if product:
                kwargs["product"] = str(product)
            return tickers(**kwargs)

        return await self._call_marketdata_rest(
            self.get_rest_futopt,
            _fetch_sync,
            require_futopt=True,
            operation="futopt tickers",
        )

    async def fetch_futopt_intraday_candles(
        self,
        symbol: str,
        *,
        timeframe: str | None = None,
        session: str | None = None,
    ) -> Optional[dict]:
        def _fetch_sync(rest_futopt):
            intraday = getattr(rest_futopt, "intraday", None)
            candles = getattr(intraday, "candles", None)
            if not callable(candles):
                return None
            kwargs = {"symbol": symbol}
            if timeframe:
                kwargs["timeframe"] = str(timeframe)
            normalized_session = _normalize_futopt_session(session)
            if normalized_session:
                kwargs["session"] = normalized_session
            return candles(**kwargs)

        return await self._call_marketdata_rest(
            self.get_rest_futopt,
            _fetch_sync,
            require_futopt=True,
            operation="futopt intraday candles",
        )

    def _detach_session(self):
        targets = (self._ws_stock, self._ws_futopt, self._sdk)
        self._shutting_down = True
        self.connected = False
        self._cancel_all_reconnect_timers()
        self._message_handlers.clear()
        self._reset_runtime_state()
        return targets

    def shutdown(self) -> None:
        for target in self._detach_session():
            self._best_effort_shutdown(target)

    async def shutdown_async(self) -> None:
        # Keep generation changes on the owning loop. Socket close / SDK
        # logout may block while a peer is unresponsive during recovery.
        targets = self._detach_session()

        def close_detached():
            for target in targets:
                self._best_effort_shutdown(target)

        # There is at most one reconnect task per account. Cleanup cannot
        # be rejected by admission limits on the new-login worker queue.
        await asyncio.to_thread(close_detached)

    def _reset_runtime_state(self) -> None:
        self._ws_generation += 1
        # A new SDK generation has unopened sockets, even when its predecessor
        # failed. Stale connection flags must not steer fresh assignments.
        self._ws_state = {market: self._new_ws_state() for market in ("stock", "futopt")}
        self._sdk = None
        self._active_account_id = None
        self._ws_mode = "Speed"
        self._ws_stock = None
        self._ws_futopt = None
        self._login_accounts = []
        self._active_futopt_account = None
        self._ws_started_targets = set()
        self._subscriptions = {}
        self._subscription_payloads = {}
        self._subscription_id_to_key = {}
        self._pending_subscription_acks = {}
        self._abandoned_subscriptions.clear()
        self._cancel_all_reconnect_timers()
        self._ws_reconnect_attempts = {"stock": 0, "futopt": 0}
        self._ws_reconnect_last_error = {"stock": None, "futopt": None}
        self._ws_reconnect_last_success_at = {"stock": None, "futopt": None}
        self._ws_recovery_pending = {"stock": False, "futopt": False}
        self._attached_targets = set()
        self.connected = False

    def _attach_message_handlers(self) -> None:
        self._attach_target_handlers(self._ws_stock, "stock")
        self._attach_target_handlers(self._ws_futopt, "futopt")

    def _attach_target_handlers(self, target, market_type: str) -> None:
        if not target or market_type in self._attached_targets:
            return

        generation = self._ws_generation
        on_method = getattr(target, "on", None)
        if callable(on_method):
            for event_name in ("message", "data"):
                try:
                    on_method(
                        event_name,
                        lambda message, mt=market_type, gen=generation: self._dispatch_ws_message(
                            mt,
                            message,
                            generation=gen,
                        ),
                    )
                    break
                except Exception:
                    continue
            for event_name, callback in (
                (
                    "connect",
                    lambda *args, mt=market_type, gen=generation: self._handle_ws_connect(
                        mt,
                        *args,
                        generation=gen,
                    ),
                ),
                (
                    "disconnect",
                    lambda *args, mt=market_type, gen=generation: self._handle_ws_disconnect(
                        mt,
                        *args,
                        generation=gen,
                    ),
                ),
                (
                    "error",
                    lambda *args, mt=market_type, gen=generation: self._handle_ws_error(
                        mt,
                        *args,
                        generation=gen,
                    ),
                ),
            ):
                try:
                    on_method(event_name, callback)
                except Exception:
                    continue
            self._attached_targets.add(market_type)
            return

        for attr_name in ("onmessage", "on_message"):
            if hasattr(target, attr_name):
                try:
                    setattr(
                        target,
                        attr_name,
                        lambda message, mt=market_type, gen=generation: self._dispatch_ws_message(
                            mt,
                            message,
                            generation=gen,
                        ),
                    )
                    self._attached_targets.add(market_type)
                    return
                except Exception:
                    continue

    def _dispatch_ws_message(
        self,
        market_type: str,
        message: Any,
        *,
        generation: int | None = None,
    ) -> None:
        if self._shutting_down or (
            generation is not None and generation != self._ws_generation
        ):
            return
        payload = self._normalize_ws_message(market_type, message)
        if not payload:
            return
        state = self._ws_state[market_type]
        payload['stream_session'] = f"{self._ws_generation}:{state.get('last_connected_at')}"
        state["last_message_at"] = datetime.now(timezone.utc).isoformat()
        state["state"] = "connected"
        self._update_subscription_state(payload)
        self._update_pending_subscription_acks(payload)
        # Futures v1.1 can send trial matches before the market opens. They
        # confirm socket activity but must not feed prices, bars or paper fills.
        if (
            market_type == "futopt"
            and payload.get("event") in {"data", "snapshot"}
            and self._coerce_bool(_object_field(payload.get("data"), "isTrial"))
        ):
            return
        for handler in list(self._message_handlers):
            try:
                handler(payload)
            except Exception as exc:
                log.warning("Fubon message handler failed: %s", exc)

    def _handle_ws_connect(
        self,
        market_type: str,
        *args,
        generation: int | None = None,
    ) -> None:
        if self._shutting_down or (
            generation is not None and generation != self._ws_generation
        ):
            return
        self._cancel_reconnect_timer(market_type)
        self.complete_ws_recovery_request(market_type)
        self._ws_reconnect_attempts[market_type] = 0
        self._ws_reconnect_last_error[market_type] = None
        connected_at = datetime.now(timezone.utc).isoformat()
        self._ws_reconnect_last_success_at[market_type] = connected_at
        self._ws_state[market_type].update(
            {
                "state": "connected",
                "last_connected_at": connected_at,
                "last_error_code": None,
                "last_error_category": None,
                "next_retry_at": None,
            }
        )
        self._ws_started_targets.add(market_type)
        log.info("Fubon %s websocket connected", market_type)

    def _handle_ws_disconnect(
        self,
        market_type: str,
        *args,
        generation: int | None = None,
    ) -> None:
        if generation is not None and generation != self._ws_generation:
            return
        self._ws_started_targets.discard(market_type)
        if self._shutting_down or not self.connected:
            log.info("Fubon %s websocket closed during shutdown", market_type)
            return
        pending = self._is_ws_recovery_pending(market_type)
        (log.debug if pending else log.warning)(
            "Fubon %s websocket disconnected: %s",
            market_type,
            args or "unknown",
        )
        error = next((arg for arg in args if arg is not None), "disconnected")
        safe_error = redact_sensitive_text(error)
        self._ws_reconnect_last_error[market_type] = safe_error
        self._ws_state[market_type].update(
            {
                "state": "degraded",
                "last_disconnect_at": datetime.now(timezone.utc).isoformat(),
                "last_error_code": _error_code(error),
                "last_error_category": classify_fubon_error(safe_error),
            }
        )
        self._schedule_reconnect_ws_target(market_type)

    def _handle_ws_error(
        self,
        market_type: str,
        *args,
        generation: int | None = None,
    ) -> None:
        if self._shutting_down or (
            generation is not None and generation != self._ws_generation
        ):
            return
        pending = self._is_ws_recovery_pending(market_type)
        (log.debug if pending else log.warning)(
            "Fubon %s websocket error: %s",
            market_type,
            args or "unknown",
        )
        error = next((arg for arg in args if arg is not None), "websocket error")
        category = classify_fubon_error(error)
        self._ws_state[market_type].update(
            {
                "state": "degraded",
                "last_error_code": _error_code(error),
                "last_error_category": category,
            }
        )
        if category == "session_invalid":
            self._invalidate_marketdata_session(
                f"Fubon {market_type} websocket authentication failed: {args or 'unknown'}"
            )
            return
        self._ws_reconnect_last_error[market_type] = redact_sensitive_text(args or "websocket error")
        self._schedule_reconnect_ws_target(market_type)

    def _reconnect_ws_target(self, market_type: str) -> bool:
        # Reusing fugle-marketdata's closed WebSocketApp can leave connect()
        # waiting forever and spawn unbounded run_forever threads. The owning
        # realtime pool must rebuild the complete SDK session instead.
        return self._request_ws_recovery(market_type)

    def force_reconnect_ws(self, market_type: str) -> bool:
        normalized = str(market_type or "").strip().lower()
        if normalized not in {"stock", "futopt"}:
            raise ValueError("market_type must be stock or futopt")
        self._cancel_reconnect_timer(normalized)
        try:
            return self._reconnect_ws_target(normalized)
        except Exception as exc:
            safe_error = redact_sensitive_text(exc)
            self._ws_reconnect_last_error[normalized] = safe_error
            log.warning(
                "Fubon %s manual websocket reconnect failed category=%s message=%s",
                normalized,
                classify_fubon_error(exc),
                safe_error,
            )
            self._schedule_reconnect_ws_target(normalized)
            return False

    def get_reconnect_status(self) -> dict[str, dict[str, Any]]:
        with self._ws_reconnect_lock:
            pending = {
                market_type: bool(self._ws_recovery_pending.get(market_type))
                or bool(
                    self._ws_reconnect_timers.get(market_type)
                    and self._ws_reconnect_timers[market_type].is_alive()
                )
                for market_type in ("stock", "futopt")
            }
        return {
            market_type: {
                **self._ws_state.get(market_type, {}),
                "attempts": int(self._ws_reconnect_attempts.get(market_type, 0)),
                "pending": bool(pending.get(market_type)),
                "last_error": self._ws_reconnect_last_error.get(market_type),
                "last_success_at": self._ws_reconnect_last_success_at.get(market_type),
                "session_generation": self._ws_generation,
                "subscription_count": sum(
                    1 for key in self._subscriptions if key.startswith(f"{market_type}:")
                ),
                "desired_subscription_count": sum(
                    1 for key in self._subscription_payloads if key.startswith(f"{market_type}:")
                ),
            }
            for market_type in ("stock", "futopt")
        }

    def _schedule_reconnect_ws_target(self, market_type: str) -> None:
        if not self.connected or self._shutting_down:
            return

        self._request_ws_recovery(market_type)

    def _run_scheduled_reconnect(self, market_type: str) -> None:
        # Kept as a compatibility entrypoint for callers/tests from older
        # versions. It only notifies the owner and never calls SDK connect().
        self._request_ws_recovery(market_type)

    def _request_ws_recovery(self, market_type: str) -> bool:
        normalized = str(market_type or "").strip().lower()
        if (
            normalized not in {"stock", "futopt"}
            or self._shutting_down
            or not self.connected
        ):
            return False

        with self._ws_reconnect_lock:
            if self._ws_recovery_pending.get(normalized):
                return True
            handler = self._ws_recovery_handler
            if handler is None:
                self._ws_state[normalized]["state"] = "degraded"
                self._ws_state[normalized]["next_retry_at"] = None
                return False
            self._ws_recovery_pending[normalized] = True

        self._ws_reconnect_attempts[normalized] = (
            self._ws_reconnect_attempts.get(normalized, 0) + 1
        )
        self._ws_state[normalized]["state"] = "recovery_pending"
        self._ws_state[normalized]["next_retry_at"] = None
        try:
            accepted = handler(normalized)
        except Exception as exc:
            safe_error = redact_sensitive_text(exc)
            self._ws_reconnect_last_error[normalized] = safe_error
            self.complete_ws_recovery_request(normalized)
            log.warning(
                "Fubon %s websocket recovery notification failed category=%s message=%s",
                normalized,
                classify_fubon_error(exc),
                safe_error,
            )
            return False
        if accepted is False:
            self.complete_ws_recovery_request(normalized)
            return False
        return True

    def _cancel_reconnect_timer(self, market_type: str, *, cancel_active: bool = True) -> None:
        with self._ws_reconnect_lock:
            timer = self._ws_reconnect_timers.pop(market_type, None)
        if timer and cancel_active:
            try:
                timer.cancel()
            except Exception:
                pass

    def _cancel_all_reconnect_timers(self) -> None:
        with self._ws_reconnect_lock:
            timers = list(self._ws_reconnect_timers.values())
            self._ws_reconnect_timers = {}
        for timer in timers:
            try:
                timer.cancel()
            except Exception:
                pass

    def _invalidate_marketdata_session(self, reason: str) -> None:
        if self._shutting_down:
            return
        log.warning("%s; marking Fubon marketdata session for reinitialization", reason)
        self.connected = False
        self._ws_started_targets.clear()
        self._attached_targets.clear()
        self._cancel_all_reconnect_timers()
        now = datetime.now(timezone.utc).isoformat()
        for state in self._ws_state.values():
            state.update(
                {
                    "state": "degraded",
                    "last_disconnect_at": now,
                    "last_error_category": "session_invalid",
                    "next_retry_at": None,
                }
            )
        self._best_effort_shutdown(self._ws_stock)
        self._best_effort_shutdown(self._ws_futopt)

    def _restore_ws_subscriptions(self, payloads: Dict[str, dict]) -> None:
        for key, payload in payloads.items():
            market_type, _, _, _ = self._split_subscription_key(key)
            symbol = payload.get("symbol")
            channel = payload.get("channel")
            if not symbol or not channel:
                continue
            after_hours = self._coerce_bool(payload.get("afterHours"))
            if market_type == "stock":
                self._subscribe(self._ws_stock, "stock", symbol, channel, force=True)
            elif market_type == "futopt":
                self._subscribe(
                    self._ws_futopt,
                    "futopt",
                    symbol,
                    channel,
                    force=True,
                    after_hours=after_hours,
                )

    def _subscribe(
        self,
        target,
        market_type: str,
        symbol: str,
        channel: str,
        *,
        force: bool = False,
        after_hours: bool = False,
    ) -> Optional[str]:
        if not target:
            return None
        key = self._subscription_key(market_type, symbol, channel, after_hours=after_hours)
        if key in self._subscriptions and not force:
            return self._subscriptions[key]
        if force:
            previous_id = self._subscriptions.pop(key, None)
            if previous_id:
                self._subscription_id_to_key.pop(previous_id, None)

        self._abandoned_subscriptions.discard(key)
        payload = {"channel": channel, "symbol": symbol}
        if market_type == "futopt" and after_hours:
            payload["afterHours"] = True
        result = self._call_ws_method(target, "subscribe", payload)
        self._subscription_payloads[key] = payload
        # The SDK can deliver the ACK from its own thread before subscribe()
        # returns. Preserve the remote ID already recorded by that callback.
        channel_id = self._subscriptions.setdefault(key, self._extract_subscription_id(result) or key)
        if channel_id != key:
            self._subscription_id_to_key[channel_id] = key
        return channel_id

    async def _subscribe_async(
        self,
        target,
        market_type: str,
        symbol: str,
        channel: str,
        *,
        force: bool = False,
        after_hours: bool = False,
        timeout: float = 2.5,
    ) -> Optional[str]:
        if not target:
            return None
        key = self._subscription_key(market_type, symbol, channel, after_hours=after_hours)
        # A local key is only a placeholder while the remote ACK is pending.
        if key in self._subscriptions and self._subscriptions[key] != key and not force:
            return self._subscriptions[key]

        loop = asyncio.get_running_loop()
        generation = self._ws_generation
        ack_future: asyncio.Future[str] = loop.create_future()
        pending = self._pending_subscription_acks.setdefault(key, [])
        pending.append(ack_future)

        channel_id = None
        try:
            channel_id = self._subscribe(
                target,
                market_type,
                symbol,
                channel,
                force=force,
                after_hours=after_hours,
            )
            if channel_id and channel_id != key:
                if not ack_future.done():
                    ack_future.set_result(channel_id)
            return await asyncio.wait_for(ack_future, timeout=max(float(timeout or 0), 0.1))
        except (Exception, asyncio.CancelledError):
            if (channel_id and generation == self._ws_generation
                    and not any(waiter is not ack_future and not waiter.done() for waiter in pending)):
                self._unsubscribe(target, market_type, symbol, channel, after_hours=after_hours)
            raise
        finally:
            self._discard_pending_subscription_ack(key, ack_future)

    def _unsubscribe(
        self,
        target,
        market_type: str,
        symbol: str,
        channel: str,
        *,
        after_hours: bool = False,
    ) -> None:
        key = self._subscription_key(market_type, symbol, channel, after_hours=after_hours)
        if self._subscriptions.get(key) == key:
            self._abandoned_subscriptions.add(key)
        channel_id = self._subscriptions.pop(key, None)
        self._subscription_payloads.pop(key, None)
        if channel_id:
            self._subscription_id_to_key.pop(channel_id, None)
        if not channel_id or not target or channel_id == key:
            return
        try:
            self._call_ws_method(target, "unsubscribe", {"id": channel_id})
        except WebSocketConnectionClosedException:
            # The subscription belongs to the closed connection. Local state
            # is already released; there is no remote subscription to cancel.
            log.debug("Ignored unsubscribe on a closed %s websocket", market_type)

    def _update_subscription_state(self, message: dict) -> None:
        event = str(message.get("event") or "").strip().lower()
        if event not in {"subscribed", "unsubscribed"}:
            return
        market_type = str(message.get("market_type") or "stock")
        data = message.get("data")
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol")
            channel = item.get("channel")
            channel_id = self._extract_subscription_id(item)
            if not symbol or not channel:
                continue
            key = self._resolve_subscription_key_for_ack(market_type, str(symbol), str(channel), item)
            if event == "subscribed":
                if key in self._abandoned_subscriptions:
                    # Never resurrect a timed-out lease when another socket
                    # may already own the contract. Release its remote ID.
                    if channel_id:
                        target = self._ws_futopt if market_type == "futopt" else self._ws_stock
                        try:
                            self._call_ws_method(target, "unsubscribe", {"id": channel_id})
                        except Exception as exc:
                            log.warning("Late ACK cleanup failed (%s)", type(exc).__name__)
                    continue
                self._subscription_payloads.setdefault(key, {"channel": channel, "symbol": symbol})
                if key.endswith(":afterhours"):
                    self._subscription_payloads[key]["afterHours"] = True
                if channel_id:
                    self._subscriptions[key] = channel_id
                    self._subscription_id_to_key[channel_id] = key
                else:
                    self._subscriptions.setdefault(key, key)
                continue

            resolved_key = self._subscription_id_to_key.pop(channel_id, None) if channel_id else None
            lease_key = resolved_key or key
            if channel_id and self._subscriptions.get(lease_key) != channel_id:
                # A delayed unsubscribe reply belongs to an older lease.
                continue
            self._subscriptions.pop(lease_key, None)
            self._subscription_payloads.pop(lease_key, None)

    def _update_pending_subscription_acks(self, message: dict) -> None:
        event = str(message.get("event") or "").strip().lower()
        market_type = str(message.get("market_type") or "stock")
        if event == "subscribed":
            data = message.get("data")
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                symbol = item.get("symbol")
                channel = item.get("channel")
                channel_id = self._extract_subscription_id(item)
                if not symbol or not channel:
                    continue
                key = self._resolve_subscription_key_for_ack(market_type, str(symbol), str(channel), item)
                for future in list(self._pending_subscription_acks.get(key, [])):
                    self._complete_subscription_ack(future, str(channel_id or key))
            return

        if event != "error":
            return

        data = message.get("data")
        message_text = ""
        if isinstance(data, dict):
            message_text = str(data.get("message") or data.get("detail") or "").strip()
        error = RuntimeError(message_text or "Fubon realtime subscription failed")
        for key, futures in list(self._pending_subscription_acks.items()):
            if key.startswith(f"{market_type}:"):
                for future in list(futures):
                    self._complete_subscription_ack(future, error)

    @staticmethod
    def _complete_subscription_ack(future: asyncio.Future[str], result: str | Exception) -> None:
        def complete() -> None:
            if future.done():
                return
            if isinstance(result, Exception):
                future.set_exception(result)
            else:
                future.set_result(result)

        try:
            future.get_loop().call_soon_threadsafe(complete)
        except RuntimeError:
            # The listener may be stopping when the SDK delivers its last ACK.
            pass

    def _discard_pending_subscription_ack(self, key: str, future: asyncio.Future[str]) -> None:
        futures = self._pending_subscription_acks.get(key)
        if not futures:
            return
        self._pending_subscription_acks[key] = [item for item in futures if item is not future and not item.done()]
        if not self._pending_subscription_acks[key]:
            self._pending_subscription_acks.pop(key, None)

    @staticmethod
    def _normalize_ws_message(market_type: str, message: Any) -> Optional[dict]:
        payload = message
        if isinstance(message, str):
            try:
                payload = json.loads(message)
            except json.JSONDecodeError:
                payload = {"event": "message", "data": {"raw": message}}
        if not isinstance(payload, dict):
            return None
        normalized = dict(payload)
        normalized.setdefault("market_type", market_type)
        return normalized

    @staticmethod
    def _subscription_key(market_type: str, symbol: str, channel: str, *, after_hours: bool = False) -> str:
        suffix = ":afterhours" if market_type == "futopt" and after_hours else ""
        return f"{market_type}:{symbol}:{channel}{suffix}"

    def _subscription_key_candidates(
        self,
        market_type: str,
        symbol: str,
        channel: str,
        *,
        after_hours: bool | None = None,
    ) -> list[str]:
        if market_type != "futopt":
            return [self._subscription_key(market_type, symbol, channel)]
        if after_hours is not None:
            return [self._subscription_key(market_type, symbol, channel, after_hours=after_hours)]
        return [
            self._subscription_key(market_type, symbol, channel),
            self._subscription_key(market_type, symbol, channel, after_hours=True),
        ]

    def _resolve_subscription_key_for_ack(self, market_type: str, symbol: str, channel: str, item: dict) -> str:
        raw_after_hours = item.get("afterHours")
        explicit_after_hours = None if raw_after_hours is None else self._coerce_bool(raw_after_hours)
        candidates = self._subscription_key_candidates(
            market_type,
            symbol,
            channel,
            after_hours=explicit_after_hours,
        )
        for key in candidates:
            if key in self._pending_subscription_acks:
                return key
        for key in candidates:
            if key in self._subscriptions or key in self._subscription_payloads:
                return key
        for key in candidates:
            if key in self._abandoned_subscriptions:
                return key
        return candidates[0]

    @staticmethod
    def _split_subscription_key(key: str) -> tuple[str, str, str, bool]:
        parts = str(key).split(":")
        if len(parts) < 3:
            return "stock", "", "", False
        return parts[0], parts[1], parts[2], len(parts) > 3 and parts[3] == "afterhours"

    @staticmethod
    def _coerce_bool(value: Any) -> bool:
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "y"}
        return bool(value)

    @staticmethod
    def _call_ws_method(target, method_name: str, payload: dict):
        method = getattr(target, method_name, None)
        if not callable(method):
            return None
        return method(payload)

    @staticmethod
    def _extract_subscription_id(result: Any) -> Optional[str]:
        if isinstance(result, dict):
            value = result.get("id") or result.get("channel_id")
            return str(value) if value else None
        if result:
            return str(result)
        return None

    def _start_ws_target(self, target, market_type: str) -> bool:
        if self._shutting_down or not target:
            return False
        self._attach_message_handlers()
        if market_type in self._ws_started_targets:
            return True

        for method_name in ("connect", "start"):
            method = getattr(target, method_name, None)
            if not callable(method):
                continue
            self._ws_started_targets.add(market_type)
            timeout_timer = None
            if method_name == "connect":
                timeout_timer = threading.Timer(
                    self._WS_CONNECT_TIMEOUT_SECONDS,
                    lambda ws=target, mt=market_type: self._abort_stalled_ws_connect(ws, mt),
                )
                timeout_timer.daemon = True
                timeout_timer.start()
            try:
                method()
                return True
            except Exception as exc:
                message = str(exc).strip().lower()
                if "socket is already opened" in message:
                    log.info("Fubon %s websocket already running", market_type)
                    return True
                self._ws_started_targets.discard(market_type)
                log.warning(
                    "Fubon %s websocket %s failed: %s",
                    market_type,
                    method_name,
                    redact_sensitive_text(exc),
                )
                return False
            finally:
                if timeout_timer is not None:
                    timeout_timer.cancel()
        self._ws_started_targets.add(market_type)
        return True

    def _abort_stalled_ws_connect(self, target, market_type: str) -> None:
        """Release fugle-marketdata's unbounded authentication wait safely."""
        if self._shutting_down or market_type not in self._ws_started_targets:
            return
        auth_status = getattr(target, "auth_status", None)
        terminal_status = getattr(type(auth_status), "UNAUTHENTICATED", None)
        if auth_status is None or terminal_status is None or auth_status == terminal_status:
            return
        self._best_effort_shutdown(target)
        try:
            target.error = TimeoutError(f"Fubon {market_type} websocket connect timed out")
            target.auth_status = terminal_status
        except Exception:
            return

    @staticmethod
    def _best_effort_shutdown(target) -> None:
        if target is None:
            return
        for method_name in ("disconnect", "close", "stop", "logout"):
            method = getattr(target, method_name, None)
            if callable(method):
                try:
                    method()
                except Exception:
                    pass


async def test_fubon_login(account: dict) -> dict:
    manager = FubonSDKManager()
    targets = ()
    try:
        targets = await run_io('market-connect', manager._login_sync, account)
        return {"success": True, "message": "連線測試成功"}
    except Exception as exc:
        return {
            "success": False,
            "message": redact_sensitive_text(exc, secrets=secret_values_from_account(account)),
        }
    finally:
        for target in targets:
            manager._best_effort_shutdown(target)
        manager.shutdown()
