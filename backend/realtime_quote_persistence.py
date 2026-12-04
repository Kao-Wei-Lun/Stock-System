"""Non-blocking, coalescing persistence for realtime quote snapshots."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from data_fetcher import normalize_ticker
from quote_session import merge_quote_updates
from realtime_performance import realtime_performance_metrics


@dataclass(frozen=True)
class _PendingQuote:
    enqueued_at: float
    payload: dict
    attempts: int = 0
    retry_at: float = 0.0


class RealtimeQuotePersistenceBuffer:
    """Bounded per-ticker latest-state buffer flushed outside the broadcast path."""

    def __init__(
        self,
        persist_quote: Callable[[dict], Awaitable[Any]],
        *,
        flush_interval_ms: int = 500,
        capacity: int = 500,
        logger: logging.Logger | None = None,
        performance_metrics=None,
    ) -> None:
        self._persist_quote = persist_quote
        self.flush_interval_seconds = max(0.25, min(2.0, int(flush_interval_ms) / 1000))
        self.capacity = max(1, int(capacity))
        self._log = logger or logging.getLogger(__name__)
        self._metrics = performance_metrics or realtime_performance_metrics
        self._pending: OrderedDict[str, _PendingQuote] = OrderedDict()
        self._event = asyncio.Event()
        self._lock = asyncio.Lock()
        self._flush_lock = asyncio.Lock()
        self._worker: asyncio.Task | None = None
        self._closing = False
        self._coalesced_since_flush = 0
        self._dropped_since_flush = 0
        self._persisted = 0
        self._failures = 0
        self._last_error: str | None = None
        self._consecutive_failures = 0
        self._inflight_retries = 0
        self._last_failure_at: str | None = None
        self._last_success_at: str | None = None
        self._next_warning_at = 0.0

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def status(self) -> dict:
        return {
            "running": bool(self._worker and not self._worker.done()),
            "closing": self._closing,
            "pending": len(self._pending),
            "capacity": self.capacity,
            "flush_interval_ms": round(self.flush_interval_seconds * 1000),
            "persisted": self._persisted,
            "failures": self._failures,
            "last_error": self._last_error,
            "consecutive_failures": self._consecutive_failures,
            "pending_retries": self._count_retries(),
            "last_failure_at": self._last_failure_at,
            "last_success_at": self._last_success_at,
            "degraded": self._consecutive_failures >= 3,
        }

    def _count_retries(self) -> int:
        return self._inflight_retries + sum(item.attempts > 0 for item in self._pending.values())

    async def enqueue(self, quote: dict | None) -> bool:
        if not quote or self._closing:
            return False
        ticker = normalize_ticker(quote.get("ticker"))
        if not ticker:
            return False
        payload = dict(quote)
        payload["ticker"] = ticker

        async with self._lock:
            existing = self._pending.get(ticker)
            if existing:
                self._pending[ticker] = replace(existing, payload=merge_quote_updates(existing.payload, payload) or payload)
                self._pending.move_to_end(ticker)
                self._coalesced_since_flush += 1
            else:
                if len(self._pending) >= self.capacity:
                    self._pending.popitem(last=False)
                    self._dropped_since_flush += 1
                self._pending[ticker] = _PendingQuote(time.perf_counter(), payload)
            self._event.set()
            self._ensure_worker()
        return True

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="quantvision:quote-persistence")

    async def _take_pending(self, respect_backoff: bool) -> tuple[list[_PendingQuote], int, int]:
        async with self._lock:
            now = time.perf_counter()
            items = [self._pending.pop(ticker) for ticker, item in tuple(self._pending.items())
                     if not respect_backoff or item.retry_at <= now]
            if not self._pending:
                self._event.clear()
            if not items:
                return [], 0, 0
            coalesced = self._coalesced_since_flush
            dropped = self._dropped_since_flush
            self._coalesced_since_flush = 0
            self._dropped_since_flush = 0
            return items, coalesced, dropped

    async def _requeue(self, items: list[_PendingQuote]) -> None:
        async with self._lock:
            for item in items:
                ticker = item.payload["ticker"]
                newer = self._pending.get(ticker)
                if newer:
                    item = replace(item, payload=merge_quote_updates(item.payload, newer.payload) or newer.payload)
                elif len(self._pending) >= self.capacity:
                    self._dropped_since_flush += 1
                    continue
                self._pending[ticker] = item
            if self._pending:
                self._event.set()

    async def flush_once(self, *, respect_backoff: bool = False) -> int:
        async with self._flush_lock:
            items, coalesced, dropped = await self._take_pending(respect_backoff)
            remaining = iter(items)
            retry: list[_PendingQuote] = []
            self._inflight_retries = sum(item.attempts > 0 for item in items)
            saved = 0
            failed = 0
            try:
                for item in remaining:
                    try:
                        await self._persist_quote(item.payload)
                    except asyncio.CancelledError:
                        retry.append(item)
                        raise
                    except Exception as exc:
                        failed += 1
                        self._failures += 1
                        self._last_error = str(exc)[:500]
                        self._last_failure_at = datetime.now(timezone.utc).isoformat()
                        attempts = item.attempts + 1
                        delay = min(15.0, max(1.0, self.flush_interval_seconds * 2 ** min(attempts, 5)))
                        retry.append(replace(item, attempts=attempts, retry_at=time.perf_counter() + delay))
                    else:
                        saved += 1
                        self._persisted += 1
                        self._last_success_at = datetime.now(timezone.utc).isoformat()
                        self._metrics.record_persistence_flush(
                            (time.perf_counter() - item.enqueued_at) * 1000,
                            coalesced=coalesced,
                            dropped=dropped,
                        )
                        coalesced = dropped = 0
            finally:
                retry.extend(remaining)
                if retry:
                    await self._requeue(retry)
                self._inflight_retries = 0
                self._coalesced_since_flush += coalesced
                self._dropped_since_flush += dropped
                self._record_flush_result(saved, failed, len(items))
            return saved

    def _record_flush_result(self, saved: int, failed: int, total: int) -> None:
        if failed:
            self._consecutive_failures += 1
            now = time.perf_counter()
            if now >= self._next_warning_at:
                self._log.warning("Realtime quote persistence failed for %s/%s quotes; retries backed off: %s",
                                  failed, total, self._last_error)
                self._next_warning_at = now + 60
        elif saved and not self._count_retries():
            self._consecutive_failures = 0
            self._last_error = None

    async def _run(self) -> None:
        try:
            while True:
                await self._event.wait()
                if not self._closing:
                    await asyncio.sleep(self.flush_interval_seconds)
                await self.flush_once(respect_backoff=not self._closing)
                if self._closing:
                    break
        except asyncio.CancelledError:
            raise
        finally:
            self._worker = None

    async def shutdown(self, timeout_seconds: float = 5.0) -> None:
        self._closing = True
        self._event.set()
        worker = self._worker
        if worker is None:
            return
        try:
            await asyncio.wait_for(worker, timeout=max(0.1, timeout_seconds))
        except asyncio.TimeoutError:
            self._log.warning("Realtime quote persistence shutdown timed out with %s pending quotes", len(self._pending))
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass
