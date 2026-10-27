"""Read-only history routing; multiple keys never imply multiplied quota."""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from contextvars import ContextVar
from history_diagnostics import failure_details, safe_context, cancellation_category

HISTORY_PROBE_PHASE = ContextVar("history_probe_phase", default=None)


def is_rate_limited(error: Exception) -> bool:
    return failure_details(error)['error_category'] == 'rate_limited'


class StockCandleBudget:
    """One process-wide budget for all stock candle callers sharing accounts."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._next_at = 0.0
        self._cooldown_until = 0.0
        self.rate_limit_count = 0
        self._account_next = {}
        self._last_at = 0.0
        self._factor = 1
        self._lease_until = 0.0
        self._lease_accounts = frozenset()
        self.observer = None
        self.acceleration_guard = None
        self._operations = {}

    @property
    def factor(self):
        if self._factor > 1 and (time.monotonic() >= self._lease_until
                               or (self.acceleration_guard and not self.acceleration_guard())):
            self.reset()
        return self._factor

    def reset(self):
        self._factor = 1
        self._lease_until = 0.0
        self._lease_accounts = frozenset()
        self._next_at = max(self._next_at, self._last_at + 1.1)

    def accelerate(self, account_ids, *, seconds):
        accounts = frozenset(account_ids)
        if len(accounts) < 2 or self.cooldown_seconds > 0 or not 0 < seconds <= 86400:
            raise ValueError("History acceleration requires multiple ready accounts and no cooldown")
        self._lease_accounts = accounts
        self._lease_until = time.monotonic() + seconds
        self._factor = 2  # Only this bounded tier is supported by the experiment.

    @property
    def cooldown_seconds(self):
        return max(0.0, self._cooldown_until - time.monotonic())

    async def run(self, request, *, account_id=None, operation="stock candles"):
        state = {'dispatched':False,'started':time.monotonic(),'caller_cancelled':False}
        task = asyncio.create_task(self._run_request(request, state, account_id=account_id, operation=operation))
        self._operations[task] = state
        def finished(done):
            self._operations.pop(done, None)
            if not done.cancelled():
                done.exception()  # Retrieve an abandoned caller's SDK exception.
        task.add_done_callback(finished)
        try:
            # Cancelling an asyncio waiter cannot stop a synchronous SDK thread.
            # Keep the shared lock until the actual request finishes, not until
            # the UI/collector's timeout expires; no detached duplicate dispatch.
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            state['caller_cancelled'] = True
            if not state['dispatched']:
                task.cancel()  # Waiting for quota is still safely cancellable.
            self.reset()
            if self.observer is not None:
                self.observer({'event_kind':'caller_cancelled' if state['dispatched'] else 'queue_cancelled',
                               'account_id':account_id,'operation':operation,'started':state['started'],
                               'elapsed_seconds':round(time.monotonic()-state['started'],4),
                               'outcome':'cancelled','error_category':cancellation_category(),'http_status':None,
                               'factor':self.factor,'phase':HISTORY_PROBE_PHASE.get(),**safe_context()})
            raise

    def activity(self):
        active = [v for v in self._operations.values() if v['dispatched']]
        return {'inflight_requests':len(active),
                'queued_requests':len(self._operations)-len(active),
                'abandoned_inflight_requests':sum(v['caller_cancelled'] for v in active),
                'oldest_inflight_seconds':round(max((time.monotonic()-v['started'] for v in active),default=0),1)}

    async def _run_request(self, request, state, *, account_id, operation):
        async with self._lock:
            if self.factor > 1 and account_id not in self._lease_accounts:
                self.reset()
            while True:
                factor = self.factor  # Expired leases restore the conservative gap.
                delay = max(self._next_at, self._cooldown_until,
                            self._account_next.get(account_id, 0)) - time.monotonic()
                if delay <= 0:
                    break
                await asyncio.sleep(delay)
            # Reserve failed calls too. Cancellation while waiting issues no request.
            started = time.monotonic()
            state.update(dispatched=True, started=started)
            self._last_at = started
            self._next_at = started + 1.1 / factor
            self._account_next[account_id] = started + 1.1
            outcome = "success"
            details = {'error_category': 'none', 'http_status': None}
            try:
                result = await request()
                if result is None:
                    outcome = "unavailable"
                    details['error_category'] = 'unavailable'
                    self.reset()
                return result
            except asyncio.CancelledError:
                outcome = "cancelled"
                details['error_category'] = 'caller_cancelled'
                self.reset()
                raise
            except Exception as exc:
                outcome = "error"
                details = failure_details(exc)
                self.reset()
                if is_rate_limited(exc):
                    # Official guidance: wait a minute after 429. Do not evade a
                    # potentially shared quota by switching credentials immediately.
                    self._cooldown_until = time.monotonic() + 60.0
                    self.rate_limit_count += 1
                    outcome = "rate_limited"
                raise
            finally:
                if self.observer is not None:
                    # Observers receive no SDK error text, credentials or quotes.
                    self.observer({"account_id": account_id, "operation": operation,
                                   "started": started, "elapsed_seconds": round(time.monotonic()-started, 4),
                                   "outcome": outcome, "factor": factor,
                                   **details, **safe_context(),
                                   'event_kind': 'request_completed',
                                   "phase": HISTORY_PROBE_PHASE.get()})


class FubonHistoryPool:
    """Round-robin over existing enabled sessions, with bounded failure routing."""

    def __init__(self, managers, budget: StockCandleBudget):
        self._managers = managers
        self.budget = budget
        self._lock = asyncio.Lock()
        self._last_account = None
        self._blocked = {}
        self._counts = defaultdict(lambda: {"requests": 0, "successes": 0, "failures": 0})

    def _connected(self):
        # Re-read on every dispatch: account reload/removal must not leave a stale
        # list of credentials in the history worker. Deduplicate manager aliases.
        result, seen = {}, set()
        for account_id, manager in sorted(self._managers().items()):
            if manager.connected and id(manager) not in seen:
                result[account_id] = manager
                seen.add(id(manager))
        return result

    @property
    def connected(self):
        return bool(self._connected())

    def status(self):
        managers = self._connected()
        return {
            "mode": "round_robin_shared_budget" if self.budget.factor == 1 else "round_robin_observed_2x",
            "connected_account_count": len(managers),
            "minimum_interval_seconds": 1.1 / self.budget.factor,
            "per_account_minimum_interval_seconds": 1.1,
            "quota_multiplier": self.budget.factor,
            "cooldown_seconds": round(self.budget.cooldown_seconds, 1),
            "rate_limit_count": self.budget.rate_limit_count,
            "request_activity": self.budget.activity(),
            "accounts": [
                {"account_id": key, **self._counts.get(key, {"requests": 0, "successes": 0, "failures": 0}),
                 "cooldown_seconds": round(max(0, self._blocked.get(key, 0) - time.monotonic()), 1)}
                for key in managers
            ],
        }

    async def fetch_stock_historical_candles(self, symbol, **kwargs):
        return await self._fetch('fetch_stock_historical_candles',symbol,**kwargs)

    async def fetch_stock_research_reference(self,kind,**kwargs):
        if kind not in ('ticker','dividends','capital_changes'):raise ValueError('unsupported_reference_kind')
        return await self._fetch('fetch_stock_research_reference',kind,**kwargs)

    async def _fetch(self,method,argument,**kwargs):
        from fubon_provider import classify_fubon_error

        # Serial admission is intentional while independent quotas are unverified.
        # Concurrent sync jobs still share fair routing and cannot multiply rates.
        async with self._lock:
            tried = set()
            last_error = None
            while True:
                managers = self._connected()
                candidates = [key for key in managers if key not in tried
                              and self._blocked.get(key, 0) <= time.monotonic()]
                if not candidates:
                    raise RuntimeError("Fubon history accounts unavailable or cooling down") from last_error
                later = [key for key in candidates if self._last_account is None or key > self._last_account]
                key = (later or candidates)[0]
                self._last_account = key
                tried.add(key)
                self._counts[key]["requests"] += 1
                manager = managers[key]
                manager.stock_candle_budget = self.budget
                try:
                    result = await getattr(manager,method)(argument, **kwargs)
                    if not isinstance(result, dict) or ((method=='fetch_stock_historical_candles' or argument!='ticker') and not isinstance(result.get("data"), list)):
                        raise RuntimeError("Fubon history response temporarily unavailable")
                except Exception as exc:
                    self._counts[key]["failures"] += 1
                    if HISTORY_PROBE_PHASE.get() is not None:
                        raise  # Experiments must not hide failures with failover.
                    if is_rate_limited(exc):
                        raise  # shared limiter has already imposed the global wait
                    category = classify_fubon_error(exc)
                    # 400/404 and unknown errors belong to the request, not account
                    # health. Preserve the caller's existing missing-data handling.
                    if category not in {"transient", "session_invalid", "configuration_error"}:
                        raise
                    self._blocked[key] = time.monotonic() + 60.0
                    last_error = exc
                    continue
                self._counts[key]["successes"] += 1
                return result
