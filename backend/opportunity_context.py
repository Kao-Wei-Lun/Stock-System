"""Descriptive watchlist context; never changes frozen price signals or sizes orders."""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
import math
from statistics import mean
from zoneinfo import ZoneInfo
from stock_bar_time import normalized

TZ = ZoneInfo('Asia/Taipei')


def _time(value):
    result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return result.replace(tzinfo=TZ) if result.tzinfo is None else result.astimezone(TZ)


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def build_intraday_context(minute_rows, daily_rows, now):
    now = _time(now)
    today = now.date().isoformat()
    volume = {'status': 'unavailable', 'ratio': None, 'sample_count': None, 'sample_dates': [],
              'excluded_dates': [], 'cutoff': None, 'source': None,
              'reason': '尚無今日已完成分鐘資料', 'baseline': '前五個有日K交易日，至少三天同來源完整同時段資料'}
    quote = {'status': 'unavailable', 'change_pct': None, 'reason': '缺少最新完成分鐘或前一交易日收盤'}
    result = {'same_time_volume': volume, 'price_context': quote}
    grouped = defaultdict(list)
    try:
        minute_rows = normalized([r for r in minute_rows if _time(r.get('time') or r.get('date')) + timedelta(minutes=1) <= now])
        for row in minute_rows:
            dt = _time(row.get('time') or row.get('date'))
            if dt + timedelta(minutes=1) <= now and time(9) <= dt.time().replace(tzinfo=None) <= time(13, 30):
                grouped[dt.date().isoformat()].append((dt, row))
    except (ValueError, TypeError, KeyError):
        volume['reason'] = '分鐘時間格式無效'
        return result
    current = sorted(grouped.get(today, []), key=lambda item: item[0])
    if not current:
        return result
    last_time, last = current[-1]
    expected = min(now, datetime.combine(now.date(), time(13, 31), TZ))
    if (expected - last_time - timedelta(minutes=1)).total_seconds() > 180:
        volume['reason'] = '今日分鐘資料已過期'
        return result
    volume['cutoff'] = last_time.isoformat()
    daily = defaultdict(list)
    for row in daily_rows:
        day = str(row.get('date', ''))[:10]
        try:
            datetime.strptime(day, '%Y-%m-%d')
        except ValueError:
            continue
        if day < today:
            daily[day].append(row)
    dates = sorted(daily)[-5:]
    close = _number(last.get('close'))
    if dates and len(daily[dates[-1]]) == 1:
        prior = _number(daily[dates[-1]][0].get('close'))
        if prior is not None and prior > 0 and close is not None and close > 0:
            quote.update(status='available', close=close, previous_close=prior, previous_date=dates[-1],
                         as_of=last_time.isoformat(), change_pct=round((close / prior - 1) * 100, 4), reason='')

    # Compare identical complete prefixes. Never fill absent bars with zero or
    # cherry-pick older liquid days when the latest five have missing history.
    length = (last_time.hour * 60 + last_time.minute) - 9 * 60 + 1
    def cumulative(day):
        start = datetime.combine(datetime.fromisoformat(day).date(), time(9), TZ)
        end = start + timedelta(minutes=length - 1)
        rows = sorted((item for item in grouped.get(day, []) if item[0] <= end), key=lambda item: item[0])
        stamps=[dt for dt,_ in rows]
        # 13:25–13:29 is closing call-auction collection, not continuous matching.
        # Do not synthesize bars; still require all other minutes and the 13:30 print.
        required={start+timedelta(minutes=i) for i in range(length) if not 265<=i<270}
        if len(stamps)!=len(set(stamps)) or not required.issubset(stamps) or any(dt.second or dt.microsecond for dt in stamps):
            return None, None, '缺棒、重複或非整分鐘'
        values = [_number(row.get('volume')) for _, row in rows]
        if any(v is None or v < 0 for v in values):
            return None, None, '成交量無效'
        sources = {str(row.get('source') or '').strip() for _, row in rows}
        if len(sources) != 1 or '' in sources:
            return None, None, '來源不明或同日混用來源'
        total = sum(values)
        if not math.isfinite(total):
            return None, None, '累積成交量無效'
        return total, sources.pop(), ''

    total, source, reason = cumulative(today)
    if reason:
        volume['reason'] = reason
        return result
    volume.update(current_volume=total, source=source)
    samples = []
    for day in dates:
        value, previous_source, reason = cumulative(day)
        if not reason and previous_source != source:
            reason = '歷史與今日來源不同，無法確認量單位一致'
        if not reason and value <= 0:
            reason = '歷史同時段累積量為零'
        if reason:
            volume['excluded_dates'].append({'date': day, 'reason': reason})
        else:
            samples.append(value)
            volume['sample_dates'].append(day)
    volume['sample_count'] = len(samples)
    if len(samples) < 3:
        volume['reason'] = f'僅 {len(samples)} 天完整同來源歷史，至少需要 3 天'
        return result
    average = mean(samples)
    volume.update(status='available', ratio=round(total / average, 4), average_volume=average, reason='')
    return result


def summarize_watchlist(items):
    """One vote per ticker; this is explicitly not full-market breadth."""
    grouped = defaultdict(list)
    for item in items:
        if item.get('ticker'):
            grouped[item['ticker']].append(item)
    counts = Counter()
    sectors = defaultdict(Counter)
    for ticker, plans in grouped.items():
        quote = plans[0].get('price_context') or {}
        change = _number(quote.get('change_pct'))
        valid = (change is not None and quote.get('status') == 'available'
                 and all(p.get('quality') == 'current' and p.get('price_context') == quote for p in plans))
        state = ('up' if change > 0 else 'down' if change < 0 else 'unchanged') if valid else 'unavailable'
        names = {str(p.get('sector') or '未分類') for p in plans}
        sector = names.pop() if len(names) == 1 else '分類不一致'
        counts[state] += 1
        sectors[sector][state] += 1
    def stats(counter):
        valid = sum(counter[k] for k in ('up', 'down', 'unchanged'))
        return {**{k: counter[k] for k in ('up', 'down', 'unchanged', 'unavailable')},
                'valid_count': valid, 'total_count': sum(counter.values()),
                'up_ratio_pct': round(counter['up'] / valid * 100, 2) if valid else None}
    return {'scope': 'tracked_stock_watchlist', 'label': '追蹤股票名單廣度（非全市場）',
            **stats(counts), 'sectors': [{'sector': name, **stats(value)} for name, value in sorted(sectors.items())],
            'notice': '以完成分鐘收盤對前一已知日K收盤；未校正除權息，缺資料不算平盤。'}
