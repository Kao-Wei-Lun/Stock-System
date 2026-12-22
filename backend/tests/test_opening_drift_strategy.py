from datetime import datetime, timedelta

import pytest

from paper_trading.bot_runner import PaperTradingBot
from paper_trading.opening_drift_strategy import STRATEGY_TYPE
from paper_trading.replay_engine import ReplayEngine
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import StrategyConfig


def session(symbol, direction=1, day="2026-11-09"):
    start = datetime.fromisoformat(day + "T08:45:00+08:00")
    rows = []
    for n in range(46):
        price = 40000 + direction * min(n, 14)
        rows.append(dict(time=(start + timedelta(minutes=n)).isoformat(), open=price,
                         high=price + 1, low=price - 1, close=price, volume=100,
                         contract_metadata_status="verified", expiry_date="2026-11-18",
                         contract_symbol=symbol + "K6"))
    return rows


def replay(tx, tmf, **risk):
    config = StrategyConfig.from_dict({"strategy_type": STRATEGY_TYPE})
    return ReplayEngine(RiskConfig(starting_equity=250000, **risk), config).run(tx, tmf)


@pytest.mark.parametrize("direction", [1, -1])
def test_wait_one_minute_and_exit_at_next_open(direction):
    tx, tmf = session("TXF", direction), session("TMF", direction)
    # 09:00 劇烈反向也不得改寫前十五分鐘方向或以該根價格成交。
    tmf[15].update(close=40000 - 200 * direction, high=40200, low=39800)
    result = replay(tx, tmf)
    assert not result.error
    trade, = result.trades
    assert trade["qty"] == 1 and trade["side"] == ("buy" if direction > 0 else "sell")
    assert result.signals[0]["bar_time"][11:16] == "09:00"
    assert trade["entry_time"][11:16] == "09:01"
    assert trade["exit_time"][11:16] == "09:30"
    assert trade["entry_price"] == tmf[16]["open"] + direction
    assert trade["net_pnl"] == -80
    assert result.summary["research_assessment"]["status"] == "review_required"


@pytest.mark.parametrize("direction", [1, -1])
def test_loss_can_exceed_stop_no_reentry(direction):
    tmf = session("TMF", direction)
    tmf[16].update(low=39800, high=40200)
    tmf[17].update(open=40000 - direction * 180, low=39800, high=40200)
    result = replay(session("TXF", direction), tmf)
    trade, = result.trades
    assert trade["exit_time"][11:16] == "09:02"
    assert trade["net_pnl"] < -1000
    assert trade["exit_reason"].endswith("_stop")


@pytest.mark.parametrize("change", ["missing", "zero", "unmatched", "roll", "expiry", "no_expiry"])
def test_exclude_unverifiable_day_and_reset(change):
    tx, tmf = session("TXF"), session("TMF")
    if change == "missing":
        tx.pop(21)
    elif change == "zero":
        tmf[16]["volume"] = 0
    elif change == "unmatched":
        tmf[0]["contract_metadata_status"] = "unmatched"
    elif change == "roll":
        tx[19]["contract_symbol"] = "TXFL6"
    elif change == "no_expiry":
        del tx[0]["expiry_date"]
    else:
        for row in tmf + tx:
            row["expiry_date"] = "2026-11-09"
    result = replay(tx + session("TXF", day="2026-11-10"), tmf + session("TMF", day="2026-11-10"))
    assert list(result.execution_quality["excluded_days"]) == ["2026-11-09"]
    trade, = result.trades
    assert trade["entry_time"].startswith("2026-11-10")


def test_disagree_flat_and_sizing_denial():
    for direction in (0, -1):
        result = replay(session("TXF", direction), session("TMF"))
        assert not result.signals and not result.error
    result = replay(session("TXF"), session("TMF"), risk_per_trade_pct=.001)
    assert result.signals and not result.trades
    assert result.risk_events[0]["event_type"] == "order_size_denied"


def test_only_available_for_research(client):
    config = StrategyConfig.from_dict({"strategy_type": STRATEGY_TYPE})
    with pytest.raises(ValueError, match="歷史回放"):
        PaperTradingBot(999, strategy_config=config)
    response = client.get("/api/paper-trading/research/strategies").json()
    assert STRATEGY_TYPE in response["replay_only"] and STRATEGY_TYPE in response["strategy_types"]
    assert not response["auto_activation"]


def test_drawdown_warning_is_visible():
    tmf = session("TMF")
    tmf[16].update(low=39800, close=39800)
    result = replay(session("TXF"), tmf, max_drawdown_pct=.005)
    assert any("回撤限制" in reason for reason in result.summary["research_assessment"]["reasons"])


def test_five_day_filter_uses_prior_days_even_if_trades_skipped():
    from scripts.study_tmf_opening_drift import recent_filter

    days = [f"2026-11-{n:02}" for n in range(1, 8)]
    trades = [{"entry_time": days[i], "net_pnl": net} for i, net in
              [(0, 20), (2, 10), (4, -5), (5, -100), (6, 500)]]
    result = recent_filter(days, trades)
    assert result["count"] == 1 and result["net"] == -100
    assert result["decisions"][days[5]] == {"prior_net": 25, "prior_trades": 3, "allow": True}
