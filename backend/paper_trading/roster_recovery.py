"""Shared, read-only contract checks for one batch of realtime paper bots."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from futopt_session import TAIPEI_TZ, taipei_now
from history_diagnostics import CATEGORIES, failure_details
from paper_trading.risk_engine import EXPIRY_DAY_SESSION_CLOSE


_REASONS = (CATEGORIES - {"none"}) | {
    "client_unavailable", "invalid_response", "missing_contract",
    "contract_mismatch", "expired_contract",
}


def _safe_reason(reason: str) -> str:
    # Provider exceptions can contain account identifiers or SDK request details.
    return reason if isinstance(reason, str) and reason in _REASONS else "unavailable"


class RosterUnavailable(Exception):
    def __init__(self, reason: str):
        self.reason = _safe_reason(reason)
        super().__init__(self.reason)


@dataclass(frozen=True)
class PendingRoster:
    attempts: int
    next_check_at: datetime
    reason: str


def defer(now: datetime, reason: str, previous: PendingRoster | None = None) -> PendingRoster:
    attempts = previous.attempts + 1 if previous else 1
    delay = (60, 120, 240, 300)[min(attempts - 1, 3)]
    if reason == "rate_limited":
        delay = max(120, delay)
    return PendingRoster(attempts, now + timedelta(seconds=delay), _safe_reason(reason))


def _validate(row: dict, symbol: str, now: datetime) -> date:
    if not row:
        raise RosterUnavailable("missing_contract")
    if (not isinstance(row, dict) or row.get("requested_symbol") != symbol
            or str(row.get("instrument_type", "")).lower() != "future"):
        raise RosterUnavailable("invalid_response")
    try:
        # end_date is the provider's contract date, including when supplied as ISO datetime.
        expiry = datetime.fromisoformat(str(row.get("end_date"))).date()
    except ValueError:
        raise RosterUnavailable("invalid_response") from None
    if expiry < now.date() or (expiry == now.date() and now.time() >= EXPIRY_DAY_SESSION_CLOSE):
        raise RosterUnavailable("expired_contract")
    # A partial roster may contain only a far month. Verify both the contract
    # code and its full year, including the December -> January transition.
    distance = (expiry.year - now.year) * 12 + expiry.month - now.month
    suffix = chr(ord("A") + expiry.month - 1) + str(expiry.year % 10)
    if distance not in (0, 1) or row.get("resolved_symbol") != symbol + suffix:
        raise RosterUnavailable("contract_mismatch")
    return expiry


class RosterProbe:
    """Share successes and failures only across bots in the same start/retry batch."""

    def __init__(self, provider, *, now: datetime | None = None, timeout_seconds: float = 10.0):
        self.provider = provider
        self.now = now
        self.timeout_seconds = timeout_seconds
        self._lock = asyncio.Lock()
        self._pair: tuple[dict, dict] | None = None
        self._failure: str | None = None

    def _local_time(self) -> datetime:
        now = self.now or taipei_now()
        return now.astimezone(TAIPEI_TZ) if now.tzinfo else now.replace(tzinfo=TAIPEI_TZ)

    async def _resolve(self, symbol: str) -> dict:
        # A broker's Retry-After can extend beyond our own backoff.
        check = getattr(self.provider, "history_block_reason", None)
        reason = check() if callable(check) else None
        if reason:
            raise RosterUnavailable(reason)
        result = await self.provider.resolve_contract(symbol, session="AUTO", strict=True)
        _validate(result, symbol, self._local_time())
        return dict(result)

    async def _load(self) -> tuple[dict, dict]:
        # Intentionally sequential. No second query after a failed or throttled first leg.
        return await self._resolve("TMF"), await self._resolve("TXF")

    async def resolve_pair(self, product: str, direction: str) -> tuple[dict, dict]:
        if (product, direction) != ("TMF", "TXF"):
            raise ValueError("近月自動恢復僅支援 TMF 與 TXF")
        async with self._lock:
            if self._failure:
                raise RosterUnavailable(self._failure)
            try:
                if self._pair is None:
                    self._pair = await asyncio.wait_for(self._load(), timeout=self.timeout_seconds)
                tmf, txf = self._pair
                # Recheck the expiry boundary if restoring earlier bots took time.
                now = self._local_time()
                if _validate(tmf, product, now) != _validate(txf, direction, now):
                    raise RosterUnavailable("contract_mismatch")
                return dict(tmf), dict(txf)
            except RosterUnavailable as exc:
                self._failure = exc.reason
                raise
            except Exception as exc:
                category = getattr(exc, "category", None) or failure_details(exc)["error_category"]
                self._failure = _safe_reason(category)
                raise RosterUnavailable(self._failure) from None
