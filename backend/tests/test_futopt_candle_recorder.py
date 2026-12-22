from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from futopt_history_service import FutoptCandleRecorder, is_futopt_trading_time
from market_freshness import market_aware_freshness, market_session_state


@pytest.mark.parametrize("stamp, opened", [
    ("2026-12-19T05:00:00+08:00", True),
    ("2026-12-19T08:45:00+08:00", False),
    ("2026-12-20T15:00:00+08:00", False),
    ("2026-12-21T04:59:00+08:00", False),
    ("2026-12-21T08:45:00+08:00", True),
    ("2026-12-24T20:59:00Z", True),
    ("2026-12-25T08:45:00+08:00", False),
    ("2026-12-25T15:00:00+08:00", False),
    ("2026-12-26T04:59:00+08:00", False),
    ("2026-10-23T11:00:00+08:00", False),
    ("2027-01-01T04:59:00+08:00", True),
    ("2027-01-01T15:00:00+08:00", False),
    ("2027-02-02T04:59:00+08:00", True),
    ("2027-02-02T15:00:00+08:00", False),
    ("2027-02-11T08:45:00+08:00", True),
    ("2027-12-31T09:00:00+08:00", False),
])
def test_recorder_and_freshness_share_the_opening_day(stamp, opened):
    instant = datetime.fromisoformat(stamp)
    assert is_futopt_trading_time(instant) is opened
    assert market_session_state("TMF", now=instant)["market_is_open"] is opened
    assert market_session_state("TXFA7", now=instant)["market_is_open"] is opened
    assert market_session_state("TMFA7", now=instant)["market_is_open"] is opened


def test_lunar_holiday_does_not_stale_the_last_night_candle():
    last = "2027-02-02T04:59:00+08:00"
    current = market_aware_freshness(last, ticker="TXF", now=datetime.fromisoformat("2027-02-10T16:00:00+08:00"))
    assert current["expected_session_date"] == "2027-02-01"
    assert current["is_stale"] is False
    reopened = market_aware_freshness(last, ticker="TXF", now=datetime.fromisoformat("2027-02-11T09:01:00+08:00"))
    assert reopened["is_stale"] is True


class FakeRealtimePool:
    def __init__(self, *, assignment_ready=True):
        self.handler = None
        self.tracked = []
        self.untracked = []
        self.assignment_ready = assignment_ready

    def register_message_handler(self, handler):
        self.handler = handler

    def unregister_message_handler(self, handler):
        if self.handler is handler:
            self.handler = None

    def track_ticker(self, ticker, *, source="ws"):
        self.tracked.append((ticker, source))

    def untrack_ticker(self, ticker, *, source="ws"):
        self.untracked.append((ticker, source))

    async def ensure_source_tickers(self, source, tickers):
        for ticker in tickers:
            item = (ticker, source)
            if item not in self.tracked:
                self.tracked.append(item)
        return self.get_source_assignment_status(source, tickers)

    async def set_source_tickers(self, source, tickers, *, wait_for_assignments=True):
        if tickers:
            await self.ensure_source_tickers(source, tickers)
            return
        for ticker, tracked_source in self.tracked:
            if tracked_source == source:
                self.untracked.append((ticker, source))

    def get_source_assignment_status(self, source, tickers):
        desired = list(tickers)
        assigned = desired if self.assignment_ready else []
        return {
            "source": source,
            "desired_tickers": desired,
            "assigned_tickers": assigned,
            "healthy_tickers": assigned,
            "missing_tickers": [] if self.assignment_ready else desired,
            "unhealthy_tickers": [],
            "ready": self.assignment_ready,
        }

    def resolve_broadcast_tickers(self, ticker):
        if ticker == "TMFE6":
            return ("TMF",)
        if ticker == "TXFE6":
            return ("TXF",)
        return (ticker,)


class FakeDb:
    def __init__(self):
        self.upserts = []

    async def upsert_ohlcv_batch(self, ticker, rows, interval="1d"):
        self.upserts.append({"ticker": ticker, "rows": rows, "interval": interval})
        return len(rows)


@pytest.mark.anyio
async def test_futopt_candle_recorder_stores_alias_and_resolved_ws_candle():
    realtime_pool = FakeRealtimePool()
    db = FakeDb()
    recorder = FutoptCandleRecorder(
        provider=None,
        db=db,
        realtime_pool=realtime_pool,
        symbols=["TMF"],
    )

    await recorder.start_ws()
    realtime_pool.handler(
        {
            "event": "data",
            "channel": "candles",
            "data": {
                "symbol": "TMFE6",
                "date": "2026-04-24T09:01:00+08:00",
                "timeframe": "1",
                "open": 20500,
                "high": 20520,
                "low": 20490,
                "close": 20510,
                "volume": 88,
            },
        }
    )
    await asyncio.sleep(0.05)
    await recorder.stop_ws()

    assert realtime_pool.tracked == [("TMF", "futopt_recorder")]
    assert realtime_pool.untracked == [("TMF", "futopt_recorder")]
    assert [item["ticker"] for item in db.upserts] == ["TMF", "TMFE6"]
    assert all(item["interval"] == "1m" for item in db.upserts)
    assert db.upserts[0]["rows"][0]["source"] == "fubon_neo_ws"


@pytest.mark.anyio
async def test_stock_candle_burst_preserves_futures_bars_and_separate_health():
    pool = FakeRealtimePool()
    db = FakeDb()
    recorder = FutoptCandleRecorder(provider=None, db=db, realtime_pool=pool, symbols=["TXF"], queue_maxsize=10)
    await recorder.start_ws()
    try:
        first = "2026-12-21T09:00:00+08:00"
        second = "2026-12-21T09:01:00+08:00"
        pool.handler({"event": "data", "channel": "candles", "market_type": "futopt",
                      "data": {"symbol": "TXFE6", "date": first, "close": 980}})
        for volume in range(1, 101):
            pool.handler({"event": "data", "channel": "candles", "market_type": "stock",
                          "data": {"symbol": "8069", "market": "OTC", "date": second,
                                   "close": 55, "volume": volume}})
        await asyncio.sleep(0)
        await asyncio.wait_for(recorder._queue.join(), timeout=1)
        status = recorder.get_status()
        assert status["dropped_messages"] == 0
        assert status["coalesced_messages"] == 99
        assert status["last_persisted_at"] == first
        assert status["last_stock_persisted_at"] == second
        assert [item["ticker"] for item in db.upserts] == ["TXF", "TXFE6", "8069.TWO"]
        assert db.upserts[-1]["rows"][0]["volume"] == 100
        assert not recorder._pending_candles
    finally:
        await recorder.stop_ws()


@pytest.mark.anyio
async def test_delayed_candle_revision_cannot_reduce_pending_volume_or_reverse_watermark():
    pool = FakeRealtimePool()
    db = FakeDb()
    recorder = FutoptCandleRecorder(provider=None, db=db, realtime_pool=pool, symbols=["TXF"])
    await recorder.start_ws()
    try:
        for stamp, volume in (("09:22", 88), ("09:22", 4), ("09:21", 39)):
            pool.handler({"event": "data", "channel": "candles", "market_type": "futopt",
                          "data": {"symbol": "TXFE6", "date": f"2026-12-22T{stamp}:00+08:00",
                                   "close": 980, "volume": volume}})
        await asyncio.sleep(0)
        await asyncio.wait_for(recorder._queue.join(), timeout=1)
        assert [item["rows"][0]["volume"] for item in db.upserts if item["ticker"] == "TXF"] == [88, 39]
        assert recorder.get_status()["last_persisted_at"] == "2026-12-22T09:22:00+08:00"
    finally:
        await recorder.stop_ws()


def test_ohlcv_volume_guard_only_applies_to_futures_streams():
    from repositories.market_data import _ohlcv_updates
    stream = [{"source": "fubon_neo_ws"}]
    for symbol in ("TXFA7", "TMF", "*TMFF"):
        updates = _ohlcv_updates(symbol, "1m", stream)
        assert updates.count("IF(") == 8
        assert updates.rindex("`volume` = IF") > updates.rindex("`source` = IF")
    for ticker, interval, rows in (("2330.TW", "1m", stream), ("TMFA7", "1d", stream),
                                   ("TMFA7", "1m", [{"source": "fubon_neo"}])):
        assert "IF(" not in _ohlcv_updates(ticker, interval, rows)


@pytest.mark.anyio
async def test_books_only_assignment_is_visible_without_stopping_recorder():
    pool = FakeRealtimePool()
    recorder = FutoptCandleRecorder(provider=None, db=FakeDb(), realtime_pool=pool, symbols=["TXF"])
    await recorder.start_ws()
    try:
        pool.get_source_assignment_status = lambda *_: {"ready": True, "candle_channel_tickers": []}
        status = recorder.get_status()
        assert status["active"] and status["missing_candle_channels"] == ["TXF"]
        assert "TXF" in status["last_error"]
        pool.get_source_assignment_status = lambda *_: {"ready": True, "candle_channel_tickers": ["TXF"]}
        assert recorder.get_status()["last_error"] is None
    finally:
        await recorder.stop_ws()


@pytest.mark.anyio
async def test_futopt_candle_recorder_defers_active_state_until_subscriptions_are_ready():
    realtime_pool = FakeRealtimePool(assignment_ready=False)
    recorder = FutoptCandleRecorder(
        provider=None,
        db=FakeDb(),
        realtime_pool=realtime_pool,
        symbols=["TXF", "TMF"],
    )

    assert await recorder.start_ws() is False

    status = recorder.get_status()
    assert status["active"] is False
    assert status["subscription_ready"] is False
    assert status["assignment_status"]["missing_tickers"] == ["TXF", "TMF"]
    assert "subscriptions are not ready" in status["subscription_error"]
    assert realtime_pool.handler is None

    await recorder.stop_ws()
    assert realtime_pool.untracked == [
        ("TXF", "futopt_recorder"),
        ("TMF", "futopt_recorder"),
    ]


@pytest.mark.anyio
async def test_recorder_retries_start_and_cleanup_and_backfills_at_next_session(monkeypatch):
    import futopt_history_service as service

    class FlakyPool(FakeRealtimePool):
        starts = 0
        releases = 0

        async def ensure_source_tickers(self, source, tickers):
            self.starts += 1
            if self.starts == 1:
                raise TimeoutError("subscription confirmation expired")
            return await super().ensure_source_tickers(source, tickers)

        async def set_source_tickers(self, source, tickers, *, wait_for_assignments=True):
            self.releases += 1
            if self.releases == 1:
                raise ConnectionError("connection closed during cleanup")
            await super().set_source_tickers(source, tickers, wait_for_assignments=wait_for_assignments)

    pool = FlakyPool()
    recorder = FutoptCandleRecorder(provider=None, db=FakeDb(), realtime_pool=pool)
    sessions = iter((True, True, False, True))
    monkeypatch.setattr(service, "is_futopt_trading_time", lambda _: next(sessions))
    reports = []

    async def backfill(*, period):
        reports.append(period)

    monkeypatch.setattr(recorder, "backfill", backfill)
    pauses = []

    async def poll(delay):
        assert delay >= 5
        pauses.append((recorder.active, pool.handler is not None, recorder._consumer_task is not None))
        if len(pauses) == 4:
            raise asyncio.CancelledError()

    monkeypatch.setattr(service.asyncio, "sleep", poll)
    with pytest.raises(asyncio.CancelledError):
        await recorder.run(app_tz=ZoneInfo("Asia/Taipei"))
    assert pauses == [(False, False, False), (True, True, True), (False, False, False), (True, True, True)]
    assert reports == [None, "1d", None]
    assert pool.starts == 3 and pool.releases == 2
    assert pool.handler is None and not recorder.active and recorder._consumer_task is None


def test_futopt_trading_time_covers_day_and_night_sessions():
    tz = ZoneInfo("Asia/Taipei")

    assert is_futopt_trading_time(datetime(2026, 4, 24, 8, 45, tzinfo=tz)) is True
    assert is_futopt_trading_time(datetime(2026, 4, 24, 13, 45, tzinfo=tz)) is True
    assert is_futopt_trading_time(datetime(2026, 4, 24, 14, 30, tzinfo=tz)) is False
    assert is_futopt_trading_time(datetime(2026, 4, 24, 15, 0, tzinfo=tz)) is True
    assert is_futopt_trading_time(datetime(2026, 4, 25, 5, 0, tzinfo=tz)) is True
