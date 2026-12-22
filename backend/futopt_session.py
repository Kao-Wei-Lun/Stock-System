from __future__ import annotations

from datetime import date, datetime, time as time_of_day, timedelta
from zoneinfo import ZoneInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")

DAY_SESSION_OPEN = time_of_day(8, 45)
DAY_SESSION_CLOSE = time_of_day(13, 45)
NIGHT_SESSION_OPEN = time_of_day(15, 0)
NIGHT_SESSION_CLOSE = time_of_day(5, 0)

# TAIFEX opening dates, not the clearing dates printed on night trades.
# Annual notices 台期文字第1140003036號 and 台期文字第1150003597號.
# 2026-10-23 was additionally closed by the 2026-10-22 typhoon notice.
# Keep this independent of the stock calendar and of network availability.
_CLOSED_DAYS = frozenset(
    date.fromisoformat(day)
    for day in (
        "2026-01-01", *(f"2026-02-{d:02}" for d in range(12, 23)), "2026-02-27",
        "2026-04-03", "2026-04-06", "2026-05-01", "2026-06-19", "2026-09-25",
        "2026-09-28", "2026-10-09", "2026-10-23", "2026-10-26", "2026-12-25",
        "2027-01-01", *(f"2027-02-{d:02}" for d in range(2, 11)), "2027-03-01",
        "2027-04-05", "2027-04-06", "2027-04-30", "2027-06-09", "2027-09-15",
        "2027-09-28", "2027-10-11", "2027-10-25", "2027-12-24", "2027-12-31",
    )
)


def is_futopt_opening_day(day: date) -> bool:
    """Outside published years, keep weekday collection enabled."""
    return day.weekday() < 5 and day not in _CLOSED_DAYS


def taipei_now() -> datetime:
    return datetime.now(TAIPEI_TZ)


def is_futopt_after_hours(now: datetime | None = None) -> bool:
    if now is None:
        current = taipei_now()
    else:
        current = now.astimezone(TAIPEI_TZ) if now.tzinfo else now.replace(tzinfo=TAIPEI_TZ)
    t = current.time()
    return t >= NIGHT_SESSION_OPEN or t <= NIGHT_SESSION_CLOSE


def is_futopt_trading_time(now: datetime) -> bool:
    current = now.astimezone(TAIPEI_TZ) if now.tzinfo else now.replace(tzinfo=TAIPEI_TZ)
    t = current.time()
    # Friday nights and pre-holiday nights continue through 05:00 even
    # when the following daytime session is closed.
    opening_day = current.date() - timedelta(days=int(t <= NIGHT_SESSION_CLOSE))
    return is_futopt_opening_day(opening_day) and (
        DAY_SESSION_OPEN <= t <= DAY_SESSION_CLOSE or is_futopt_after_hours(current)
    )


def resolve_futopt_session(session: str | None = None, *, now: datetime | None = None) -> str:
    raw = str(session or "").strip().upper()
    if raw in {"AFTERHOURS", "AFTER_HOURS", "NIGHT", "NIGHT_SESSION"}:
        return "AFTERHOURS"
    if raw == "REGULAR":
        return "REGULAR"
    return "AFTERHOURS" if is_futopt_after_hours(now) else "REGULAR"
