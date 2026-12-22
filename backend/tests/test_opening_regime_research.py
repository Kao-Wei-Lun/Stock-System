from datetime import date, datetime, timedelta

import pytest

from paper_trading.opening_regime_research import prepare_windows, window_start
from scripts.study_tmf_regimes import matched_stops, replay


DATES = ["2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-11-02"]


def history(window="day", direction=1, width=10):
    data = {"tx_bars": [], "product_bars": []}
    for day in DATES:
        start = window_start(date.fromisoformat(day), window)
        for key, symbol in (("tx_bars", "TXFK6"), ("product_bars", "TMFK6")):
            for n in range(46):
                stamp = datetime.fromisoformat(day + "T00:00:00+08:00") + timedelta(minutes=start + n)
                price = 40000 + direction * min(n, 14)
                data[key].append(dict(time=stamp.isoformat(), open=price, close=price, high=price + width,
                                      low=price - width, volume=100, expiry_date="2026-11-18",
                                      contract_symbol=symbol, contract_metadata_status="verified"))
    return data


@pytest.mark.parametrize("day,start", [
    ("2026-10-30", 21 * 60 + 15), ("2026-11-02", 22 * 60 + 15),
    ("2026-11-26", None), ("2026-11-28", None),
])
def test_american_clock_and_holidays(day, start):
    assert window_start(date.fromisoformat(day), "us") == start


def test_history_excludes_current_and_future_minutes():
    data = history()
    last = data["product_bars"][-46:]
    for row in last[:15]:
        row["high"] += 11
    last[15]["high"] += 3000
    last[20]["low"] -= 3000
    days = prepare_windows(data)[0]["day"]
    assert all(days[d]["features"]["regime"] == "warmup" for d in DATES[:5])
    info = days[DATES[-1]]["features"]
    assert info["prior5_atr"] == 20 and info["atr"] == 31
    assert info["regime"] == "shock" and info["stop_points"] == 47
    run, signals = replay(days, "day", "trend_atr", "both", 1)
    assert not signals and not run["trades"]


@pytest.mark.parametrize("window,entry,exit_at,net", [
    ("day", "09:01", "09:30", -80), ("night", "15:16", "15:45", -100),
    ("us", "22:31", "23:00", -100),
])
@pytest.mark.parametrize("direction", [-1, 1])
def test_signals_side_and_costs(window, entry, exit_at, net, direction):
    samples = prepare_windows(history(window, direction))[0][window]
    side = "buy" if direction > 0 else "sell"
    result, signals = replay(samples, window, "trend_atr", side, 1)
    trade, = result["trades"]
    assert len(signals) == 2 and trade["side"] == side
    assert trade["entry_time"][11:16] == entry and trade["exit_time"][11:16] == exit_at
    assert trade["stop_points"] == 30 and trade["net_pnl"] == net
    other = "sell" if direction > 0 else "buy"
    assert not replay(samples, window, "trend_atr", other, 1)[0]["trades"]
    stressed, _ = replay(samples, window, "trend_atr", side, 2)
    assert stressed["trades"][0]["net_pnl"] == net - (20 if window == "day" else 40)


def test_stop_uses_fill_and_does_not_guarantee_exit_price():
    data = history()
    last = data["product_bars"][-46:]
    last[16]["low"] = 39985
    last[17].update(open=39900, low=39890)
    samples = prepare_windows(data)[0]["day"]
    trade, = replay(samples, "day", "trend_atr", "both", 1)[0]["trades"]
    assert trade["exit_time"][11:16] == "09:02"
    assert trade["exit_price"] == 39899 and trade["exit_reason"].endswith("_stop")


def test_atr_does_not_shrink_to_fit_budget():
    samples = prepare_windows(history(width=50))[0]["day"]
    runs = {v: replay(samples, "day", v, "both", 1)[0] for v in ("trend_fixed", "trend_atr")}
    assert runs["trend_atr"]["summary"]["risk_counts"] == {"order_size_denied": 1}
    assert not runs["trend_atr"]["trades"]
    assert matched_stops(runs)["fixed_only_net"] == -80


def test_range_reversal_only_at_edge():
    data = history()
    for key in data:
        for i, row in enumerate(data[key][-46:][:15]):
            price = 40000 if i == 0 else 40010 if i % 2 else 39990
            if i == 14:
                price = 40014
            row.update(open=price, close=price, high=price + 10, low=price - 10)
    samples = prepare_windows(data)[0]["day"]
    assert samples[DATES[-1]]["features"]["regime"] == "range"
    trade, = replay(samples, "day", "range_fade", "both", 1)[0]["trades"]
    assert trade["side"] == "sell"
    assert not replay(samples, "day", "trend_atr", "both", 1)[0]["trades"]


def test_missing_night_data_and_cross_month_rejected():
    data = history("us")
    data["tx_bars"].pop(-1)
    data["product_bars"][1]["contract_symbol"] = "TMFL6"
    samples, excluded = prepare_windows(data)
    assert len(samples["us"]) == 4
    assert excluded["us"][DATES[0]] == "contract_mismatch"
    assert excluded["us"][DATES[-1]] == "incomplete"
