"""Date-aware security eligibility. Unknown evidence never removes a denominator."""
from datetime import date, datetime, time

KINDS = {'listed', 'delisted', 'suspended'}
LABELS = {'not_yet_listed': '尚未掛牌', 'delisted': '已終止上市櫃',
          'suspended': '全日停止／暫停交易', 'no_trade': '收盤核實無成交'}


def as_datetime(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def classify_exclusions(tickers, events, target_date, valid_tickers=()):
    """Use exchange session intervals, not today's flags, to evaluate a past date.

    A halt ending before the close is not a full-day halt. Existing valid bars
    contradict an exclusion: retain those bars in the denominator for review.
    """
    day = date.fromisoformat(target_date)
    opening, closing = datetime.combine(day, time(9)), datetime.combine(day, time(13, 30))
    grouped = {}
    for event in events:
        if event.get('kind') in KINDS and event.get('verified'):
            grouped.setdefault(event['ticker'], []).append(event)
    excluded, conflicts = {}, []
    valid = set(valid_tickers)
    for ticker in tickers:
        rows = grouped.get(ticker, [])
        listed = sorted(((as_datetime(e['effective_from']), e) for e in rows if e['kind'] == 'listed'), key=lambda x: x[0])
        past_listing = max((stamp for stamp, _ in listed if stamp <= opening), default=None)
        chosen = None
        if listed and listed[0][0] > opening:
            chosen = dict(listed[0][1], reason='not_yet_listed')
        for e in sorted(rows, key=lambda e: as_datetime(e['effective_from'])):
            if e['kind'] == 'listed':
                continue
            start = as_datetime(e['effective_from'])
            end = as_datetime(e['effective_to']) if e.get('effective_to') else None
            # Relisting starts a new lifecycle; an older delisting cannot persist.
            if e['kind'] == 'delisted' and past_listing and start < past_listing:
                continue
            if start <= opening and (end is None or end >= closing):
                if chosen is None or e['kind'] == 'delisted':
                    chosen = dict(e, reason=e['kind'])
        if chosen:
            detail = {'ticker': ticker, 'reason': chosen['reason'], 'label': LABELS[chosen['reason']],
                      'effective_from': str(chosen['effective_from']),
                      'effective_to': str(chosen.get('effective_to') or ''),
                      'source': chosen.get('source'), 'source_url': chosen.get('source_url'),
                      'event_key': chosen.get('event_key')}
            if ticker in valid:
                conflicts.append(detail)
            else:
                excluded[ticker] = detail
    return excluded, conflicts
