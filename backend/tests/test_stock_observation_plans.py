import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.daily_report.trade_plans import build_stock_plan, evaluate_plan, persist_plans


def rows():
    history = [{"date": f"2026-09-{i:02}", "open": 100, "high": 102, "low": 98, "close": 100, "volume": 1000000} for i in range(1, 21)]
    return history + [{"date": "2026-09-21", "open": 102, "high": 105, "low": 101, "close": 104, "volume": 2000000}]


def plan():
    return build_stock_plan({"ticker": "TEST", "instrument_type": "個股", "signal_status": "new_breakout"}, rows(), "2026-09-21")


def bar(date, o, h, low, c):
    return {"date": date, "open": o, "high": h, "low": low, "close": c, "volume": 1000000}


def test_plan_is_stable_and_missing_or_future_data_does_not_create_eligibility():
    p = plan()
    assert p["strategy_id"] == "stock_compression_breakout"
    assert p["plan_id"] == plan()["plan_id"]
    assert p["stop_price"] < p["entry_trigger"] < p["max_entry_price"]
    assert build_stock_plan({"instrument_type": "個股"}, rows(), "2026-09-20")["execution_status"] == "not_eligible"
    assert build_stock_plan({"instrument_type": "ETF"}, rows(), "2026-09-21")["execution_status"] == "not_eligible"


def test_gap_above_chase_limit_cancels_without_fake_profit():
    result = evaluate_plan(plan(), [bar("2026-09-22", 110, 112, 108, 111)], "2026-09-22")
    assert result["execution_status"] == "cancelled"
    assert result["net_return_pct"] is None


def test_ambiguous_intrabar_entry_and_stop_not_counted_as_win():
    result = evaluate_plan(plan(), [bar("2026-09-22", 100, 106, 97, 104)], "2026-09-22")
    assert result["execution_status"] == "ambiguous"


def test_stop_gap_and_costs_are_accounted_after_entry():
    result = evaluate_plan(plan(), [bar("2026-09-22", 105, 107, 103, 106),
                                    bar("2026-09-23", 90, 92, 88, 91)], "2026-09-23")
    assert result["execution_status"] == "closed"
    assert result["exit_price"] < 90
    assert result["net_return_pct"] < (90 / 105 - 1) * 100


def test_expiry_and_frozen_daily_plan(tmp_path):
    future = [bar(f"2026-09-{i}", 101, 102, 100, 101) for i in (22, 23, 24)]
    assert evaluate_plan(plan(), future, "2026-09-24")["execution_status"] == "expired"
    path = persist_plans(tmp_path, "2026-09-21", [plan()])
    content = path.read_bytes()
    persist_plans(tmp_path, "2026-09-21", [])
    assert path.read_bytes() == content
