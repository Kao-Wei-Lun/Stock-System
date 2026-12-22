from datetime import datetime, timedelta
import json

import pytest

from paper_trading import checkpoint, day_trend
from paper_trading.bot_runner import PaperTradingBot
from paper_trading.replay_engine import ReplayEngine
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import HOURLY_TYPES, StrategyConfig
from test_hourly_pullback_strategy import session, tick


def at(n):
    return datetime.fromisoformat("2026-11-09T08:45:00+08:00") + timedelta(minutes=n)


def rows_for(n):
    tx, tmf = session("TXF"), session("TMF")
    tick(tmf[n-1], 40050)
    tick(tmf[n], 40070)
    return [dict(row, ticker=row["contract_symbol"][:3], date=row["time"], updated_at=at(i+1))
            for i, pair in enumerate(zip(tx, tmf)) for row in pair]


@pytest.fixture(autouse=True)
def isolate_signals(tmp_path, monkeypatch):
    monkeypatch.setattr(day_trend, "SIGNAL_ROOT", tmp_path)


def start(name, *, expiry_buffer=0):
    bot = PaperTradingBot(18, tx_symbol="TXFK6", tmf_symbol="TMFK6",
                          strategy_config=StrategyConfig(strategy_type=name),
                          risk_config=RiskConfig(starting_equity=250000, risk_per_trade_pct=.005,
                                                 no_open_days_before_expiry=expiry_buffer))
    checkpoint.enable(bot)
    bot.start(object())
    return bot


@pytest.mark.parametrize("name,minutes,confirm", [
    ("tmf_hourly_15m_confirm", 15, True), ("tmf_hourly_5m_confirm", 5, True),
    ("tmf_hourly_5m_direct", 5, False), ("tmf_hourly_15m_direct", 15, False),
])
def test_verified_feed_replay_and_restart_with_pending_order(name, minutes, confirm, tmp_path):
    n = 60 + minutes
    rows = rows_for(n)
    bot = start(name)
    day_trend.advance(bot, rows, at(60), starting=True)
    assert bot.get_state()["hourly_pullback"]["direction"] == "long"
    fill = n + int(confirm)
    day_trend.advance(bot, rows, at(fill))
    assert len(bot.broker.pending_orders) == 1
    bot.stop()
    bot = start(name)
    day_trend.advance(bot, rows, at(fill+1), starting=True)
    assert bot.account.position and len(bot.broker.all_fills) == 1
    for _ in range(2):
        day_trend.advance(bot, rows, at(300))
    state = bot.get_state()
    assert state["checkpoint"]["restored"] and state["total_fills"] == 2
    assert state["day_trend"] is None and state["hourly_pullback"]["confirm"] == confirm
    assert state["hourly_pullback"]["minutes"] == minutes
    trade, = state["trades"]
    assert trade["entry_time"] == at(fill).isoformat()
    assert trade["exit_time"] == at(fill+45).isoformat()
    record = json.loads((tmp_path / "18/signals_2026-11-09.json").read_text(encoding="utf8"))
    assert record["paper_only"] and len(record["signals"]) == 2 and record["trades"] == [trade]
    result = ReplayEngine(bot.risk_config, bot.strategy_config).run(
        *[[r for r in rows if r["ticker"] == symbol] for symbol in ("TXF", "TMF")])
    assert not result.error and result.bar_count == 300
    assert result.trades[0]["net_pnl"] == trade["net_pnl"]
    assert result.trades[0]["entry_time"] == trade["entry_time"]


@pytest.mark.parametrize("name", HOURLY_TYPES)
def test_no_retroactive_entries_or_partial_fills(name):
    n = 60 + HOURLY_TYPES[name][0]
    rows = rows_for(n)
    bot = start(name)
    day_trend.advance(bot, rows, at(n+1), starting=True)
    assert not bot.strategy.signals and not bot.broker.pending_orders
    # 啟動後仍可等待另一次新回檔。
    next_n = n + HOURLY_TYPES[name][0]
    tick(rows[2*(next_n-1)+1], 40050)
    tick(rows[2*next_n+1], 40070)
    fill = next_n + int(HOURLY_TYPES[name][1])
    day_trend.advance(bot, rows, at(fill))
    assert len(bot.broker.pending_orders) == 1
    for invalid in (rows[:2*fill] + rows[2*fill+1:], [dict(r, expiry_date="2026-11-09") for r in rows]):
        day_trend.advance(bot, invalid, at(fill+3))
        assert not bot.broker.all_fills
    day_trend.advance(bot, rows, at(fill+3))
    assert bot.broker.all_fills[0].fill_time == at(fill)


@pytest.mark.parametrize("name", HOURLY_TYPES)
def test_hourly_expiry_buffer_blocks_new_orders(name):
    minutes, confirm = HOURLY_TYPES[name]
    n = 60 + minutes
    rows = [dict(r, expiry_date="2026-11-10") for r in rows_for(n)]
    bot = start(name, expiry_buffer=1)
    day_trend.advance(bot, rows, at(60), starting=True)
    day_trend.advance(bot, rows, at(n + int(confirm)))
    assert bot.strategy.signals and not bot.broker.pending_orders
    assert "near_expiry_date" in bot.risk.get_risk_events()[-1]["details"]["reasons"]


def test_stale_update_cannot_open_new_trade():
    bot = start("tmf_hourly_5m_direct")
    rows = rows_for(65)
    day_trend.advance(bot, rows, at(60), starting=True)
    day_trend.advance(bot, rows, at(100))
    assert not bot.broker.all_fills and not bot.strategy.signals
