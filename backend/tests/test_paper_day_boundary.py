"""Exercise the scheduler entry point, including the last bar saved on Friday."""
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from paper_trading import checkpoint, day_trend
from paper_trading.bot_runner import PaperTradingBot
from paper_trading.strategy_engine import DAY_FORWARD_TYPES, HOURLY_TYPES, StrategyConfig
from routers import paper_trading as api
from test_hourly_forward import at, rows_for


@pytest.fixture
def opening_rows(tmp_path, monkeypatch):
    query = AsyncMock()
    monkeypatch.setattr(api.db, "get_paper_opening_rows", query)
    monkeypatch.setattr(api, "_active_bots", {})
    monkeypatch.setattr(day_trend, "SIGNAL_ROOT", tmp_path / "signals")
    return query


def start(name):
    bot = PaperTradingBot(16 + DAY_FORWARD_TYPES.index(name), tx_symbol="TXFK6", tmf_symbol="TMFK6",
                          strategy_config=StrategyConfig(strategy_type=name))
    checkpoint.enable(bot)
    bot.start(object())  # Verified feeds read paired minutes, never subscribe to live quotes.
    return bot


@pytest.mark.anyio
@pytest.mark.parametrize("name", DAY_FORWARD_TYPES)
@pytest.mark.parametrize("first", ["preopen_restart", "missing_minute", "wrong_month"])
async def test_previous_close_never_suppresses_new_day_retry(opening_rows, name, first):
    hourly = name in HOURLY_TYPES
    count = 286 if hourly else 46
    end = "13:30" if hourly else "09:30"
    rows = rows_for(75)[:2 * count]
    friday = at(count + 1) - timedelta(days=3)
    old_rows = [dict(row, date=row["date"].replace("11-09", "11-06"),
                     time=row["time"].replace("11-09", "11-06"),
                     updated_at=row["updated_at"] - timedelta(days=3)) for row in rows]
    bot = start(name)
    day_trend.advance(bot, old_rows, friday, starting=True)
    assert bot._last_processed_minute[bot.tmf_symbol] == f"2026-11-06 {end}"
    if first == "preopen_restart":
        bot.stop()
        bot = start(name)
        assert bot._checkpoint_restored
        day_trend.advance(bot, [], at(-90), starting=True)
    api._active_bots[bot.bot_id] = bot

    if first != "preopen_restart":
        invalid = rows.copy()
        if first == "missing_minute":
            del invalid[5]  # Missing TMF at 08:47 with newer minutes available.
        else:
            invalid[5] = dict(invalid[5], contract_symbol="TMFL6")
        opening_rows.return_value = invalid
        await api.advance_day_trend(bot.bot_id, at(10))
        assert "暫停撮合" in bot.strategy.message
    assert bot.strategy.observation_day == "2026-11-09"
    assert bot._bar_count == count and not bot.broker.all_fills

    # Once both legs are verified, the next poll should make progress without
    # requiring a restart. Only bars strictly before the current minute count.
    opening_rows.return_value = rows
    await api.advance_day_trend(bot.bot_id, at(11))
    assert bot._last_processed_minute[bot.tmf_symbol] == "2026-11-09 08:55"
    assert bot._last_processed_tx_minute[bot.tx_symbol] == "2026-11-09 08:55"
    assert bot._bar_count == count + 11
    await api.advance_day_trend(bot.bot_id, at(count + 1))
    assert bot._last_processed_minute[bot.tmf_symbol] == f"2026-11-09 {end}"
    assert bot._bar_count == 2 * count
    assert not bot.broker.all_fills and not bot.broker.pending_orders
    # A completed window on the *same* date still gets the fast path.
    opening_rows.reset_mock()
    await api.advance_day_trend(bot.bot_id, at(count + 2))
    opening_rows.assert_not_awaited()
    assert bot._bar_count == 2 * count
