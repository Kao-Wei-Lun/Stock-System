import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import signal_validation as sv
from scripts.codex_daily_report_direct_db import classify, score
from scripts.daily_report.scoring import candidate_score_breakdown
from scripts.daily_report.validation import performance_summary_lines


def test_pending_horizons_do_not_count_as_losses():
    payload = [{"report_date": "2026-09-01", "signals": [{"ticker": "TEST", "close": 100}]}]
    rows = [{"date": "2026-09-01", "close": 100}, {"date": "2026-09-02", "close": 101}]
    results = sv.compute_backtests(payload, lambda _: rows)
    summary = sv.summarize_backtests(results, today_count=1)
    assert summary["avg_hit_1d"] == 100
    for days in (3, 5, 10):
        assert results[0][f"hit_{days}d"] is None
        assert summary[f"avg_hit_{days}d"] is None
        assert summary["horizon_samples"][str(days)] == {"mature": 0, "pending": 1}
    assert summary["failed_breakout_ratio"] is None


def test_setup_deduplication_covers_earlier_dates_and_keeps_legacy_maturity():
    rows=[
        {'ticker':'AAA','signal_date':'2026-09-01','setup_id':'old'},
        {'ticker':'AAA','signal_date':'2026-09-02','setup_id':'old','return_1d':5},
        {'ticker':'BBB','signal_date':'2026-09-02','return_1d':5},
        {'ticker':'CCC','signal_date':'2026-09-02','setup_id':'new','return_1d':-5,'hit_1d':False},
    ]
    results=sv.summarize_backtests(rows,today_count=3,lookback_days=1)['independent_events']
    assert results['count']==results['duplicates']==results['unknown_identity']==1
    assert results['legacy_mature_counts']['1']==1
    assert next(iter(results['groups'].values()))['1']['positive_price_return_pct']==0


def test_price_summary_distinguishes_daily_cohorts_from_independent_setups():
    rows = [
        {"ticker": "TEST", "signal_date": "2026-09-01", "setup_id": "repeated",
         "signal_status": "watch_only", "return_5d": 3, "hit_5d": True, "failed_signal": False,
         "instrument_type": "個股", "strategy_id": "stock_compression_breakout", "market_regime": "risk_off"},
        {"ticker": "TEST", "signal_date": "2026-09-02", "setup_id": "repeated",
         "signal_status": "watch_only", "return_5d": -3, "hit_5d": False, "failed_signal": True},
        {"ticker": "OTHER", "signal_date": "2026-09-03", "signal_status": "watch_only"},
    ]
    summary = sv.summarize_backtests(rows, today_count=1)

    assert summary["status_cohorts"]["watch_only"]["5"] == {
        "mature": 2, "pending": 1, "positive_price_return_pct": 50,
    }
    assert summary["signal_invalidation"] == {"reached": 1, "evaluable": 2, "pending": 1}
    assert summary["independent_events"]["count"] == 1
    assert summary["independent_events"]["duplicates"] == 1
    assert summary["independent_events"]["unknown_identity"] == 1

    markdown = "\n".join(performance_summary_lines("## 5) 訊號後績效驗證摘要", summary))
    assert "| 5 日 | 2 | 1 | 50.00% |" in markdown
    assert "| 觀察中 | 2 | 1 | 50.00% |" in markdown
    assert "（1／2 筆可判定）" in markdown
    assert "| 個股／收斂突破／風險趨避 | —（0／1） | —（0／1） | 100.00%（1／0） | —（0／1） |" in markdown
    assert "費用、滑價及實際成交條件未計入" in markdown


def test_legacy_list_with_bom_wins_over_markdown_and_retains_unknown_score(tmp_path):
    path = tmp_path / "signals_2026-09-01.json"
    path.write_text(json.dumps([{"ticker": "2330.tw", "close": 100}]), encoding="utf-8-sig")
    result = sv.load_signal_payloads(tmp_path)[0]["signals"][0]
    assert result["ticker"] == "2330.TW"
    assert result["signal_date"] == "2026-09-01"
    assert result["signal_status"] == "watch_only"
    assert result["status_quality"] == "missing_evidence"
    assert result["score_version"] == "legacy_unverified"


def test_missing_signal_date_bar_does_not_shift_entry_to_future():
    payload = [{"report_date": "2026-09-01", "signals": [{"ticker": "TEST", "close": 100}]}]
    assert sv.compute_backtests(payload, lambda _: [{"date": "2026-09-02", "close": 101}]) == []


def test_rerun_keeps_both_signal_revisions(tmp_path):
    for price in (100, 101):
        sv.save_daily_signals(tmp_path, "2026-09-01", [{"ticker": "TEST", "close": price}])
    assert len(list((tmp_path / "signal_revisions" / "2026-09-01").glob("*.json"))) == 2
    assert json.loads((tmp_path / "signals_2026-09-01.json").read_text())["signals"][0]["close"] == 101


def test_fallback_requires_historical_confirmation_and_uses_shared_score():
    row = {"close": 101, "open": 100, "high": 102, "low_20": 95,
           "high_20": 100, "ma5": 99, "ma20": 98, "volume_ratio": 1.8,
           "institutional_5d_sum": 100, "foreign_5d_sum": 50}
    assert classify(row) == "new_breakout"
    assert classify({**row, "signal_days_5": 2, "breakout_hold_days": 2}) == "confirmed_uptrend"
    expected = candidate_score_breakdown(close=101, breakout_price=100, signal_low=95,
        candle={"high": 102, "is_red": True, "is_black": False, "long_upper": False},
        volume_expanded=True, volume_ratio=1.8, chip=row, kline_summary="", validation=row)
    assert score(row) == expected


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "-Infinity"])
def test_nonfinite_values_are_missing(value):
    assert sv.to_float(value) is None
