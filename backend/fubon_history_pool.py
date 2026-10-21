"""Read-only history routing; multiple keys never imply multiplied quota."""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict


def is_rate_limited(error: Exception) -> bool:
    status = getattr(error, "status_code", None) or getattr(error, "status", None)
    text = str(error).lower().replace(" ", "")
    return str(status) == "429" or any(
        token in text for token in ("ratelimit", "status:429", 'statuscode":429')
    )


class StockCandleBudget:
    """One process-wide budget for all stock candle callers sharing accounts."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._next_at = 0.0
        self._cooldown_until = 0.0
        self.rate_limit_count = 0

    @property
    def cooldown_seconds(self):
        return max(0.0, self._cooldown_until - time.monotonic())

    async def run(self, request):
        async with self._lock:
            delay = max(self._next_at, self._cooldown_until) - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            # Reserve failed calls too. Cancellation while waiting issues no request.
            self._next_at = time.monotonic() + 1.1
            try:
                return await request()
            except Exception as exc:
                if is_rate_limited(exc):
                    # Official guidance: wait a minute after 429. Do not evade a
                    # potentially shared quota by switching credentials immediately.
                    self._cooldown_until = time.monotonic() + 60.0
                    self.rate_limit_count += 1
                raise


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
            "mode": "round_robin_shared_budget",
            "connected_account_count": len(managers),
            "minimum_interval_seconds": 1.1,
            "quota_multiplier": 1,
            "cooldown_seconds": round(self.budget.cooldown_seconds, 1),
            "rate_limit_count": self.budget.rate_limit_count,
            "accounts": [
                {"account_id": key, **self._counts.get(key, {"requests": 0, "successes": 0, "failures": 0}),
                 "cooldown_seconds": round(max(0, self._blocked.get(key, 0) - time.monotonic()), 1)}
                for key in managers
            ],
        }

    async def fetch_stock_historical_candles(self, symbol, **kwargs):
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
                    result = await manager.fetch_stock_historical_candles(symbol, **kwargs)
                    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                        raise RuntimeError("Fubon history response temporarily unavailable")
                except Exception as exc:
                    self._counts[key]["failures"] += 1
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
