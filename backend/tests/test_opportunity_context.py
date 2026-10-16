from datetime import datetime, timedelta
import copy

import pytest

from opportunity_context import build_intraday_context, summarize_watchlist, TZ

NOW = '2026-10-08T09:03:30+08:00'


def fixture():
    days = ['2026-09-30', '2026-10-01', '2026-10-02', '2026-10-05', '2026-10-06', '2026-10-07']
    daily = [dict(date=day, close=100) for day in days]
    rows = []
    for day in days + ['2026-10-08']:
        start = datetime.fromisoformat(day).replace(hour=9, tzinfo=TZ)
        rows += [dict(date=(start + timedelta(minutes=i)).isoformat(), close=102,
                      volume=20 if day == '2026-10-08' else 10, source='fubon_neo') for i in range(3)]
    return rows, daily


def test_closing_call_auction_gap_is_expected_but_regular_missing_minute_is_not():
    days=['2026-10-05','2026-10-06','2026-10-07','2026-10-08'];rows=[]
    for day in days:
        start=datetime.fromisoformat(day).replace(hour=9,tzinfo=TZ)
        rows += [dict(date=(start+timedelta(minutes=i)).isoformat(),close=102,volume=10,source='fubon_neo') for i in range(271) if not 265<=i<270]
    daily=[dict(date=d,close=100) for d in days[:-1]]
    result=build_intraday_context(rows,daily,'2026-10-08T13:31:00+08:00')['same_time_volume']
    assert result['status']=='available' and result['ratio']==1
    rows=[r for r in rows if r['date']!='2026-10-08T10:00:00+08:00']
    assert build_intraday_context(rows,daily,'2026-10-08T13:31:00+08:00')['same_time_volume']['status']=='unavailable'


def test_identical_prefix_previous_five_days_only_and_unfinished_bars_excluded():
    rows, daily = fixture()
    rows.append(dict(date='2026-10-08T09:03:00+08:00', close=900, volume=99999, source='other'))
    daily.append(dict(date='2026-10-08', close=900))
    result = build_intraday_context(rows, daily, NOW)
    volume = result['same_time_volume']
    assert volume['ratio'] == 2 and volume['current_volume'] == 60 and volume['average_volume'] == 30
    assert volume['sample_count'] == 5 and '2026-09-30' not in volume['sample_dates']
    assert result['price_context']['change_pct'] == 2
    assert result['price_context']['previous_date'] == '2026-10-07'


@pytest.mark.parametrize('mode', ['gap', 'duplicate', 'negative', 'nan', 'missing_source', 'mixed_source'])
def test_current_incomplete_or_incomparable_volume_is_unknown(mode):
    rows, daily = fixture()
    if mode == 'gap': rows.pop(-2)
    elif mode == 'duplicate': rows.append({**rows[-1], 'volume': 999})
    elif mode == 'negative': rows[-1]['volume'] = -1
    elif mode == 'nan': rows[-1]['volume'] = float('nan')
    elif mode == 'missing_source': rows[-1].pop('source')
    else: rows[-1]['source'] = 'yahoo'
    result = build_intraday_context(rows, daily, NOW)['same_time_volume']
    assert result['status'] == 'unavailable' and result['ratio'] is None
    assert result['sample_count'] is None  # A failed current prefix is not zero historical coverage.


def test_missing_history_does_not_cherry_pick_older_day_or_mix_sources():
    rows, daily = fixture()
    for row in rows:
        if row['date'][:10] in ('2026-10-05', '2026-10-06', '2026-10-07'):
            row['source'] = 'yahoo'
    result = build_intraday_context(rows, daily, NOW)['same_time_volume']
    assert result['ratio'] is None and result['sample_count'] == 2
    assert len(result['excluded_dates']) == 3
    assert '2026-09-30' not in result['sample_dates']


def test_three_valid_days_are_enough_but_zero_denominator_is_not():
    rows, daily = fixture()
    rows = [r for r in rows if r['date'][:10] not in ('2026-10-01', '2026-10-02')]
    result = build_intraday_context(rows, daily, NOW)['same_time_volume']
    assert result['sample_count'] == 3 and result['ratio'] == 2
    for row in rows:
        if row['date'][:10] != '2026-10-08': row['volume'] = 0
    assert build_intraday_context(rows, daily, NOW)['same_time_volume']['ratio'] is None


def test_stale_and_future_only_data_do_not_produce_live_context():
    rows, daily = fixture()
    result = build_intraday_context(rows, daily, '2026-10-08T09:10:00+08:00')
    assert result['same_time_volume']['ratio'] is None and result['price_context']['change_pct'] is None
    assert build_intraday_context(rows, daily, '2026-10-08T08:59:00+08:00')['same_time_volume']['ratio'] is None


def test_breadth_deduplicates_tickers_and_never_counts_missing_as_unchanged():
    def item(ticker, change, quality='current', sector='電子'):
        return dict(ticker=ticker, quality=quality, sector=sector,
                    price_context=dict(status='available', change_pct=change))
    items = [item('A', 2), item('A', 2), item('B', -1), item('C', 0), item('D', 1, 'stale')]
    result = summarize_watchlist(items)
    assert result['total_count'] == 4 and result['valid_count'] == 3
    assert result['up'] == result['down'] == result['unchanged'] == result['unavailable'] == 1
    assert result['up_ratio_pct'] == 33.33
    assert result['sectors'][0]['total_count'] == 4 and result['scope'] == 'tracked_stock_watchlist'
    items[1]['quality'] = 'revised'
    assert summarize_watchlist(items)['up'] == 0
    assert summarize_watchlist([])['up_ratio_pct'] is None
