import pytest
from paper_trading.research_audit import audit_day_only_trades


@pytest.mark.parametrize("entry,exit,passed", [
    ("2026-06-17T13:15:00+08:00", "2026-06-17T15:03:00+08:00", False),
    ("2026-06-17T23:55:00+08:00", "2026-06-18T00:05:00+08:00", True),
    ("2026-06-17T10:00:00+08:00", "2026-06-17T10:10:00+08:00", True),
    ("2026-06-17T10:00:00+08:00", "2026-06-18T10:10:00+08:00", False),
    ("2026-06-17T10:00:00+08:00", "2026-06-17T09:59:00+08:00", False),
    ("2026-06-17T15:55:00+00:00", "2026-06-17T16:05:00+00:00", True),
])
def test_day_only_session_audit_preserves_midnight_and_rejects_crossing(entry, exit, passed):
    trade = {"entry_time": entry, "exit_time": exit, "net_pnl": 5948}
    result = audit_day_only_trades([trade])
    assert result["session_check_passed"] is passed
    assert trade["net_pnl"] == 5948


def test_empty_audit_does_not_claim_data_quality_verified():
    result = audit_day_only_trades([])
    assert result["checked_trades"] == 0
    assert result["warning"]
