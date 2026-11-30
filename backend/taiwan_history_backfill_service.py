from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Dict, Iterable, List, Optional

from data_fetcher import normalize_ticker
from fubon_symbols import fubon_market_to_ticker
from history_diagnostics import history_context


SUPPORTED_HISTORY_INTERVALS = {"1d", "1wk", "1mo"}
DEFAULT_HISTORY_START_DATE = date(2010, 1, 1)
TAIWAN_MARKETS = ("TSE", "OTC")
SCHEDULED_GAP_CHECKS = {'startup-tw-daily-gap-check', 'scheduled-tw-daily-gap-check', 'scheduled-tw-daily-gap-retry'}
PUBLICATION_CHECK_TICKERS = {'2330.TW', '2317.TW', '8069.TWO'}


def _normalize_intervals(intervals: Iterable[str] | str | None) -> tuple[str, ...]:
    if intervals is None:
        return ("1d", "1wk", "1mo")
    source = intervals.split(",") if isinstance(intervals, str) else list(intervals)
    normalized = []
    for item in source:
        value = str(item or "").strip().lower()
        if value in SUPPORTED_HISTORY_INTERVALS and value not in normalized:
            normalized.append(value)
    return tuple(normalized or ["1d"])


def _looks_like_etf(row: Dict[str, Any]) -> bool:
    ticker = str(row.get("ticker") or "").upper()
    name = str(row.get("name") or "").upper()
    security_type = str(row.get("type") or row.get("security_type") or "").upper()
    return (
        ticker.startswith("00")
        or "ETF" in name
        or "ETN" in name
        or "ETF" in security_type
        or "FUND" in security_type
    )


def _row_snapshot_date(payload: Dict[str, Any]) -> str:
    raw_date = payload.get("date") or payload.get("snapshot_date")
    if raw_date:
        return str(raw_date)[:10]
    raise ValueError('Snapshot date is required; retrieval date is not market date')


def _latest_row_date(row: Optional[Dict[str, Any]]) -> Optional[str]:
    if not row:
        return None
    value = row.get("date")
    return str(value)[:10] if value else None


@dataclass(slots=True)
class TaiwanHistoryBackfillService:
    db: Any
    fetcher: Any
    market_snapshot_provider: Any
    app_tz: tzinfo
    history_period: str = "max"
    incremental_period: str = "5d"
    intervals: tuple[str, ...] = field(default_factory=lambda: ("1d", "1wk", "1mo"))
    request_delay_seconds: float = 0.8
    ticker_delay_seconds: float = 2.0
    include_etf: bool = True
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger(__name__))
    _sync_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _last_gap_exclusions: list = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        self.intervals = _normalize_intervals(self.intervals)

    async def sync_universe(self, *, refresh: bool = True) -> Dict[str, Any]:
        rows: List[Dict[str, Any]] = []
        market_counts: Dict[str, int] = {}
        snapshot_dates: List[str] = []

        for market in TAIWAN_MARKETS:
            payload = await self.market_snapshot_provider.fetch_snapshot(market, refresh=refresh)
            if not payload or not isinstance(payload.get("data"), list):
                market_counts[market] = 0
                continue
            try:
                snapshot_date = date.fromisoformat(_row_snapshot_date(payload)).isoformat()
            except ValueError:
                market_counts[market] = 0
                continue
            snapshot_dates.append(snapshot_date)
            normalized_rows = []
            for item in payload.get("data") or []:
                symbol = str(item.get('symbol') or str(item.get('ticker') or '').split('.')[0]).strip().upper()
                if not symbol or str(item.get('market') or market).upper() != market:
                    continue
                ticker = fubon_market_to_ticker(symbol, market)
                normalized_rows.append(
                    {
                        "ticker": ticker,
                        "symbol": symbol,
                        "market": str(item.get("market") or market).strip().upper() or market,
                        "name": item.get("name") or ticker,
                        "sector": item.get("sector"),
                        "security_type": item.get("type"),
                        "is_etf": _looks_like_etf(item),
                        "is_active": True,
                        "source": "fubon_neo",
                        "latest_snapshot_date": snapshot_date,
                    }
                )
            if normalized_rows:
                await self.db.upsert_tw_equity_universe(normalized_rows)
                await self._upsert_stock_info_from_universe(normalized_rows)
            market_counts[market] = len(normalized_rows)
            rows.extend(normalized_rows)

        latest_snapshot_date = max(snapshot_dates) if snapshot_dates else None
        if all(market_counts.get(m) for m in TAIWAN_MARKETS) and len(set(snapshot_dates)) == 1:
            await self.db.deactivate_stale_tw_equities(latest_snapshot_date)
        elif rows:
            self.logger.warning(
                "Skipped stale Taiwan universe deactivation because market snapshots use different dates: %s",
                sorted(set(snapshot_dates)),
            )

        return {
            "source": "fubon_neo",
            "snapshot_date": latest_snapshot_date,
            "markets": market_counts,
            "count": len(rows),
        }

    async def sync_history(self, **kwargs) -> Dict[str, Any]:
        # Manual recovery and the scheduler share a queue; do not duplicate downloads.
        async with self._sync_lock:
            return await self._sync_history(**kwargs)

    async def _sync_history(
        self,
        *,
        reason: str = "scheduled",
        force_universe: bool = False,
        force_full: bool = False,
        only_missing: bool = False,
        max_tickers: Optional[int] = None,
        stop_at: Optional[datetime] = None,
        target_date: Optional[str] = None,
        recent_period: Optional[str] = None,
    ) -> Dict[str, Any]:
        universe = await self.sync_universe(refresh=force_universe)
        self._last_gap_exclusions = []
        tickers = await self.db.list_tw_equity_universe(active_only=not only_missing, include_etf=self.include_etf)
        tickers = await self._prioritize_tickers_for_sync(tickers)
        total_universe_tickers = len(tickers)
        if target_date is None:
            target_date = universe.get("snapshot_date")
        if target_date is None:
            from tw_trading_calendar import calendar
            now = datetime.now(self.app_tz)
            completed = now.date() if (now.hour, now.minute) >= (16, 30) else now.date() - timedelta(days=1)
            target_date = calendar.previous_or_same(completed.isoformat())
        target_date = date.fromisoformat(str(target_date)[:10]).isoformat()
        if only_missing:
            # A fresh daily report must not wait behind multi-year empty ETF histories.
            tickers.sort(key=lambda row: (not (len(str(row.get("symbol") or "")) == 4
                                             and str(row.get("symbol") or "").isdigit()
                                             and not row.get("is_etf")),
                                          str(row.get("ticker") or "")))
        if only_missing:
            tickers = await self._filter_tickers_with_history_gaps(
                tickers,
                target_date=target_date,
            )
        candidate_count = len(tickers)
        if max_tickers is not None:
            tickers = tickers[: max(0, int(max_tickers))]
        check_publication = (
            only_missing and not force_full and reason in SCHEDULED_GAP_CHECKS and '1d' in self.intervals
            and target_date == datetime.now(self.app_tz).date().isoformat()
            and PUBLICATION_CHECK_TICKERS <= {row.get('ticker') for row in tickers}
        )
        if check_publication:
            # Probe with existing missing work in both venues. If none has a
            # current bar yet, keep the rest for the scheduler's next retry.
            tickers.sort(key=lambda row: row.get('ticker') not in PUBLICATION_CHECK_TICKERS)

        started_at = datetime.now(self.app_tz)
        results: List[Dict[str, Any]] = []
        failures: List[Dict[str, Any]] = []
        skipped = 0
        publication_pending = False

        for ticker_index, ticker_row in enumerate(tickers):
            if stop_at is not None and datetime.now(self.app_tz) >= stop_at:
                skipped += 1
                break
            ticker = normalize_ticker(ticker_row.get("ticker"))
            if not ticker:
                continue
            self.logger.info("Taiwan history sync %s/%s: %s", ticker_index + 1, len(tickers), ticker)
            for interval in self.intervals:
                if stop_at is not None and datetime.now(self.app_tz) >= stop_at:
                    skipped += 1
                    break
                result = await self.sync_ticker_interval(
                    ticker,
                    interval=interval,
                    reason=reason,
                    force_full=force_full,
                    target_date=target_date,
                    recent_only=only_missing and not force_full,
                    recent_period=recent_period,
                )
                results.append(result)
                if result.get("status") == "failed":
                    failures.append(result)
                # Recent passes use the shared provider limiter; full-history maintenance
                # retains its additional configured pacing between multi-year requests.
                if not only_missing and self.request_delay_seconds > 0:
                    await asyncio.sleep(self.request_delay_seconds)
            if not only_missing and ticker_index < len(tickers) - 1 and self.ticker_delay_seconds > 0:
                await asyncio.sleep(self.ticker_delay_seconds)
            if check_publication and ticker_index + 1 == len(PUBLICATION_CHECK_TICKERS):
                publication_pending = not any(r.get('status') == 'success' and r.get('interval') == '1d' for r in results)
                if publication_pending:
                    break

        coverage = None if publication_pending else await self.db.get_tw_universe_coverage("1d")
        return {
            "reason": reason,
            "source": "fubon_neo",
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(self.app_tz).isoformat(),
            "universe": universe,
            "target_date": target_date,
            "publication_pending": publication_pending,
            "intervals": list(self.intervals),
            "only_missing": bool(only_missing),
            "universe_ticker_count": total_universe_tickers,
            "candidate_count": candidate_count,
            "up_to_date_count": max(0, total_universe_tickers - candidate_count - len(self._last_gap_exclusions)),
            "excluded_count": len(self._last_gap_exclusions),
            "exclusions": self._last_gap_exclusions,
            "ticker_count": len(tickers),
            "result_count": len(results),
            "success_count": sum(1 for item in results if item.get("status") == "success"),
            "empty_count": sum(1 for item in results if item.get("status") == "empty"),
            "failure_count": len(failures),
            "skipped_count": skipped,
            "total_rows": sum(int(item.get("rows_synced") or 0) for item in results),
            "coverage": coverage,
            "failures": failures[:20],
        }

    async def _filter_tickers_with_history_gaps(
        self,
        tickers: List[Dict[str, Any]],
        *,
        target_date: str,
    ) -> List[Dict[str, Any]]:
        """Keep only symbols missing at least one configured interval."""
        ticker_names = [
            normalize_ticker(row.get("ticker"))
            for row in tickers
            if normalize_ticker(row.get("ticker"))
        ]
        if not ticker_names:
            return []

        eligibility = getattr(self.db, 'get_tw_day_exclusions', None)
        excluded = set()
        if callable(eligibility):
            from daily_data_quality import valid_daily_tickers
            rows = await self.db.get_ohlcv_on_date_many(ticker_names,target_date,'1d')
            status = await eligibility(ticker_names,target_date,valid_daily_tickers(rows,target_date))
            self._last_gap_exclusions = status['exclusions']
            excluded = {r['ticker'] for r in self._last_gap_exclusions}
            ticker_names = [t for t in ticker_names if t not in excluded]

        missing: set[str] = set()
        get_latest_many = getattr(self.db, "get_latest_ohlcv_many", None)
        for interval in self.intervals:
            get_dated = getattr(self.db, 'get_ohlcv_on_date_many', None)
            if interval == '1d' and callable(get_dated):
                latest_by_ticker = await get_dated(ticker_names, target_date, interval)
                from daily_data_quality import valid_daily_tickers
                # Use the report's exact validation, including source and OHLC.
                missing.update(set(ticker_names) - valid_daily_tickers(latest_by_ticker, target_date))
                continue
            elif callable(get_latest_many):
                latest_by_ticker = await get_latest_many(ticker_names, interval)
            else:
                latest_by_ticker = {}
                for ticker in ticker_names:
                    row = await self.db.get_latest_ohlcv(ticker, interval)
                    if row:
                        latest_by_ticker[ticker] = row
            for ticker in ticker_names:
                latest_date = _latest_row_date(latest_by_ticker.get(ticker))
                if not latest_date or latest_date < target_date:
                    missing.add(ticker)

        return [
            row
            for row in tickers
            if normalize_ticker(row.get("ticker")) in missing and normalize_ticker(row.get('ticker')) not in excluded
        ]

    async def sync_ticker_interval(
        self,
        ticker: str,
        *,
        interval: str,
        reason: str,
        force_full: bool = False,
        target_date: Optional[str] = None,
        recent_only: bool = False,
        recent_period: Optional[str] = None,
    ) -> Dict[str, Any]:
        normalized_ticker = normalize_ticker(ticker)
        normalized_interval = str(interval or "1d").strip().lower()
        if normalized_interval not in SUPPORTED_HISTORY_INTERVALS:
            raise ValueError(f"Unsupported Taiwan history interval: {interval}")

        status = await self.db.get_tw_history_sync_status(normalized_ticker, normalized_interval)
        has_success = bool(status and status.get("last_success_date"))
        period = self.history_period if force_full or not has_success else self.incremental_period
        if recent_only:
            period = recent_period or self.incremental_period
        requested_start = DEFAULT_HISTORY_START_DATE.isoformat() if period == "max" else None
        requested_end = target_date or date.today().isoformat()

        await self.db.record_tw_history_sync_status(
            ticker=normalized_ticker,
            interval=normalized_interval,
            status="running",
            requested_start_date=requested_start,
            requested_end_date=requested_end,
            rows_synced=0,
        )

        try:
            # A stalled provider must not block every later stock in the report universe.
            with history_context(caller='daily_gap_sync' if recent_only else 'history_backfill',
                                 force=force_full, timeout_seconds=90 if recent_only else None,
                                 daily_target=target_date if recent_only and normalized_interval == '1d'
                                 and reason in SCHEDULED_GAP_CHECKS else None):
                fetch = self._fetch_and_store_history(normalized_ticker, period=period, interval=normalized_interval)
                rows_synced = await asyncio.wait_for(fetch, timeout=90) if recent_only else await fetch
            latest_row = await self.db.get_latest_ohlcv(normalized_ticker, normalized_interval)
            latest_date = _latest_row_date(latest_row)
            current = bool(latest_date and (not target_date or normalized_interval != "1d" or latest_date >= target_date))
            get_dated = getattr(self.db, 'get_ohlcv_on_date_many', None)
            if target_date and normalized_interval == '1d' and callable(get_dated):
                # A newer bar does not prove an older requested session exists.
                dated = await get_dated([normalized_ticker], target_date, normalized_interval)
                from daily_data_quality import valid_daily_tickers
                current = normalized_ticker in valid_daily_tickers(dated, target_date)
            next_status = "success" if current and (rows_synced or not force_full) else ("failed" if rows_synced else "empty")
            error = None if next_status == "success" else f"Target {target_date or requested_end} not verified; latest={latest_date}; rows={rows_synced}"
            await self.db.record_tw_history_sync_status(
                ticker=normalized_ticker,
                interval=normalized_interval,
                status=next_status,
                requested_start_date=requested_start,
                requested_end_date=requested_end,
                last_success_date=latest_date,
                rows_synced=rows_synced,
                error=error,
            )
            return {
                "ticker": normalized_ticker,
                "interval": normalized_interval,
                "period": period,
                "status": next_status,
                "rows_synced": rows_synced,
                "latest_date": latest_date,
                "target_date": target_date,
                "message": error,
            }
        except Exception as exc:
            message = str(exc)
            await self.db.record_tw_history_sync_status(
                ticker=normalized_ticker,
                interval=normalized_interval,
                status="failed",
                requested_start_date=requested_start,
                requested_end_date=requested_end,
                rows_synced=0,
                error=f"{reason}:{message}",
            )
            self.logger.warning("Taiwan history sync failed for %s/%s: %s", normalized_ticker, normalized_interval, exc)
            return {
                "ticker": normalized_ticker,
                "interval": normalized_interval,
                "period": period,
                "status": "failed",
                "rows_synced": 0,
                "message": message,
            }

    async def _fetch_and_store_history(self, ticker: str, *, period: str, interval: str) -> int:
        try:
            return await self.fetcher.fetch_and_store(
                ticker,
                period=period,
                interval=interval,
                include_info=False,
                raise_on_error=True,
            )
        except TypeError as exc:
            if "raise_on_error" not in str(exc):
                raise
            return await self.fetcher.fetch_and_store(
                ticker,
                period=period,
                interval=interval,
                include_info=False,
            )

    async def _prioritize_tickers_for_sync(self, tickers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        try:
            statuses = await self.db.list_tw_history_sync_status(limit=10000)
        except Exception as exc:
            self.logger.debug("Unable to load Taiwan history sync statuses for prioritization: %s", exc)
            return tickers

        status_by_pair = {
            (normalize_ticker(row.get("ticker")), str(row.get("interval") or "1d").lower()): row
            for row in statuses or []
            if row.get("ticker")
        }

        def rank(row: Dict[str, Any]) -> tuple[int, str, str]:
            ticker = normalize_ticker(row.get("ticker"))
            interval_statuses = [status_by_pair.get((ticker, interval)) for interval in self.intervals]
            if any(self._needs_initial_or_repair_sync(status) for status in interval_statuses):
                return (0, "", ticker)
            oldest_success = min(
                (str(status.get("last_success_date") or "9999-12-31") for status in interval_statuses if status),
                default="9999-12-31",
            )
            return (1, oldest_success, ticker)

        return sorted(tickers, key=rank)

    @staticmethod
    def _needs_initial_or_repair_sync(status: Optional[Dict[str, Any]]) -> bool:
        if not status:
            return True
        if not status.get("last_success_date"):
            return True
        return str(status.get("status") or "").lower() in {"failed", "pending", "running"}

    async def _upsert_stock_info_from_universe(self, rows: List[Dict[str, Any]]) -> None:
        for row in rows:
            await self.db.upsert_stock_info(
                row["ticker"],
                {
                    "longName": row.get("name") or row["ticker"],
                    "shortName": row.get("name") or row["ticker"],
                    "sector": row.get("sector"),
                    "industry": row.get("sector"),
                    "currency": "TWD",
                    "exchange": row.get("market"),
                    "country": "Taiwan",
                },
            )
