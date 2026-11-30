from __future__ import annotations

import asyncio
import copy
import math
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from fubon_quote_provider import fubon_timestamp_to_iso
from fubon_symbols import fubon_market_to_ticker
from tw_symbol_lookup import get_taiwan_ticker_industry
from capital_flow import instrument

SNAPSHOT_CACHE_TTL_SECONDS = 60
SUPPORTED_MARKETS = {"TSE", "OTC"}
SUPPORTED_DIRECTIONS = {"up", "down"}
SUPPORTED_CHANGE_TYPES = {"percent", "value"}
SUPPORTED_ACTIVE_TRADES = {"value", "volume"}


def _coerce_float(value: Any) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _coerce_int(value: Any) -> Optional[int]:
    parsed = _coerce_float(value)
    return int(parsed) if parsed is not None else None


def _normalize_market(value: str) -> str:
    normalized = str(value or "").strip().upper()
    if normalized not in SUPPORTED_MARKETS:
        raise ValueError(f"Unsupported market '{value}'. Use one of: {', '.join(sorted(SUPPORTED_MARKETS))}")
    return normalized


def _normalize_direction(value: str) -> str:
    normalized = str(value or "up").strip().lower()
    if normalized not in SUPPORTED_DIRECTIONS:
        raise ValueError(
            f"Unsupported movers direction '{value}'. Use one of: {', '.join(sorted(SUPPORTED_DIRECTIONS))}"
        )
    return normalized


def _normalize_change(value: str) -> str:
    normalized = str(value or "percent").strip().lower()
    if normalized not in SUPPORTED_CHANGE_TYPES:
        raise ValueError(
            f"Unsupported movers change mode '{value}'. Use one of: {', '.join(sorted(SUPPORTED_CHANGE_TYPES))}"
        )
    return normalized


def _normalize_trade(value: str) -> str:
    normalized = str(value or "value").strip().lower()
    if normalized not in SUPPORTED_ACTIVE_TRADES:
        raise ValueError(
            f"Unsupported actives trade mode '{value}'. Use one of: {', '.join(sorted(SUPPORTED_ACTIVE_TRADES))}"
        )
    return normalized


def _normalize_snapshot_row(row: Dict[str, Any], market: str) -> Optional[Dict[str, Any]]:
    symbol = str(row.get("symbol") or "").strip().upper()
    if not symbol:
        return None

    resolved_market = str(row.get("market") or market).strip().upper() or market
    ticker = fubon_market_to_ticker(symbol, resolved_market)
    return {
        "ticker": ticker,
        "symbol": symbol,
        "market": resolved_market,
        "type": row.get("type"),
        "instrument_type": instrument(row),
        "name": row.get("name") or symbol,
        "sector": get_taiwan_ticker_industry(ticker) or "未分類",
        "open": _coerce_float(row.get("openPrice")),
        "high": _coerce_float(row.get("highPrice")),
        "low": _coerce_float(row.get("lowPrice")),
        "price": _coerce_float(row.get("closePrice")),
        "change": _coerce_float(row.get("change")),
        "change_pct": _coerce_float(row.get("changePercent")),
        "volume": _coerce_int(row.get("tradeVolume")),
        "trade_value": _coerce_int(row.get("tradeValue")),
        "is_trial": row.get("isTrial", False),
        "amount_currency": "TWD",
        "volume_scope": "regular_lot_excludes_block",
        "quote_timestamp": fubon_timestamp_to_iso(row.get("lastUpdated")),
    }


def _normalize_snapshot_payload(payload: Dict[str, Any], market: str) -> Dict[str, Any]:
    rows = [
        normalized
        for normalized in (
            _normalize_snapshot_row(item, market)
            for item in (payload.get("data") if isinstance(payload.get("data"), list) else [])
        )
        if normalized
    ]
    changes = []
    for item in rows:
        if item["price"] is None or item["price"] <= 0 or item["is_trial"]:
            continue
        # An absolute change can still be nonzero when rounded percent is zero.
        change = item["change"] if item["change"] is not None else item["change_pct"]
        if change is not None:
            changes.append(change)
    advancers = sum(change > 0 for change in changes)
    decliners = sum(change < 0 for change in changes)
    unchanged = len(changes) - advancers - decliners
    total_trade_value = sum(item.get("trade_value") or 0 for item in rows)

    return {
        "market": market,
        "date": payload.get("date"),
        "time": payload.get("time"),
        "summary": {
            "count": len(rows),
            "advancers": advancers,
            "decliners": decliners,
            "unchanged": unchanged,
            "unknown": len(rows) - len(changes),
            "total_trade_value": total_trade_value,
        },
        "data": rows,
    }


class FubonMarketSnapshotProvider:
    def __init__(self, manager: Any, ttl_seconds: int = SNAPSHOT_CACHE_TTL_SECONDS, db: Any = None):
        self._manager = manager
        self._ttl_seconds = ttl_seconds
        self._db = db
        self._cache: Dict[tuple, tuple[float, Dict[str, Any]]] = {}
        self._locks: Dict[tuple, asyncio.Lock] = {}

    async def archive_daily_snapshot(self, market: str, date_str: str) -> bool:
        if not self._db:
            return False
        snapshot = await self.fetch_snapshot(market, refresh=True)
        if not snapshot or not snapshot.get("data"):
            return False
        
        sql = """
            INSERT INTO `fubon_market_snapshots` (`market`, `snapshot_date`, `payload_json`)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE `payload_json`=VALUES(`payload_json`)
        """
        import json
        payload_json = json.dumps(snapshot, ensure_ascii=False)
        try:
            await self._db._execute(sql, (market, date_str, payload_json))
            return True
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("Failed to archive Fubon snapshot: %s", e)
            return False

    async def fetch_snapshot(self, market: str, *, refresh: bool = False, max_age_seconds: float | None = None) -> Optional[Dict[str, Any]]:
        normalized_market = _normalize_market(market)
        return await self._get_cached(
            ("snapshot", normalized_market),
            refresh=refresh,
            loader=lambda: self._load_snapshot(normalized_market),
            max_age_seconds=max_age_seconds,
        )

    async def fetch_movers(
        self,
        market: str,
        *,
        direction: str = "up",
        change: str = "percent",
        limit: int = 10,
        refresh: bool = False,
    ) -> Optional[Dict[str, Any]]:
        normalized_market = _normalize_market(market)
        normalized_direction = _normalize_direction(direction)
        normalized_change = _normalize_change(change)
        payload = await self._get_cached(
            ("movers", normalized_market, normalized_direction, normalized_change),
            refresh=refresh,
            loader=lambda: self._load_movers(normalized_market, normalized_direction, normalized_change),
        )
        if not payload:
            return None
        result = copy.deepcopy(payload)
        result["data"] = result.get("data", [])[: max(int(limit or 0), 0)]
        result["summary"] = {"count": len(result["data"])}
        return result

    async def fetch_actives(
        self,
        market: str,
        *,
        trade: str = "value",
        limit: int = 10,
        refresh: bool = False,
    ) -> Optional[Dict[str, Any]]:
        normalized_market = _normalize_market(market)
        normalized_trade = _normalize_trade(trade)
        payload = await self._get_cached(
            ("actives", normalized_market, normalized_trade),
            refresh=refresh,
            loader=lambda: self._load_actives(normalized_market, normalized_trade),
        )
        if not payload:
            return None
        result = copy.deepcopy(payload)
        result["data"] = result.get("data", [])[: max(int(limit or 0), 0)]
        result["summary"] = {"count": len(result["data"])}
        return result

    async def _get_cached(
        self,
        key: tuple,
        *,
        refresh: bool,
        loader: Callable[[], Awaitable[Optional[Dict[str, Any]]]],
        max_age_seconds: float | None = None,
    ) -> Optional[Dict[str, Any]]:
        # Sampling can request a fresher shared snapshot without forced refreshes
        # defeating the per-market lock. UI/default callers retain their TTL.
        ttl = self._ttl_seconds if max_age_seconds is None else min(self._ttl_seconds, max(1, max_age_seconds))
        cached = self._cache.get(key)
        if not refresh and cached and (time.monotonic() - cached[0]) < ttl:
            return copy.deepcopy(cached[1])

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            cached = self._cache.get(key)
            if not refresh and cached and (time.monotonic() - cached[0]) < ttl:
                return copy.deepcopy(cached[1])

            payload = await loader()
            if not payload:
                return None
            self._cache[key] = (time.monotonic(), payload)
            return copy.deepcopy(payload)

    async def _load_snapshot(self, market: str) -> Optional[Dict[str, Any]]:
        payload = await self._manager.fetch_stock_snapshot_quotes(market=market)
        if not payload:
            return None
        return _normalize_snapshot_payload(payload, market)

    async def _load_movers(self, market: str, direction: str, change: str) -> Optional[Dict[str, Any]]:
        payload = await self._manager.fetch_stock_snapshot_movers(
            market=market,
            direction=direction,
            change=change,
        )
        if not payload:
            return None
        normalized = _normalize_snapshot_payload(payload, market)
        normalized["direction"] = direction
        normalized["change"] = change
        return normalized

    async def _load_actives(self, market: str, trade: str) -> Optional[Dict[str, Any]]:
        payload = await self._manager.fetch_stock_snapshot_actives(market=market, trade=trade)
        if not payload:
            return None
        normalized = _normalize_snapshot_payload(payload, market)
        normalized["trade"] = trade
        return normalized
