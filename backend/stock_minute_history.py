"""Bounded, missing-only backfill from the same provider as intraday bars."""
from datetime import date, datetime, timedelta, time
import math
import re
from zoneinfo import ZoneInfo
from stock_bar_time import canonical

TZ = ZoneInfo('Asia/Taipei')
SOURCE = 'https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/historical/candles/'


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


async def backfill_minutes(manager, db, ticker, start, end, *, today=None):
    today = today or datetime.now(TZ).date()
    start,end = date.fromisoformat(str(start)),date.fromisoformat(str(end))
    if start > end or (end-start).days > 31 or end >= today or start < date(2023,5,23):
        raise ValueError('歷史回補限已完成日期、每次至多32天，且不得早於2023-05-23')
    payload = await manager.fetch_stock_historical_candles(ticker.split('.')[0], from_date=str(start), to_date=str(end), timeframe='1', adjusted=False, sort='asc')
    rows = validated_minutes(payload, ticker, start, end)
    existing = await db.get_ohlcv_range(ticker, str(start), str(end)+' 23:59:59', interval='1m')
    keys = {canonical(r['date']) for r in existing}
    missing = [r for r in rows if r['date'] not in keys]
    # Never relabel old symbols, replace another source, or rewrite old signals.
    inserted = await db.upsert_ohlcv_batch(ticker, missing, '1m') if missing else 0
    return {'ticker':ticker,'start':str(start),'end':str(end),'received':len(rows),'inserted':inserted,
            'preserved':len(rows)-len(missing),'source':'fubon_neo','source_documentation':SOURCE,
            'notice':'僅補來源提供的缺棒；沒有成交或來源缺漏不製造零量K線。'}
