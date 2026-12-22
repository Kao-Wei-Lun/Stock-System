from datetime import datetime, timedelta
import json

import pytest

from paper_trading import checkpoint, day_trend
from paper_trading.bot_runner import PaperTradingBot
from paper_trading.replay_engine import ReplayEngine
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import DAY_TREND_TYPES, HOURLY_TYPES, StrategyConfig
from test_opening_regime_research import history


def at(clock):
    return datetime.fromisoformat("2026-11-02T" + clock + ":00+08:00")


def fixture_rows():
    data = history()
    # 進場後逆向 50 點。B 觸發停損，A 持有到 09:30。
    after = data["product_bars"][-46:]
    after[17]["low"] -= 50
    after[18].update(open=39970, low=39965)
    return sorted([dict(row, ticker=row["contract_symbol"][:3], date=row["time"],
                        updated_at=datetime.fromisoformat(row["time"]) + timedelta(minutes=1))
                   for rows in data.values() for row in rows], key=lambda row: row["date"])


def make_bot(index, *, expiry_buffer=0):
    bot = PaperTradingBot(index+1, tx_symbol="TXFK6", tmf_symbol="TMFK6",
                          risk_config=RiskConfig(starting_equity=250000, risk_per_trade_pct=.005,
                                                 no_open_days_before_expiry=expiry_buffer),
                          strategy_config=StrategyConfig(strategy_type=list(DAY_TREND_TYPES)[index]))
    checkpoint.enable(bot)
    bot.start(object())  # 不可訂閱另一條未核對的行情來源
    return bot


@pytest.fixture(autouse=True)
def isolated_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(day_trend, "SIGNAL_ROOT", tmp_path)


@pytest.mark.parametrize("index", [0, 1])
def test_forward_replay_parity_restart_and_duplicate_delivery(index, tmp_path):
    rows = fixture_rows()
    bot = make_bot(index)
    day_trend.advance(bot, rows, at("08:47"), starting=True)
    assert bot.get_state()["bar_count"] == 2
    day_trend.advance(bot, rows, at("09:01"))
    assert len(bot.broker.pending_orders) == 1 and not bot.account.position
    bot.stop()
    resumed = make_bot(index)
    day_trend.advance(resumed, rows, at("09:04"), starting=True)
    day_trend.advance(resumed, rows, at("09:32"))
    day_trend.advance(resumed, rows, at("09:32"))
    state = resumed.get_state()
    assert state["checkpoint"]["restored"] and state["bar_count"] == 46
    assert state["total_fills"] == 2 and state["pending_orders"] == 0
    assert state["day_trend"]["stop_points"] == (100 if index == 0 else 30)
    assert state["trades"][0]["exit_time"][11:16] == ("09:30" if index == 0 else "09:03")
    log = json.loads((tmp_path / str(index+1) / "signals_2026-11-02.json").read_text(encoding="utf8"))
    assert len(log["signals"]) == 2 and log["trades"] == state["trades"]
    replay = ReplayEngine(bot.risk_config, bot.strategy_config).run(
        *[[r for r in rows if r["ticker"] == symbol] for symbol in ("TXF", "TMF")])
    assert not replay.error and len(replay.trades) == 1
    assert replay.trades[0]["net_pnl"] == state["trades"][0]["net_pnl"]


def test_missed_entry_never_replayed_and_incomplete_tail_waits():
    rows = fixture_rows()
    bot = make_bot(0)
    day_trend.advance(bot, rows, at("09:32"), starting=True)
    assert not bot.broker.all_fills and not bot.strategy.signals
    assert "不補單" in bot.strategy.message
    bot = make_bot(1)
    subset = [r for r in rows if datetime.fromisoformat(r["time"]) <= at("09:00")]
    subset[-1]["updated_at"] = at("09:00")
    day_trend.advance(bot, subset, at("09:02"))
    assert not bot.broker.pending_orders
    day_trend.advance(bot, rows, at("09:04"))
    assert len(bot.broker.all_fills) == 2


def test_gap_expiry_and_alias_ambiguity_block_execution():
    bot = make_bot(0)
    rows = fixture_rows()
    for rejected in (rows[:-91] + rows[-90:], rows[:-80] + rows[-81:],
                     [dict(r, expiry_date="2026-11-02") for r in rows],
                     [dict(r, expiry_date="2026-11-99") for r in rows]):
        day_trend.advance(bot, rejected, at("09:05"))
        assert not bot.broker.all_fills and not bot.broker.pending_orders


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("expiry,allowed", [("2026-11-03", False), ("2026-11-04", True)])
def test_day_expiry_buffer_matches_replay(index, expiry, allowed):
    rows = [dict(r, expiry_date=expiry) for r in fixture_rows()]
    bot = make_bot(index, expiry_buffer=1)
    day_trend.advance(bot, rows, at("08:47"), starting=True)
    day_trend.advance(bot, rows, at("09:01"))
    replay = ReplayEngine(bot.risk_config, bot.strategy_config).run(
        *[[r for r in rows if r["ticker"] == symbol] for symbol in ("TXF", "TMF")])
    assert not replay.error and bot.strategy.signals and replay.signals
    assert bool(replay.trades) == allowed
    assert bool(bot.broker.pending_orders) == allowed
    if not allowed:
        assert "near_expiry_date" in bot.risk.get_risk_events()[-1]["details"]["reasons"]


def test_capabilities(client):
    result = client.get("/api/paper-trading/research/strategies").json()
    assert set(result["paper_forward"]) == set(DAY_TREND_TYPES) | set(HOURLY_TYPES)
    assert not set(result["replay_only"]) & set(result["paper_forward"])
