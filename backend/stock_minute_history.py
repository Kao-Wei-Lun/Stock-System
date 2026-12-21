"""Bounded, missing-only backfill from the same provider as intraday bars."""
from datetime import date, datetime, timedelta, time
import math
import re
from zoneinfo import ZoneInfo
from stock_bar_time import canonical
from history_diagnostics import failure_details

TZ = ZoneInfo('Asia/Taipei')
SOURCE = 'https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/historical/candles/'


class MinuteDataError(ValueError):
    """Safe machine reason, never an SDK error body or credential."""
    def __init__(self, reason_code):
        self.reason_code = reason_code
        super().__init__(reason_code)


def historical_availability(day, *, now=None, sessions=None):
    """Source publication time is an eligibility gate, never proof of completeness."""
    now = (now or datetime.now(TZ)).astimezone(TZ)
    day = date.fromisoformat(str(day))
    if sessions is None:
        from tw_trading_calendar import calendar
        sessions = calendar.session
    available_at = datetime.combine(day, time(16,35), TZ)
    reason = 'ready'
    if day < date(2023,5,23):reason = 'before_source_start'
    elif day > now.date():reason = 'future_session'
    else:
        state = sessions(day)['status']
        if state == 'closed':reason = 'non_trading_date'
        elif state != 'open':reason = 'calendar_unavailable'
        elif now < available_at:reason = 'source_not_final'
    return {'ready':reason == 'ready','reason_code':reason,'available_at':available_at.isoformat(),
            'route':'historical/candles','earliest_date':'2023-05-23','documentation':SOURCE}


def history_pool_available(provider):
    """Check the existing pool only. Never wake up a session for background work."""
    status=getattr(provider,'status',None)
    if not callable(status):
        return getattr(provider,'connected',None) is not False
    snapshot=status()
    if not isinstance(snapshot,dict) or 'accounts' not in snapshot:
        return True
    return any(account.get('cooldown_seconds',0)<=0 for account in snapshot['accounts'])


def minute_failure(error):
    detail = failure_details(error)
    if isinstance(error,RuntimeError) and str(error) in (
        'Fubon history accounts unavailable or cooling down',
        'Fubon history response temporarily unavailable',
    ):
        return {'reason_code':'history_pool_unavailable','error_type':type(error).__name__,'http_status':None}
    reason = getattr(error, 'reason_code', None) or {
        'not_found': 'not_found_unknown', 'rate_limited': 'rate_limited',
        'authentication': 'auth_unavailable', 'configuration': 'auth_unavailable',
        'timeout': 'provider_timeout', 'network': 'connection_failed',
        'invalid_request': 'invalid_request_range',
    }.get(detail['error_category'], 'invalid_payload' if isinstance(error, ValueError) else 'provider_error')
    return {'reason_code': reason, 'error_type': type(error).__name__, 'http_status': detail['http_status']}


def validated_minutes(payload, ticker, start, end):
    market = 'OTC' if ticker.endswith('.TWO') else 'TSE'
    if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?', ticker):
        raise ValueError('需要明確上市／上櫃代號')
    if not isinstance(payload, dict) or (payload.get('symbol'), payload.get('market'), str(payload.get('timeframe'))) != (ticker.split('.')[0], market, '1'):
        raise ValueError('歷史分鐘來源代號、市場或週期不符')
    rows = {}
    for item in payload.get('data') or []:
        stamp = datetime.fromisoformat(str(item['date']).replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            raise ValueError('歷史分鐘缺時區')
        stamp = stamp.astimezone(TZ)
        if not start <= stamp.date() <= end or not time(9) <= stamp.time().replace(tzinfo=None) <= time(13,30) or stamp.second or stamp.microsecond:
            raise ValueError('歷史分鐘超出請求時段')
        values = [float(item[k]) for k in ('open','high','low','close','volume')]
        o,h,l,c,v = values
        if any(not math.isfinite(x) for x in values) or min(o,h,l,c) <= 0 or v < 0 or not l <= min(o,c) <= max(o,c) <= h:
            raise ValueError('歷史分鐘價格或成交量無效')
        key = stamp.strftime('%Y-%m-%d %H:%M:%S')
        row = dict(zip(('open','high','low','close','volume'), values), date=key, source='fubon_neo')
        if key in rows and rows[key] != row:
            raise ValueError('歷史分鐘重複衝突')
        rows[key] = row
    return list(rows.values())


async def backfill_minutes(manager, db, ticker, start, end, *, today=None,
                           intraday_manager=None, now=None, finalize=False, sessions=None, recorder=None):
    now = now or datetime.now(TZ)
    today = today or now.date()
    start,end = date.fromisoformat(str(start)),date.fromisoformat(str(end))
    if start > end or (end-start).days > 31 or end > today:
        raise MinuteDataError('invalid_request_range')
    if start < date(2023,5,23):
        raise MinuteDataError('before_source_start')
    if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?', ticker):
        raise MinuteDataError('invalid_ticker')
    historical_today = finalize and now.date() == today and now.time().replace(tzinfo=None) >= time(16,35)
    if end == today and intraday_manager is None and not historical_today:
        raise MinuteDataError('source_not_final')
    if sessions is None:
        from tw_trading_calendar import calendar
        sessions = calendar.session
    days = []
    day = start
    while day <= end:
        state = sessions(day)['status']
        if state not in ('open', 'closed'):
            raise MinuteDataError('calendar_unavailable')
        if state == 'open': days.append(day)
        day += timedelta(days=1)
    historical = [d for d in days if d < today or historical_today]
    rows, requests, missing_dates = [], [], []
    # Five trading days per request; a successful response is not completeness.
    for offset in range(0, len(historical), 5):
        batch = historical[offset:offset+5]
        payload = await manager.fetch_stock_historical_candles(ticker.split('.')[0], from_date=str(batch[0]), to_date=str(batch[-1]), timeframe='1', adjusted=False, sort='asc')
        received = validated_minutes(payload, ticker, batch[0], batch[-1])
        if recorder is not None: await recorder(payload, ticker)
        rows.extend(received)
        present = {r['date'][:10] for r in received}
        missing_dates.extend(str(d) for d in batch if str(d) not in present)
        requests.append({'route': 'historical', 'start': str(batch[0]), 'end': str(batch[-1]), 'received': len(received)})
    if today in days and not historical_today:
        payload = await intraday_manager.fetch_stock_intraday_candles(ticker.split('.')[0], timeframe='1', sort='asc')
        received = validated_minutes(payload, ticker, today, today)
        if recorder is not None: await recorder(payload, ticker)
        # In-progress source bars must never confirm a historical observation.
        received = [r for r in received if datetime.fromisoformat(r['date']).replace(tzinfo=TZ)+timedelta(minutes=1) <= now]
        rows.extend(received)
        if not received: missing_dates.append(str(today))
        requests.append({'route': 'intraday', 'start': str(today), 'end': str(today), 'received': len(received)})
    existing = await db.get_ohlcv_range(ticker, str(start), str(end)+' 23:59:59', interval='1m')
    keys = {canonical(r['date']) for r in existing}
    missing = [r for r in rows if r['date'] not in keys]
    # Never relabel old symbols, replace another source, or rewrite old signals.
    inserted = await db.upsert_ohlcv_batch(ticker, missing, '1m') if missing else 0
    return {'ticker':ticker,'start':str(start),'end':str(end),'received':len(rows),'inserted':inserted,
            'status': 'not_applicable' if not days else 'partial',
            'reason_code': 'non_trading_date' if not days else 'empty_unverified' if not rows else 'pending_coverage_check',
            'coverage_status': 'pending_recheck', 'missing_dates': missing_dates, 'requests': requests,
            'preserved':len(rows)-len(missing),'source':'fubon_neo','source_documentation':SOURCE,
            'notice':'僅補來源提供的缺棒；沒有成交或來源缺漏不製造零量K線。'}
