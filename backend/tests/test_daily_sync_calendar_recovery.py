import asyncio
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
import scheduler
from tw_trading_calendar import calendar, CalendarUnavailable


@pytest.mark.anyio
async def test_daily_gap_sync_waits_for_same_day_provider_publication(monkeypatch):
    current = datetime(2026, 11, 30, 14, 0, tzinfo=ZoneInfo('Asia/Taipei'))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current

    async def sleep(seconds):
        nonlocal current
        current += timedelta(seconds=seconds)

    async def sync(**kwargs):
        assert current.time() == time(16, 35)
        assert kwargs['target_date'] == '2026-11-30'
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler, 'datetime', Clock)
    monkeypatch.setattr(scheduler.asyncio, 'sleep', sleep)
    monkeypatch.setattr(calendar, 'previous_or_same', lambda day: day)
    with pytest.raises(asyncio.CancelledError):
        await scheduler.taiwan_full_history_sync_loop(sync, current.tzinfo, time(14), time(8), startup_delay_seconds=0)


@pytest.mark.anyio
async def test_calendar_failure_recovers_same_window_without_syncing_unknown_day(monkeypatch):
    current = datetime(2026, 11, 10, 19, 0, tzinfo=ZoneInfo('Asia/Taipei'))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None): return current
    monkeypatch.setattr(scheduler, 'datetime', Clock)
    calls = []
    sleeps = []
    def previous(day):
        calls.append(day)
        if len(calls) == 1: raise CalendarUnavailable('notices temporarily unavailable')
        return day
    async def sleep(seconds):
        nonlocal current
        sleeps.append(seconds)
        current += timedelta(seconds=seconds)
    async def sync(**kwargs):
        assert len(calls) == 2
        assert kwargs['target_date'] == '2026-11-10'
        assert kwargs['only_missing'] is True
        raise asyncio.CancelledError
    monkeypatch.setattr(calendar, 'previous_or_same', previous)
    monkeypatch.setattr(scheduler.asyncio, 'sleep', sleep)
    with pytest.raises(asyncio.CancelledError):
        await scheduler.taiwan_full_history_sync_loop(sync, current.tzinfo, time(14), time(8), startup_delay_seconds=0)
    assert sleeps == [0, 300]


@pytest.mark.anyio
async def test_calendar_unavailable_never_downloads_and_remains_cancellable(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None): return datetime(2026, 11, 10, 19, tzinfo=tz)
    monkeypatch.setattr(scheduler, 'datetime', Clock)
    def unavailable(day): raise CalendarUnavailable('unknown')
    monkeypatch.setattr(calendar, 'previous_or_same', unavailable)
    sleeps = []
    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 4: raise asyncio.CancelledError
    async def sync(**kwargs): pytest.fail('Must not sync an unverified date')
    monkeypatch.setattr(scheduler.asyncio, 'sleep', sleep)
    with pytest.raises(asyncio.CancelledError):
        await scheduler.taiwan_full_history_sync_loop(sync, ZoneInfo('Asia/Taipei'), time(14), time(8), startup_delay_seconds=0)
    assert sleeps == [0, 300, 300, 300]
