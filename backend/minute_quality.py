"""Missing intervals remain unknown unless a continuous source proves no trades."""
from datetime import datetime, time, timedelta
from stock_bar_time import instant


def covered_no_trade(stamp, evidence, now):
    for row in evidence or []:
        try:
            if (row.get('status') == 'verified_no_trade' and row.get('continuous') is True
                    and row.get('source') and row['volume_start'] == row['volume_end']
                    and row.get('volume_start') is not None
                    and instant(row['start']) <= stamp and instant(row['end']) >= stamp + timedelta(minutes=1)
                    and instant(row['observed_at']) <= now):
                return True
        except (ValueError, KeyError, TypeError):
            continue
    return False


def missing_between(start, end, evidence, now):
    """Half-open interval; the closing call auction has no continuous minute bars."""
    while start < end:
        if not time(13, 25) <= start.time().replace(tzinfo=None) < time(13, 30):
            if not covered_no_trade(start, evidence, now):
                return True
        start += timedelta(minutes=1)
    return False


def describe_gaps(rows, plan, now, trading_dates=(), no_trade=()):
    now = instant(now)
    admitted = instant(plan['created_at']) if plan.get('created_at') else None
    observed = {instant(r.get('time') or r['date']) for r in rows}
    missing, verified = [], 0
    days = sorted(set(trading_dates) | {str(t.date()) for t in observed if str(t.date()) > plan['signal_date']})
    if admitted: days = [str(now.date())]
    for day in days:
        start = datetime.combine(datetime.fromisoformat(day).date(), time(9), now.tzinfo)
        end = min(now.replace(second=0, microsecond=0), start.replace(hour=13, minute=31))
        if admitted:
            start = max(start, admitted.replace(second=0, microsecond=0) + (timedelta(minutes=1) if admitted.second or admitted.microsecond else timedelta()))
        while start < end:
            if start not in observed and not time(13,25) <= start.time().replace(tzinfo=None) < time(13,30):
                if covered_no_trade(start, no_trade, now): verified += 1
                else: missing.append(start)
            start += timedelta(minutes=1)
    ranges = []
    for stamp in missing:
        if ranges and instant(ranges[-1]['end']) == stamp:
            ranges[-1]['end'] = (stamp+timedelta(minutes=1)).isoformat()
        else: ranges.append({'start':stamp.isoformat(), 'end':(stamp+timedelta(minutes=1)).isoformat()})
    return {'missing_minutes':len(missing), 'verified_no_trade_minutes':verified, 'ranges':ranges[:30],
            'range_count':len(ranges), 'status':'missing' if missing else 'covered',
            'reason':'缺成交與漏收尚未區分，不補造價格' if missing else '已完成分鐘覆蓋檢查'}
