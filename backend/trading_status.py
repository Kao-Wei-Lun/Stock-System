"""Date-aware security eligibility. Unknown evidence never removes a denominator."""
from datetime import date, datetime, time, timedelta

KINDS = {'listed', 'listed_observed', 'delisted', 'suspended', 'emerging_traded'}
LABELS = {'not_yet_listed': '尚未掛牌', 'delisted': '已終止上市櫃',
          'suspended': '全日停止／暫停交易', 'no_trade': '收盤核實無成交', 'market_alias': '已轉市場／舊市場代碼',
          'prelisting_emerging_trade': '上櫃前的興櫃成交'}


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
    day_start = datetime.combine(day, time())
    next_day_start = day_start + timedelta(days=1)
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
        observed = [as_datetime(e['effective_from']) for e in rows if e['kind']=='listed_observed'
                    and as_datetime(e['effective_from']) <= opening
                    and e.get('effective_to') and as_datetime(e['effective_to']) >= closing]
        if observed:
            past_listing = max(observed + ([past_listing] if past_listing else []))
        chosen = None
        if listed and listed[0][0] > opening:
            chosen = dict(listed[0][1], reason='not_yet_listed')
        for e in sorted(rows, key=lambda e: as_datetime(e['effective_from'])):
            if e['kind'] in {'listed', 'listed_observed', 'emerging_traded'}:
                continue
            start = as_datetime(e['effective_from'])
            end = as_datetime(e['effective_to']) if e.get('effective_to') else None
            # Relisting starts a new lifecycle; an older delisting cannot persist.
            if e['kind'] == 'delisted' and past_listing and start < past_listing:
                continue
            if start <= opening and (end is None or end >= closing):
                if chosen is None or e['kind'] == 'delisted':
                    chosen = dict(e, reason=e['kind'])
        other = ticker.split('.')[0] + ('.TW' if ticker.endswith('.TWO') else '.TWO')
        own_start = max((stamp for stamp,_ in listed if stamp <= opening), default=None)
        other_listings = [e for e in grouped.get(other,[]) if e['kind']=='listed'
                          and as_datetime(e['effective_from']) <= opening
                          and (own_start is None or as_datetime(e['effective_from']) > own_start)]
        if other_listings:
            # Positive official listing in the other market proves the old alias
            # is outside this market's cohort. Provider bars under a wrong suffix
            # remain stored for audit, but cannot count as a second security.
            chosen = dict(max(other_listings,key=lambda e:as_datetime(e['effective_from'])),reason='market_alias')
        if (chosen and chosen['reason'] == 'not_yet_listed'
                and chosen.get('source') == 'tpex_listed' and ticker.endswith('.TWO') and not observed):
            # The broker can return emerging-market history under a code now
            # listed on TPEx. Accept only an official, date-bounded reconciliation.
            for event in rows:
                if (event['kind'] == 'emerging_traded' and event.get('source') == 'tpex_emerging_daily'
                        and event.get('source_url') and event.get('event_key') and event.get('effective_to')
                        and as_datetime(event['effective_from']) == day_start
                        and as_datetime(event['effective_to']) == next_day_start):
                    chosen = dict(event, reason='prelisting_emerging_trade')
                    break
        if chosen:
            detail = {'ticker': ticker, 'reason': chosen['reason'], 'label': LABELS[chosen['reason']],
                      'effective_from': str(chosen['effective_from']),
                      'effective_to': str(chosen.get('effective_to') or ''),
                      'source': chosen.get('source'), 'source_url': chosen.get('source_url'),
                      'event_key': chosen.get('event_key')}
            if ticker in valid and chosen['reason'] not in ('market_alias', 'prelisting_emerging_trade'):
                conflicts.append(detail)
            else:
                excluded[ticker] = detail
    return excluded, conflicts
