from datetime import datetime, timedelta

import pytest

from paper_trading.cost_model import CostModel
from paper_trading.hourly_pullback_strategy import HourlyReplay
from paper_trading.risk_engine import RiskConfig


def session(symbol, side=1):
    start = datetime.fromisoformat("2026-11-09T08:45:00+08:00")
    rows = []
    for n in range(300):
        p = 40000 + side * min(n, 59)
        rows.append(dict(time=(start + timedelta(minutes=n)).isoformat(), open=p, close=p,
                         high=p + 1, low=p - 1, volume=100, contract_symbol=symbol + "K6",
                         contract_metadata_status="verified", expiry_date="2026-11-18"))
    return rows


def tick(row, close):
    row.update(close=close, high=max(close, row["open"]) + 1, low=min(close, row["open"]) - 1)


def replay(minutes, tmf, tx=None, confirm=True):
    engine = HourlyReplay(minutes, confirm, RiskConfig(starting_equity=250000), CostModel())
    result = engine.run(tx if tx is not None else session("TXF"), tmf)
    assert not result.error
    return result


@pytest.mark.parametrize("minutes", [5, 15])
@pytest.mark.parametrize("side", [1, -1])
def test_only_after_completed_hour_setup_and_breakout(minutes, side):
    tx, tmf = session("TXF", side), session("TMF", side)
    n = 60 + minutes
    tick(tmf[n-1], 40000 + side * 50)
    tick(tmf[n], 40000 + side * 70)
    result = replay(minutes, tmf, tx)
    trade, = result.trades
    assert result.signals[0]["bar_time"] == tmf[n]["time"]
    assert trade["entry_time"] == tmf[n+1]["time"]
    assert trade["entry_price"] == tmf[n+1]["open"] + side
    assert trade["side"] == ("buy" if side > 0 else "sell")
    assert trade["exit_time"] == tmf[n+46]["time"]
    assert trade["exit_reason"].endswith("_time")
    direct, = replay(minutes, tmf, tx, confirm=False).trades
    assert direct["entry_time"] == tmf[n]["time"]


@pytest.mark.parametrize("issue", ["opposite", "weak", "mid", "expiry", "hour", "missing", "tie"])
def test_reject_invalid_or_stale_opportunities(issue):
    tx, tmf = session("TXF"), session("TMF")
    n = 105 if issue == "hour" else 75
    tick(tmf[n-1], 40050)
    tick(tmf[120 if issue == "hour" else n+5 if issue == "expiry" else n+1], 40070)
    if issue == "opposite":
        tx = session("TXF", -1)
    if issue == "weak":
        tmf[0]["low"] = 39800
    if issue == "mid":
        tick(tmf[n], 40029)
    if issue == "tie":
        tick(tmf[n+1], 40060)
    if issue == "missing":
        tx.pop(10)
    assert not replay(15, tmf, tx).signals


def test_hour_boundary_cancels_signal_even_when_next_hour_has_same_direction():
    tmf, tx = session("TMF"), session("TXF")
    tick(tmf[114], 40050)
    for rows in (tmf, tx):
        tick(rows[119], 40090)
    tick(tmf[120], 40100)
    assert not replay(5, tmf, tx).signals


@pytest.mark.parametrize("target_only", [False, True])
def test_fifth_bar_confirm_and_exit_at_next_open(target_only):
    tmf = session("TMF")
    tick(tmf[64], 40050)
    tick(tmf[69], 40070)
    tmf[70].update(low=40000 if target_only else 39800, high=40300)
    tmf[71].update(open=39820, low=39800)
    tick(tmf[79], 40050)
    tick(tmf[80], 40070)
    trade, = replay(5, tmf).trades
    assert trade["entry_time"] == tmf[70]["time"]
    assert trade["exit_time"] == tmf[71]["time"]
    assert trade["exit_reason"].endswith("_target" if target_only else "_stop")
    assert trade["net_pnl"] < -1250  # 觸價不保證成交價格。


def test_no_setup_during_final_hour():
    tmf, tx = session("TMF"), session("TXF")
    for rows in (tmf, tx):
        tick(rows[239], 40090)
    for row in tmf[240:245]:
        row.update(open=40090, high=40091, low=40079, close=40080)
    tick(tmf[245], 40100)
    assert not replay(5, tmf, tx).signals


def test_reset_after_trade_and_missing_minute():
    tx, tmf = session("TXF"), session("TMF")
    tick(tmf[64], 40050)
    tick(tmf[65], 40070)
    for rows in (tmf, tx):
        rows.extend([dict(r, time=r["time"].replace("11-09", day))
                     for day in ("11-10", "11-11") for r in rows[:300]])
    tx.pop(305)
    result = replay(5, tmf, tx)
    assert [t["entry_time"][:10] for t in result.trades] == ["2026-11-09", "2026-11-11"]
