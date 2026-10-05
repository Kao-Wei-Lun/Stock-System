"""Independent diagnostics; preserve raw trials rather than invent missing fills."""
from datetime import datetime
from zoneinfo import ZoneInfo

from paper_trading.risk_engine import determine_session, trading_session_key


def audit_day_only_trades(trades):
    """A same-night midnight crossing is valid; a day/night crossing is not.

    Absence of this anomaly does not certify contract identity or calendar quality.
    This audit never removes trades or replaces prices to manufacture corrected P&L.
    """
    anomalies = []
    for trade in trades:
        timestamps = [datetime.fromisoformat(trade[k]) for k in ("entry_time", "exit_time")]
        timestamps = [t.replace(tzinfo=ZoneInfo("Asia/Taipei")) if t.tzinfo is None
                      else t.astimezone(ZoneInfo("Asia/Taipei")) for t in timestamps]
        sessions = [determine_session(t) for t in timestamps]
        reason = None
        if timestamps[1] < timestamps[0]:
            reason = "exit_before_entry"
        elif any(s is None for s in sessions):
            reason = "outside_regular_session_definition"
        elif trading_session_key(timestamps[0], sessions[0]) != trading_session_key(timestamps[1], sessions[1]):
            reason = "day_only_crosses_session"
        if reason:
            anomalies.append({"reason": reason, **{key: trade.get(key) for key in
                              ("trade_id", "entry_time", "exit_time", "entry_price", "exit_price", "net_pnl")}})
    return {"policy_version": "day-only-execution-audit-v1", "checked_trades": len(trades),
            "session_check_passed": not anomalies, "anomalies": anomalies,
            "warning": "跨盤異常不可作為策略有效證據；本檢查不代表已核對實際契約、結算日或缺棒。"}
