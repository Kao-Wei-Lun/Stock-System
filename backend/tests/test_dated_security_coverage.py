from datetime import timezone
import pytest
from repositories.market_data import MarketDataMixin
from taiwan_history_backfill_service import TaiwanHistoryBackfillService


@pytest.mark.anyio
async def test_session_query_retains_cross_market_listing_and_full_day_events_only():
    import sqlite3
    from repositories.trading_status import TradingStatusMixin
    from trading_status import classify_exclusions

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('''CREATE TABLE tw_security_events (event_key, ticker, kind, effective_from,
        effective_to, source, source_url, verified)''')
    rows = [
        ('1001.TW', 'delisted', '2026-08-01 00:00:00', None),
        ('1001.TW', 'listed_observed', '2026-12-21 00:00:00', '2026-12-22 00:00:00'),
        ('1002.TW', 'suspended', '2026-12-21 09:00:00', '2026-12-21 13:30:00'),
        ('1003.TW', 'suspended', '2026-12-21 09:01:00', '2026-12-21 13:30:00'),
        ('1004.TW', 'listed', '2026-12-23 00:00:00', None),
        ('1005.TWO', 'listed', '2026-12-20 00:00:00', None),
        ('1006.TW', 'listed_observed', '2026-12-20 00:00:00', '2026-12-21 00:00:00'),
    ]
    conn.executemany("INSERT INTO tw_security_events VALUES(?,?,?,?,?,'official','',1)",
                     [(str(n), *row) for n, row in enumerate(rows)])

    class Reader(TradingStatusMixin):
        async def _fetchall(self, sql, params):
            sql = sql.replace('FORCE INDEX (idx_security_event_kind)', '').replace('%s', '?')
            return [dict(r) for r in conn.execute(sql, tuple(str(v) for v in params))]

    day = '2026-12-21'
    tickers = [f'{n}.TW' for n in range(1001, 1007)]
    reader = Reader()
    selected = await reader.get_security_status_events_for_day(day)
    history = await reader.get_security_status_events()
    conn.close()
    assert len(selected) == 5
    for valid in ([], ['1002.TW']):
        assert classify_exclusions(tickers, selected, day, valid) == classify_exclusions(tickers, history, day, valid)


class Repository(MarketDataMixin):
    async def _fetchall(self, *args): return []
    async def list_tw_equity_universe(self, **kwargs):
        assert kwargs['active_only'] is False  # snapshot disappearance is not delisting
        return [dict(ticker=f'{i}.TW', symbol=str(i), is_active=i != 1002) for i in range(1001, 1007)]
    async def get_latest_ohlcv_many(self, tickers, interval): return {}
    async def get_ohlcv_on_date_many(self, tickers, target_date, interval):
        valid = dict(date=target_date, open=100, high=102, low=99, close=101, volume=10, source='fubon_neo')
        return {t: bar for t, bar in {'1001.TW':valid, '1006.TW':{**valid, 'source':'yahoo_finance'}}.items() if t in tickers}
    async def get_security_status_events(self):
        return [dict(ticker=t,kind=k,effective_from=s,effective_to=e,verified=True,source='official') for t,k,s,e in [
            ('1002.TW','delisted','2026-10-15',None),
            ('1003.TW','suspended','2026-10-15','2026-10-16 09:00'),
            ('1005.TW','listed','2026-10-16',None),
        ]]


@pytest.mark.anyio
async def test_official_exclusions_history_resumption_unknown_and_invalid_bar():
    repo = Repository()
    day = await repo.get_tw_analysis_kline_coverage(target_date='2026-10-15')
    assert day['universe_count'] == 6 and day['required_traded_count'] == 3
    assert day['latest_covered_count'] == 1 and day['report_ready_coverage_pct'] == 33.33
    assert day['exclusion_counts'] == {'delisted':1,'suspended':1,'not_yet_listed':1}
    assert day['unresolved_tickers'] == ['1004.TW','1006.TW']
    previous = await repo.get_tw_analysis_kline_coverage(target_date='2026-10-14')
    assert previous['required_traded_count'] == 5 and '1002.TW' in previous['unresolved_tickers']
    next_day = await repo.get_tw_analysis_kline_coverage(target_date='2026-10-16')
    assert next_day['exclusion_counts'] == {'delisted':1}
    assert '1003.TW' in next_day['unresolved_tickers'] and '1005.TW' in next_day['unresolved_tickers']


@pytest.mark.anyio
async def test_backfill_and_report_use_same_eligible_missing_set():
    repo = Repository()
    service = TaiwanHistoryBackfillService(repo, None, None, timezone.utc, intervals=('1d',))
    rows = await repo.list_tw_equity_universe(active_only=False)
    for day in ['2026-10-15','2026-10-16']:
        coverage = await repo.get_tw_analysis_kline_coverage(target_date=day)
        gaps = await service._filter_tickers_with_history_gaps(rows,target_date=day)
        assert sorted(r['ticker'] for r in gaps) == coverage['unresolved_tickers']
        assert service._last_gap_exclusions == coverage['exclusions']


@pytest.mark.anyio
async def test_conflicting_valid_bar_remains_in_denominator():
    class Conflict(Repository):
        async def get_security_status_events(self):
            return [dict(ticker='1001.TW',kind='delisted',effective_from='2026-10-15',verified=True)]
    day = await Conflict().get_tw_analysis_kline_coverage(target_date='2026-10-15')
    assert day['excluded_count'] == 0 and day['required_traded_count'] == 6
    assert day['status_conflicts'][0]['ticker'] == '1001.TW'


@pytest.mark.anyio
async def test_wrong_market_alias_is_not_counted_twice_even_with_provider_bar():
    class Transferred(Repository):
        async def get_security_status_events(self):
            return [dict(ticker='1001.TWO',kind='listed',effective_from='2026-10-15',verified=True)]
    day = await Transferred().get_tw_analysis_kline_coverage(target_date='2026-10-15')
    assert day['exclusion_counts'] == {'market_alias':1}
    assert day['latest_covered_count'] == 0 and day['required_traded_count'] == 5
    assert not day['status_conflicts']
    before = await Transferred().get_tw_analysis_kline_coverage(target_date='2026-10-14')
    assert before['latest_covered_count'] == 1 and before['excluded_count'] == 0


@pytest.mark.anyio
async def test_positive_membership_observation_resolves_old_issuer_delisting_only_on_that_day():
    class Reused(Repository):
        async def get_security_status_events(self):
            return [dict(ticker='1001.TW',kind=k,effective_from=s,effective_to=e,verified=True) for k,s,e in [
                ('listed','1995-11-17',None), ('delisted','2002-11-04',None),
                ('listed_observed','2026-10-15','2026-10-16')]]
    day = await Reused().get_tw_analysis_kline_coverage(target_date='2026-10-15')
    assert not day['status_conflicts'] and not day['exclusions']
    before = await Reused().get_tw_analysis_kline_coverage(target_date='2026-10-14')
    assert before['status_conflicts'][0]['ticker'] == '1001.TW'


def test_confirmed_emerging_trade_is_excluded_only_on_its_observed_day():
    from trading_status import classify_exclusions

    ticker = '7869.TWO'
    listing = {'ticker': ticker, 'kind': 'listed', 'effective_from': '2026-11-26',
               'source': 'tpex_listed', 'verified': True}
    emerging = {'ticker': ticker, 'kind': 'emerging_traded', 'effective_from': '2026-11-25',
                'effective_to': '2026-11-26', 'source': 'tpex_emerging_daily', 'verified': True,
                'source_url': 'https://www.tpex.org.tw/www/zh-tw/emerging/historical', 'event_key': 'evidence'}
    excluded, conflicts = classify_exclusions([ticker], [listing, emerging], '2026-11-25', [ticker])
    assert not conflicts and excluded[ticker]['reason'] == 'prelisting_emerging_trade'
    excluded, conflicts = classify_exclusions([ticker], [listing, emerging], '2026-11-24', [ticker])
    assert not excluded and conflicts[0]['reason'] == 'not_yet_listed'
    assert classify_exclusions([ticker], [listing, emerging], '2026-11-26', [ticker]) == ({}, [])
