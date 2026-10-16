"""Taiwan stock bar identity. Never resolve conflicting prices by choosing a winner."""
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Taipei')


def stock_minutes(ticker, interval):
    return str(ticker).endswith(('.TW', '.TWO')) and interval in ('1m', '5m', '15m', '30m', '60m', '1h')


def instant(value):
    dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def canonical(value):
    dt = instant(value)
    if dt.second or dt.microsecond:
        raise ValueError('股票分鐘時間不是整分鐘')
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def normalized(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[canonical(row.get('date') or row.get('time'))].append(row)
    result = []
    for stamp, group in sorted(groups.items()):
        # adj_close is not a minute execution price. Preserve non-null metadata,
        # but any OHLCV/source disagreement blocks use of the whole input.
        signatures = {tuple(str(r.get(k)) if k == 'source' else (float(r[k]) if r.get(k) is not None else None)
                            for k in ('open', 'high', 'low', 'close', 'volume', 'source')) for r in group}
        if len(signatures) != 1:
            raise ValueError(f'股票分鐘重複衝突：{stamp}')
        row = dict(next((r for r in group if r.get('adj_close') is not None), group[0]))
        row['date'] = stamp
        if 'time' in row:
            row['time'] = stamp
        result.append(row)
    return result


def query_bounds(start, end):
    """Index-friendly superset covering legacy local/UTC strings; filter after parsing."""
    low = instant(start)
    high = instant(end)
    if len(str(end)) == 10:
        high += timedelta(days=1, microseconds=-1)
    return ((low.date() - timedelta(days=1)).isoformat(),
            (high.date() + timedelta(days=1)).isoformat(), low, high)


def select_range(rows, low, high):
    return normalized([r for r in rows if low <= instant(r['date']) <= high])
