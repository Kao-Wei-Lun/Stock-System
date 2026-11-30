"""Exchange session identity for partially populated quote updates."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from futopt_session import DAY_SESSION_OPEN, NIGHT_SESSION_CLOSE, NIGHT_SESSION_OPEN
from market_freshness import market_session_profile


def quote_instant(value):
    try:
        if isinstance(value, (float, int)):
            while abs(value) > 10_000_000_000:
                value /= 1000
            return datetime.fromtimestamp(value, timezone.utc)
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def quote_event_time(quote):
    # A REST receipt timestamp is not exchange event time.
    return quote_instant(quote.get("quote_timestamp") or (
        quote.get("ts") if not quote.get("synced_at") else None
    ))


def quote_session(ticker, stamp):
    if stamp is None:
        return None
    from fubon_symbols import is_exact_futopt_contract

    profile = market_session_profile(ticker)
    if profile.name == "taiwan_futures" or is_exact_futopt_contract(ticker):
        local = stamp.astimezone(ZoneInfo("Asia/Taipei"))
        tod = local.time()
        if tod >= NIGHT_SESSION_OPEN:
            return f"{local.date()}:night"
        if tod <= NIGHT_SESSION_CLOSE or tod < DAY_SESSION_OPEN:
            return f"{local.date() - timedelta(days=1)}:night"
        return f"{local.date()}:day"
    return str(stamp.astimezone(ZoneInfo(profile.timezone)).date())


def merge_quote_updates(current, incoming):
    """Keep partial fields within a session and reject old-session packets."""
    if not current or not incoming:
        return dict(current or incoming) if current or incoming else None
    ticker = incoming.get("ticker") or current.get("ticker") or ""
    old_time = quote_event_time(current)
    new_time = quote_event_time(incoming)
    if old_time and not new_time:
        return dict(current)
    same_session = quote_session(ticker, old_time) == quote_session(ticker, new_time)
    same_source = not incoming.get("source") or not current.get("source") or incoming["source"] == current["source"]
    latest = old_time is None or new_time is None or new_time >= old_time
    if not latest and not (same_session and same_source):
        return dict(current)

    if same_session and same_source:
        merged = dict(current)
    else:
        merged = {key: current[key] for key in ("ticker", "name", "currency") if key in current}
    if latest:
        for key, value in incoming.items():
            if key in {"high", "low"} or value in (None, "", []):
                continue
            if key == "name" and merged.get("name") and str(value).upper() == ticker:
                continue
            merged[key] = value
    for key, select in (("high", max), ("low", min)):
        values = [value for value in (merged.get(key), incoming.get(key)) if isinstance(value, (int, float))]
        if values:
            merged[key] = select(values)
    return merged
