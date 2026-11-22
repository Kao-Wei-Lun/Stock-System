"""Background task services used by the API lifespan and scheduler."""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from data_fetcher import normalize_ticker


def _merge_market_quote(existing: dict | None, incoming: dict | None) -> dict | None:
    if not incoming and not existing:
        return None

    merged = dict(existing or {})
    source = dict(incoming or {})
    incoming_ticker = normalize_ticker(source.get("ticker")) if source.get("ticker") else None
    if incoming_ticker:
        merged["ticker"] = incoming_ticker

    for key, value in source.items():
        if key == "ticker":
            continue
        if value is None:
            continue
        if key == "name" and merged.get("name") and incoming_ticker and str(value).upper() == incoming_ticker.upper():
            continue
        if key in {"bids", "asks"} and not value:
            continue
        merged[key] = value

    return merged


@dataclass(slots=True)
class BackgroundTaskService:
    db: Any
    fetcher: Any
    quote_provider: Any
    macro_snapshot_provider: Any
    market_event_provider: Any
    news_provider: Any
    startup_download_tickers: list[str]
    startup_download_delay_seconds: float
    latest_data_sync_period: str
    latest_data_sync_interval: str
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger(__name__))
    _tracked_sync_lock: asyncio.Lock = field(init=False, repr=False)
    _macro_checked_at: float = field(default=-3600, init=False, repr=False)
    _macro_task: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._tracked_sync_lock = asyncio.Lock()

    async def get_tracked_sync_tickers(self) -> list[str]:
        groups = await self.db.get_watchlist_groups()
        tickers = [
            normalize_ticker(item["ticker"])
            for group in groups
            for item in group.get("items", [])
            if item.get("ticker")
        ]
        if not tickers:
            return list(self.startup_download_tickers)
        return list(dict.fromkeys(tickers))

    async def sync_tracked_market_data(
        self,
        period: str | None = None,
        interval: str | None = None,
        reason: str = "manual",
    ) -> dict:
        normalized_period = (period or self.latest_data_sync_period).lower()
        normalized_interval = (interval or self.latest_data_sync_interval).lower()
        tickers = await self.get_tracked_sync_tickers()

        async with self._tracked_sync_lock:
            self.logger.info(
                "Tracked market sync started: reason=%s tickers=%s period=%s interval=%s",
                reason,
                len(tickers),
                normalized_period,
                normalized_interval,
            )
            successes = []
            failures = []
            quote_failures = []
            total_rows = 0
            for index, ticker in enumerate(tickers):
                try:
                    synced = await self.fetcher.fetch_and_store(
                        ticker,
                        period=normalized_period,
                        interval=normalized_interval,
                        include_info=False,
                    )
                    total_rows += synced
                    quote_synced = False
                    quote_error = None
                    try:
                        quote_synced = bool(await self.fetch_and_store_quote_snapshot(ticker))
                        if not quote_synced:
                            quote_error = "provider returned no quote"
                    except Exception as exc:
                        quote_error = str(exc)
                    if quote_error:
                        quote_failures.append({"ticker": ticker, "message": quote_error})
                        self.logger.warning(
                            "Tracked quote sync failed for %s (%s): %s",
                            ticker,
                            reason,
                            quote_error,
                        )
                    successes.append({
                        "ticker": ticker,
                        "synced": synced,
                        "quote_synced": quote_synced,
                    })
                    await self.db.log_sync(
                        ticker,
                        "success",
                        synced,
                        f"{reason}:{normalized_period}/{normalized_interval}",
                    )
                except Exception as exc:
                    message = str(exc)
                    failures.append({"ticker": ticker, "message": message})
                    await self.db.log_sync(ticker, "error", 0, f"{reason}:{message[:500]}")
                    self.logger.warning("Tracked sync failed for %s (%s): %s", ticker, reason, exc)
                if index < len(tickers) - 1:
                    await asyncio.sleep(self.startup_download_delay_seconds)

            self.logger.info(
                "Tracked market sync finished: reason=%s success=%s failure=%s rows=%s",
                reason,
                len(successes),
                len(failures),
                total_rows,
            )
            return {
                "reason": reason,
                "period": normalized_period,
                "interval": normalized_interval,
                "tickers": tickers,
                "success_count": len(successes),
                "failure_count": len(failures),
                "quote_success_count": sum(1 for item in successes if item["quote_synced"]),
                "quote_failure_count": len(quote_failures),
                "total_rows": total_rows,
                "results": successes,
                "failures": failures,
                "quote_failures": quote_failures,
            }

    async def fetch_and_store_quote_snapshot(self, ticker: str) -> dict | None:
        ticker = normalize_ticker(ticker)
        quote = await self.quote_provider.fetch_quote(ticker)
        if not quote:
            return None
        return await self.store_realtime_quote(quote)

    async def store_realtime_quote(self, quote: dict | None) -> dict | None:
        if not quote:
            return None

        ticker = normalize_ticker(quote.get("ticker"))
        if not ticker:
            return None

        incoming = dict(quote)
        incoming["ticker"] = ticker
        existing = await self.db.get_market_quote(ticker)
        merged = _merge_market_quote(existing, incoming)
        if not merged:
            return None
        return await self.db.upsert_market_quote(merged)

    async def persist_realtime_quote(self, quote: dict | None) -> dict | None:
        """Persist an already coalesced snapshot without adding a read-before-write query."""
        if not quote:
            return None
        incoming = dict(quote)
        incoming["ticker"] = normalize_ticker(incoming.get("ticker"))
        if not incoming["ticker"]:
            return None
        return await self.db.upsert_market_quote(incoming)

    async def sync_market_intelligence_snapshot(self, reason: str = "manual") -> dict:
        from market_news_service import market_news_service
        import time
        # Dispatch frequently; each source owns its TTL/backoff. The legacy macro
        # snapshot keeps its hourly cadence instead of multiplying provider load.
        market_news_service.request_refresh()
        refresh_task = market_news_service._task
        macro_items = []
        if (self._macro_task is None or self._macro_task.done()) and time.monotonic() - self._macro_checked_at >= 3600:
            self._macro_checked_at = time.monotonic()
            self._macro_task = asyncio.create_task(self.macro_snapshot_provider.sync_macro_snapshots(), name='macro-snapshot-refresh')
            self._macro_task.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
        macro_status = 'not_started'
        if self._macro_task is not None:
            try:
                # Never let slow macro quotes prevent the next news dispatch.
                # Shield retains the one real task; no duplicate request after timeout.
                macro_items = await asyncio.wait_for(asyncio.shield(self._macro_task), timeout=2)
                macro_status = 'available'
            except TimeoutError:
                macro_status = 'running'
            except Exception as exc:
                macro_status = 'failed'
                self.logger.warning('Macro snapshot failed: %s', type(exc).__name__)
        summary = await refresh_task
        return {
            "reason": reason,
            "macro_count": len(macro_items),
            "macro_status": macro_status,
            "scope": "market_wide",
            "counts": summary.get('run_counts', {}),
            "source_status": summary['status'],
        }

    async def fetch_startup_history_for_ticker(self, ticker: str) -> int:
        return await self.fetcher.fetch_and_store(ticker, period="2y", include_info=False)
