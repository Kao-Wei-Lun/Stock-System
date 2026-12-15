import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import screener_engine as module
from screener_engine import ScreenerEngine, normalize_screener_filters
from repositories.market_data import MarketDataMixin
from repositories.taiwan_chip import TaiwanChipMixin
from repositories.intelligence import IntelligenceMixin


@pytest.mark.anyio
async def test_batch_history_bounds_each_symbol_and_preserves_cutoff_and_order():
    repo = MarketDataMixin()
    repo._fetchall = AsyncMock(return_value=[
        {"ticker":"2330.TW","date":"2026-10-20","close":20},
        {"ticker":"2330.TW","date":"2026-10-19","close":19}])
    result = await repo.get_recent_ohlcv_rows_many(["2330.TW", "2317.TW"], end_date="2026-10-20")
    assert [r["close"] for r in result["2330.TW"]] == [19, 20]
    assert result["2317.TW"] == []
    sql, params = repo._fetchall.call_args.args
    assert sql.count("LIMIT %s") == 2 and sql.count("`date`<=%s") == 2
    assert params == ("2330.TW", "1d", "2026-10-20", 260, "2317.TW", "1d", "2026-10-20", 260)
    repo._fetchall = AsyncMock(return_value=[])
    await repo.get_recent_ohlcv_rows_many([f"{i}.TW" for i in range(130)])
    assert repo._fetchall.await_count == 3


@pytest.mark.anyio
async def test_chip_batch_keeps_official_sources_and_newest_first():
    repo = TaiwanChipMixin()
    repo._fetchall = AsyncMock(return_value=[
        {"ticker":"2330.TW", "snapshot_date":"2026-10-19", "id":1, "summary_json":'{"bias":"bearish"}'},
        {"ticker":"2330.TW", "snapshot_date":"2026-10-20", "id":2, "summary_json":'{"bias":"bullish"}'}])
    result = await repo.list_taiwan_chip_snapshots_many(["2330.TW"], limit=20, end_date="2026-10-20")
    assert result["2330.TW"][0]["summary"]["bias"] == "bullish"
    sql, params = repo._fetchall.call_args.args
    assert "`snapshot_date`<=%s" in sql and "`source` IN" in sql
    assert params == ("2330.TW", "2026-10-20", "twse_t86", "tpex_3itrade_hedge", 20)


@pytest.mark.anyio
async def test_identical_requests_share_work_and_one_cancel_does_not_cancel_others(monkeypatch):
    engine = ScreenerEngine()
    entered, release = asyncio.Event(), asyncio.Event()
    async def compute(filters):
        entered.set()
        await release.wait()
        return {"total":42}
    worker = AsyncMock(side_effect=compute)
    monkeypatch.setattr(engine, "_run", worker)
    first = asyncio.create_task(engine.run({"market":"TW"}))
    await entered.wait()
    second = asyncio.create_task(engine.run({"market":"TW"}))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError): await first
    release.set()
    assert await second == {"total":42}
    assert worker.await_count == 1
    await asyncio.sleep(0)
    assert not engine._inflight


@pytest.mark.anyio
async def test_failed_scan_can_be_retried(monkeypatch):
    engine = ScreenerEngine()
    worker = AsyncMock(side_effect=[ValueError("failed"), {"total":0}])
    monkeypatch.setattr(engine,"_run",worker)
    with pytest.raises(ValueError): await engine.run({})
    assert await engine.run({}) == {"total":0}
    assert worker.await_count == 2


@pytest.mark.anyio
async def test_different_live_filters_share_market_inputs(monkeypatch):
    module._screen_cache.clear()
    database = SimpleNamespace(
        list_macro_snapshots=AsyncMock(return_value=[]),
        list_screenable_tickers=AsyncMock(return_value=[]),
        get_tw_universe_coverage=AsyncMock(return_value={'universe_count': 2000}),
    )
    monkeypatch.setattr(module, 'db', database)
    engine = ScreenerEngine()
    results = await asyncio.gather(engine.run({'market': 'TW', 'search': '2330'}),
                                   engine.run({'market': 'TW', 'search': '8069'}))
    database.list_screenable_tickers.assert_awaited_once_with(limit=5000)
    database.get_tw_universe_coverage.assert_awaited_once_with('1d', include_row_count=False)
    assert [result['filters']['search'] for result in results] == ['2330', '8069']
    assert results[0]['data_coverage'] == results[1]['data_coverage']
    module._screen_cache.clear()


@pytest.mark.anyio
async def test_cache_starts_after_slow_scan_and_expires_after_completion(monkeypatch):
    module._screen_cache.clear()
    clock = [100.0]
    monkeypatch.setattr(module,"time",SimpleNamespace(monotonic=lambda:clock[0]))
    async def universe(**kwargs):
        clock[0] += 40
        return []
    database = SimpleNamespace(list_macro_snapshots=AsyncMock(return_value=[]),
                               list_screenable_tickers=AsyncMock(side_effect=universe))
    monkeypatch.setattr(module,"db",database)
    engine = ScreenerEngine()
    first = await engine.run({"market":"US"})
    clock[0] += 29
    assert await engine.run({"market":"US"}) is first
    assert database.list_screenable_tickers.await_count == 1
    clock[0] += 2
    await engine.run({"market":"US"})
    assert database.list_screenable_tickers.await_count == 2
    module._screen_cache.clear()


@pytest.mark.anyio
async def test_screen_batches_bound_memory_and_preserve_historical_cutoff(monkeypatch):
    from datetime import date
    database = SimpleNamespace(get_recent_ohlcv_rows_many=AsyncMock(return_value={}),
        list_taiwan_chip_snapshots_many=AsyncMock(return_value={}), list_market_events_many=AsyncMock(return_value={}))
    monkeypatch.setattr(module,"db",database)
    filters = normalize_screener_filters({"market":"TW", "report_date":"2026-10-20"})
    rows = [{"ticker":f"{2300+i}.TW"} for i in range(130)] + [{"ticker":"AAPL"}]
    result = [item async for item in ScreenerEngine()._batches(rows,filters,date(2026,10,20),"2026-10-20",False)]
    assert len(result) == 130
    assert database.get_recent_ohlcv_rows_many.await_count == 3
    assert all(len(call.args[0]) <= 64 and call.kwargs["end_date"] == "2026-10-20"
               and call.kwargs["limit"] == 260
               for call in database.get_recent_ohlcv_rows_many.call_args_list)
    database.list_market_events_many.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("accumulation", [False, True])
async def test_minimal_live_lookback_preserves_all_scores_and_order(monkeypatch, accumulation):
    """Frozen input avoids background sync changing the performance comparison."""
    from datetime import date, timedelta
    import copy
    rows = [{"date": str(date(2025, 1, 1) + timedelta(days=i)),
             "open": 100 + (i % 11) * .2, "close": 101 + (i % 7) * .3,
             "high": 105, "low": 98, "volume": 100000 + i * 100}
            for i in range(260)]
    universe = [{"ticker": ticker, "close": rows[-1]["close"], "volume": 130000,
                 "avg_volume": 100000, "week_52_high": 110, "quote_change_pct": 1}
                for ticker in ["2308.TW", "2317.TW"]]
    full_history = [True]
    async def histories(tickers, limit, **kwargs):
        return {ticker: copy.deepcopy(rows[-(260 if full_history[0] else limit):]) for ticker in tickers}
    database = SimpleNamespace(list_macro_snapshots=AsyncMock(return_value=[]),
        list_screenable_tickers=AsyncMock(return_value=universe),
        get_tw_universe_coverage=AsyncMock(return_value={"universe_count": 2}),
        get_recent_ohlcv_rows_many=AsyncMock(side_effect=histories),
        list_taiwan_chip_snapshots_many=AsyncMock(return_value={}))
    monkeypatch.setattr(module, "db", database)
    filters = {"market": "TW", "sort_by": "accumulation_score" if accumulation else "score"}
    module._screen_cache.clear()
    original = await ScreenerEngine().run(filters)
    module._screen_cache.clear()
    full_history[0] = False
    optimized = await ScreenerEngine().run(filters)
    assert optimized["total"] == original["total"] == 2
    assert optimized["items"] == original["items"]
    assert database.get_recent_ohlcv_rows_many.call_args.kwargs["limit"] == (61 if accumulation else 50)
    module._screen_cache.clear()


@pytest.mark.anyio
async def test_coverage_preserves_empty_denominator_and_counts_missing_symbols():
    repo = MarketDataMixin()
    repo._fetchone = AsyncMock(return_value={"universe_count": 3, "covered_count": 2,
        "ohlcv_rows": 40, "oldest_latest_date": "2026-10-19", "newest_latest_date": "2026-10-20"})
    result = await repo.get_tw_universe_coverage()
    assert result["coverage_pct"] == 66.67 and result["ohlcv_rows"] == 40
    sql, params = repo._fetchone.call_args.args
    assert "LEFT JOIN `ohlcv`" in sql and "COUNT(o.`ticker`)" in sql
    assert "u.`is_active`=1" in sql and params == ("1d",)
    repo._fetchone.return_value = {"universe_count": 0, "covered_count": None}
    assert (await repo.get_tw_universe_coverage())["coverage_pct"] == 0


@pytest.mark.anyio
async def test_live_metadata_filters_skip_irrelevant_io_but_dated_prices_are_not_prefiltered(monkeypatch):
    from datetime import date
    database = SimpleNamespace(get_recent_ohlcv_rows_many=AsyncMock(return_value={}),
        list_taiwan_chip_snapshots_many=AsyncMock(return_value={}))
    monkeypatch.setattr(module, "db", database)
    universe = [{"ticker": "2330.TW", "close": 200}, {"ticker": "2317.TW", "close": 100}]
    filters = normalize_screener_filters({"market": "TW", "min_price": 150})
    results = [item async for item in ScreenerEngine()._batches(universe, filters, date.today(), "2026-10-21", False)]
    assert len(results) == 1
    assert database.get_recent_ohlcv_rows_many.call_args.args[0] == ["2330.TW"]
    filters["report_date"] = "2026-10-20"
    results = [item async for item in ScreenerEngine()._batches(universe, filters, date.today(), "2026-10-21", False)]
    assert len(results) == 2


@pytest.mark.anyio
async def test_screener_cutoff_excludes_late_candles_and_separates_live_quote(monkeypatch):
    from datetime import date, datetime, timedelta
    from types import SimpleNamespace

    session=date(2026,10,20)
    rows=[{'date':str(session-timedelta(days=24-index)), 'open':100+index, 'high':102+index,
           'low':99+index, 'close':101+index, 'volume':100000,
           'updated_at':'2026-10-19T14:00:00+08:00'} for index in range(25)]
    rows[-1]['updated_at']='2026-10-20T16:00:00+08:00'
    ticker='2330.TW'
    universe=[{**rows[-2],'ticker':ticker,'quote_change_pct':3.2,
               'quote_timestamp':'2026-10-20T10:00:00+08:00','quote_source':'fubon_neo'}]

    async def get_history(tickers, **kwargs):
        return {ticker:rows if kwargs.get('known_before') else rows[:-1]}

    database=SimpleNamespace(list_macro_snapshots=AsyncMock(return_value=[]),
                             get_recent_ohlcv_rows=AsyncMock(return_value=[]),
                             list_screenable_tickers=AsyncMock(return_value=universe),
                             get_tw_universe_coverage=AsyncMock(return_value={}),
                             get_recent_ohlcv_rows_many=AsyncMock(side_effect=get_history),
                             list_taiwan_chip_snapshots_many=AsyncMock(return_value={}),
                             list_market_events_many=AsyncMock(return_value={}))
    monkeypatch.setattr(module,'db',database)
    monkeypatch.setattr(module,'_institutional_signal_for_ticker',AsyncMock(return_value=None))
    module._screen_cache.clear()
    try:
        engine=ScreenerEngine()
        filters={'market':'TW','report_date':str(session)}
        preclose='2026-10-20T10:00:00+08:00'
        result=await engine.run({**filters,'analysis_cutoff':preclose,'search':ticker})
        assert result['items']==[] and result['point_in_time']['cutoff']==preclose
        for method in (database.list_screenable_tickers,database.get_tw_universe_coverage,
                       database.get_recent_ohlcv_rows_many,database.list_taiwan_chip_snapshots_many):
            method.assert_not_awaited()
        cutoff='2026-10-20T15:00:00+08:00'
        result=await engine.run({**filters,'analysis_cutoff':cutoff})
        assert result['items']==[] and result['point_in_time']['cutoff']==cutoff
        epoch=datetime.fromisoformat(cutoff).timestamp()
        for method in (database.get_recent_ohlcv_rows_many,database.list_taiwan_chip_snapshots_many,database.list_macro_snapshots):
            assert method.call_args.kwargs['known_before']==epoch
        late=await engine.run({**filters,'analysis_cutoff':'2026-10-20T17:00:00+08:00'})
        assert late['items'][0]['close']==125 and late['items'][0]['price_date']==str(session)
        assert late['items'][0]['quote_snapshot'] is None

        live=(await engine.run({'market':'TW'}))['items'][0]
        assert live['close']==124 and live['price_date']=='2026-10-19' and live['updated_at']=='2026-10-19'
        assert live['change_pct']==0.81 and live['quote_snapshot']['change_pct']==3.2
    finally:
        module._screen_cache.clear()


@pytest.mark.anyio
async def test_dated_search_fans_out_only_to_matching_closed_markets_and_uses_as_of_prices(monkeypatch):
    from datetime import date, timedelta

    session=date(2026,10,20)
    rows=[{'date':str(session-timedelta(days=24-index)), 'open':100+index, 'high':102+index,
           'low':99+index, 'close':101+index, 'volume':100000,
           'updated_at':'2026-10-20T16:00:00+08:00'} for index in range(25)]
    universe=[{'ticker':f'{2400+index}.TW','name':'Other','sector':'Technology','close':999}
              for index in range(140)]
    universe+=[{'ticker':'2330.TW','name':'Foundry','sector':'Technology','close':999},
               {'ticker':'2317.TW','name':'Foundry','sector':'Electronics','close':999},
               {'ticker':'AAPL','name':'Foundry','sector':'Technology','close':999}]
    database=SimpleNamespace(list_macro_snapshots=AsyncMock(return_value=[]),
                             get_recent_ohlcv_rows=AsyncMock(return_value=[]),
                             list_screenable_tickers=AsyncMock(return_value=universe),
                             get_tw_universe_coverage=AsyncMock(return_value={}),
                             get_recent_ohlcv_rows_many=AsyncMock(return_value={'2330.TW':rows}),
                             list_taiwan_chip_snapshots_many=AsyncMock(return_value={}))
    monkeypatch.setattr(module,'db',database)
    module._screen_cache.clear()
    try:
        result=await ScreenerEngine().run({
            'market':'ALL','report_date':str(session),'analysis_cutoff':'2026-10-20T17:00:00+08:00',
            'search':'Foundry','sector':'technology','max_price':150,
        })
        assert [(r['ticker'], r['close']) for r in result['items']]==[('2330.TW',125)]
        database.get_recent_ohlcv_rows_many.assert_awaited_once()
        database.list_taiwan_chip_snapshots_many.assert_awaited_once()
        assert database.get_recent_ohlcv_rows_many.call_args.args[0]==['2330.TW']
        assert database.list_taiwan_chip_snapshots_many.call_args.args[0]==['2330.TW']
    finally:
        module._screen_cache.clear()


@pytest.mark.anyio
async def test_dated_queries_apply_local_version_cutoff_before_limiting_results():
    repo=MarketDataMixin()
    repo._fetchall=AsyncMock(return_value=[])
    epoch=1792481400
    await repo.get_recent_ohlcv_rows_many(['2330.TW'],known_before=epoch,end_date='2026-10-20')
    sql,params=repo._fetchall.call_args.args
    assert 'UNIX_TIMESTAMP(`updated_at`)<=%s ORDER BY' in sql
    assert params==('2330.TW','1d','2026-10-20',epoch,260)
    chip=TaiwanChipMixin()
    chip._fetchall=AsyncMock(return_value=[])
    await chip.list_taiwan_chip_snapshots_many(['2330.TW'],known_before=epoch,end_date='2026-10-20')
    assert 'UNIX_TIMESTAMP(`updated_at`)<=%s' in chip._fetchall.call_args.args[0]
    assert chip._fetchall.call_args.args[1]==('2330.TW','2026-10-20',epoch,'twse_t86','tpex_3itrade_hedge',20)


@pytest.mark.anyio
async def test_dated_index_batch_applies_its_exchange_close(monkeypatch):
    from datetime import date

    database = SimpleNamespace(get_recent_ohlcv_rows_many=AsyncMock(return_value={}),
                               list_taiwan_chip_snapshots_many=AsyncMock(return_value={}))
    monkeypatch.setattr(module, "db", database)
    filters = normalize_screener_filters({"market": "INDEX", "report_date": "2026-11-30",
                                          "analysis_cutoff": "2026-11-30T15:00:00+08:00"})
    universe = [{"ticker": "^TWII"}, {"ticker": "^GSPC"}, {"ticker": "^HSI"}]
    results = [row async for row in ScreenerEngine()._batches(
        universe, filters, date(2026, 11, 30), "2026-11-30", False
    )]
    assert [item[0]["ticker"] for item in results] == ["^TWII"]
    assert database.get_recent_ohlcv_rows_many.call_args.args[0] == ["^TWII"]


@pytest.mark.anyio
async def test_event_batch_keeps_per_symbol_window_and_chronological_order():
    repo = IntelligenceMixin()
    repo._fetchall = AsyncMock(return_value=[
        {"ticker": "2330.TW", "event_date": "2026-10-22", "id": 2},
        {"ticker": "2330.TW", "event_date": "2026-10-21", "id": 1}])
    result = await repo.list_market_events_many(["2330.TW", "2317.TW"], date_from="2026-10-21", date_to="2026-10-28")
    assert [r["id"] for r in result["2330.TW"]] == [1, 2]
    assert result["2317.TW"] == []
    sql, params = repo._fetchall.call_args.args
    assert sql.count("LIMIT %s") == 2
    assert params == ("2330.TW", "2026-10-21", "2026-10-28", 5, "2317.TW", "2026-10-21", "2026-10-28", 5)
