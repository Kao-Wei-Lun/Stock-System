"""Exercise the scheduler entry point, including the last bar saved on Friday."""
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from paper_trading import checkpoint, day_trend
from paper_trading.bot_runner import PaperTradingBot
from paper_trading.cost_model import OrderSide, SessionType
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


@pytest.mark.anyio
@pytest.mark.parametrize("name", DAY_FORWARD_TYPES)
async def test_unresolved_exposure_still_blocks_new_session(opening_rows, name):
    bot = start(name)
    api._active_bots[bot.bot_id] = bot
    bot.strategy.observation_day = "2026-11-06"
    end = "13:30" if bot.uses_hourly_feed else "09:30"
    bot._last_processed_minute[bot.tmf_symbol] = f"2026-11-06 {end}"
    order = bot.broker.create_market_order(bot.tmf_symbol, OrderSide.BUY, 1,
                                           session=SessionType.DAY, reason="test")
    opening_rows.return_value = rows_for(75)
    await api.advance_day_trend(bot.bot_id, at(10))
    assert bot.status.value == "error" and "停止跨日撮合" in bot._checkpoint_error
    assert bot.strategy.observation_day == "2026-11-06" and bot._bar_count == 0
    assert not bot.broker.all_fills and order in bot.broker.pending_orders


@pytest.mark.parametrize("strategy,variant", [
    ("v1", "baseline"), ("v2", "baseline"), ("v2", "v2_b15_c2"),
    ("v2", "v2_profit_candidate"), ("v2", "v2_winrate_candidate"),
    ("tmf_pullback_breakout", "baseline"), ("tmf_psar_flip", "baseline"),
    ("tmf_kd_macd_ma_v14", "baseline"), ("tmf_kd_macd_ma_v14_5m_kd", "baseline"),
    ("tmf_kd_macd_ma_v14_15m_kd", "baseline"), ("tmf_kd_macd_ma_v14_15m_macd", "baseline"),
    ("tmf_auto_kd_psar_5m", "baseline"),
])
def test_realtime_feed_accepts_same_clock_next_day_only_once(strategy, variant):
    config = StrategyConfig(strategy_type=strategy, v2_variant=variant)
    bot = PaperTradingBot(4, tx_symbol="TXFK6", tmf_symbol="TMFK6", strategy_config=config)
    assert not bot.uses_opening_feed
    bot.start(None)
    # An older message delivered after Monday's new bar must not rewind either leg.
    for day in ("2026-11-06", "2026-11-09", "2026-11-09", "2026-11-06"):
        bar = dict(date=f"{day}T13:30:00+08:00", open=80, high=82, low=79, close=81, volume=10)
        bot.process_candle(bot.tx_symbol, bar)
        bot.process_candle(bot.tmf_symbol, bar)
    assert bot._last_processed_tx_minute[bot.tx_symbol] == "2026-11-09 13:30"
    assert bot._last_processed_minute[bot.tmf_symbol] == "2026-11-09 13:30"
    assert bot._bar_count == 2 and bot.status.value == "running"
