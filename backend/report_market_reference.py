"""Read completed spot-market closes for dated reports and screeners."""

from datetime import date, datetime, time, timedelta, timezone
import math
from zoneinfo import ZoneInfo

from macro_regime import build_macro_summary
from market_freshness import market_session_profile
from tw_trading_calendar import CalendarUnavailable, calendar


TAIPEI = ZoneInfo('Asia/Taipei')


def _previous_weekday(day: date) -> date:
    previous = day - timedelta(days=1)
    while previous.weekday() >= 5:
        previous -= timedelta(days=1)
    return previous


def _close_epoch(ticker: str, day: date) -> float:
    profile = market_session_profile(ticker)
    return datetime.combine(day, profile.close_time, tzinfo=ZoneInfo(profile.timezone)).timestamp()


def _available_close(row: dict, ticker: str, session: date, cutoff: datetime) -> float | None:
    if str(row.get('date'))[:10] != session.isoformat():
        return None
    closed_at = _close_epoch(ticker, session)
    # When the adapter exposes acquisition time, exclude intraday versions
    # written before their session completed. The query bounds all versions.
    try:
        available_at = float(row.get('available_epoch', closed_at))
        close = float(row['close'])
    except (KeyError, TypeError, ValueError):
        return None
    if not (closed_at <= available_at <= cutoff.timestamp() and math.isfinite(close) and close > 0):
        return None
    return close


async def load_index_reference(database, ticker: str, report_day: date, cutoff: datetime) -> dict | None:
    """Require the expected completed session and its adjacent close for returns."""
    if ticker == '^SOX':
        # This evening's foreign session has not closed by the Taiwan report.
        # With no US exchange holiday evidence, a weekday date gap stays unknown.
        report_end = datetime.combine(report_day, time.max, tzinfo=TAIPEI)
        local = min(cutoff, report_end).astimezone(ZoneInfo('America/New_York'))
        session = local.date()
        if session.weekday() >= 5 or local.timestamp() < _close_epoch(ticker, session):
            session = _previous_weekday(session)
        previous_day = _previous_weekday(session)
    else:
        session = report_day
        if cutoff.timestamp() < _close_epoch(ticker, session):
            return None
        try:
            previous_day = date.fromisoformat(calendar.previous_or_same(session - timedelta(days=1)))
        except CalendarUnavailable:
            previous_day = None

    rows = await database.get_recent_ohlcv_rows(
        ticker, limit=2, end_date=session.isoformat(), known_before=cutoff.timestamp(),
    )
    if not rows or (close := _available_close(rows[-1], ticker, session, cutoff)) is None:
        return None
    previous = (
        _available_close(rows[-2], ticker, previous_day, cutoff)
        if len(rows) > 1 and previous_day else None
    )
    return {
        **rows[-1], 'ticker': ticker, 'price': close, 'source_date': session.isoformat(),
        'previous_source_date': previous_day.isoformat() if previous is not None else None,
        'prev_close': previous,
        'change': close - previous if previous is not None else None,
        'change_pct': (close / previous - 1) * 100 if previous is not None else None,
        'quote_timestamp': datetime.fromtimestamp(_close_epoch(ticker, session), timezone.utc).isoformat(),
    }


async def load_report_market_context(database, report_day: date, cutoff: datetime, twii: dict | None) -> dict:
    snapshots = await database.list_macro_snapshots(snapshot_date=report_day.isoformat(), known_before=cutoff.timestamp())
    items = []
    for row in snapshots:
        if row.get('metric_code') in {'TWII', 'SOX'}:
            continue
        try:
            stamp = datetime.fromisoformat(str(row.get('quote_timestamp')).replace('Z', '+00:00'))
        except (TypeError, ValueError):
            continue
        if stamp.tzinfo is not None and stamp <= cutoff:
            items.append(row)

    sox = await load_index_reference(database, '^SOX', report_day, cutoff)
    references = {}
    for code, reference in [('TWII', twii), ('SOX', sox)]:
        card = reference or {}
        available = card.get('change_pct') is not None
        references[code] = {
            'status': 'available' if available else 'pending',
            **{key: card.get(key) for key in ('source_date', 'previous_source_date', 'source', 'change_pct')},
        }
        if available:
            items.append({**card, 'metric_code': code})
    required = {'VIX': 'value', 'US10Y': 'value', 'DXY': 'change_pct', 'SOX': 'change_pct', 'TWII': 'change_pct'}
    present = {row['metric_code'] for row in items
               if row.get('metric_code') in required and row.get(required[row['metric_code']]) is not None}
    missing = sorted(required.keys() - present)
    summary = build_macro_summary(items)
    if missing:
        summary.update(overall_risk='unknown', regime='unknown', trade_posture='standby',
                       decision_hint='市場風險因子覆蓋不足，整體判讀待核對。')
    return {**summary, 'index_references': references,
            'risk_input_status': 'available' if not missing else 'partial' if present else 'unavailable',
            'missing_risk_inputs': missing}
