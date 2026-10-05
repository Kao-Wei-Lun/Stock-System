from datetime import datetime, timedelta

import pytest

from paper_trading.replay_data import annotate_contracts, bar_fingerprint
from paper_trading.replay_engine import ReplayEngine
from paper_trading.risk_engine import RiskConfig, HoldingPolicy, RiskEngine, minutes_to_session_close
from paper_trading.cost_model import SessionType
from paper_trading.strategy_engine import Signal, SignalAction, SignalDirection
from paper_trading.winrate_search import ranked, balanced_eligible


def bars(start, count, contract="TMFF6", expiry="2026-06-17", price=20000):
    dt = datetime.fromisoformat(start)
    return [dict(time=(dt + timedelta(minutes=i)).isoformat(), open=price,
                 high=price + 1, low=price - 1, close=price, volume=10,
                 contract_symbol=contract, expiry_date=expiry,
                 contract_metadata_status="verified") for i in range(count)]


class EntryOnce:
    def __init__(self, entry):
        self.entry = entry
        self.position_updates = 0

    def reset_session(self):
        pass

    def update_tx_bar(self, bar):
        pass

    def update_tmf_bar(self, bar, session, **state):
        if bar.time.isoformat() == self.entry and not state["has_position"]:
            return Signal(bar.time, SignalDirection.LONG, SignalAction.BUY, reason="boundary_test")

    def set_position_info(self, *args):
        self.position_updates += 1

    def clear_position_info(self):
        pass


def replay(monkeypatch, rows, *, risk=None, entry=None, tx=None):
    instances = []
    def factory(self):
        obj = EntryOnce(entry or rows[0]["time"])
        instances.append(obj)
        return obj
    monkeypatch.setattr(ReplayEngine, "_make_strategy", factory)
    config = risk or RiskConfig(starting_equity=250000, max_contracts_hard=1,
                               no_open_on_expiry_day=False)
    return ReplayEngine(risk_config=config).run(rows if tx is None else tx, rows), instances


def test_expiring_position_flattened_at_1325_without_roll_profit(monkeypatch):
    rows = bars("2026-06-17T13:13:00+08:00", 17)
    rows += bars("2026-06-17T15:00:00+08:00", 4, "TMFG6", "2026-07-15", 20600)
    result, _ = replay(monkeypatch, rows)
    assert not result.error
    assert len(result.trades) == 1
    assert result.trades[0]["exit_time"].startswith("2026-06-17T13:25")
    assert result.trades[0]["net_pnl"] < 0
    assert result.execution_quality["valid_for_research"]


def test_default_blocks_expiry_day_but_allows_next_month(monkeypatch):
    config = RiskConfig(starting_equity=250000, max_contracts_hard=1)
    result, _ = replay(monkeypatch, bars("2026-06-17T09:00:00+08:00", 3), risk=config)
    assert result.fills == []
    result, _ = replay(monkeypatch, bars("2026-06-17T15:00:00+08:00", 3, "TMFG6", "2026-07-15"), risk=config)
    assert len(result.trades) == 1


def test_pending_entry_rechecked_before_expiry_close_buffer(monkeypatch):
    result, _ = replay(monkeypatch, bars("2026-06-17T13:14:00+08:00", 3))
    assert result.signals
    assert result.fills == []  # 13:15 cannot fill the order from 13:14.


@pytest.mark.parametrize("change_contract", [True, False])
def test_missing_close_aborts_without_cross_session_fill(monkeypatch, change_contract):
    rows = bars("2026-06-16T13:00:00+08:00", 2)
    rows += bars("2026-06-16T15:00:00+08:00", 2,
                 "TMFG6" if change_contract else "TMFF6", "2026-07-15" if change_contract else "2026-06-17", 20600)
    result, _ = replay(monkeypatch, rows)
    assert result.error and not result.execution_quality["complete"]
    assert len(result.fills) == 1 and result.trades == []
    assert result.account_final["position"] is not None
    assert result.equity_curve[-1]["timestamp"].startswith("2026-06-16T13:01")


def test_flat_gap_cancels_pending_entry_and_rewarms(monkeypatch):
    rows = bars("2026-06-16T09:00:00+08:00", 1) + bars("2026-06-16T09:02:00+08:00", 2)
    result, instances = replay(monkeypatch, rows)
    assert not result.fills
    assert result.execution_quality["cancelled_boundary_orders"] == 1
    assert len(instances) == 2


def test_holding_gap_is_unverified_and_preserves_stop_state(monkeypatch):
    rows = bars("2026-06-16T09:00:00+08:00", 2) + bars("2026-06-16T09:03:00+08:00", 2)
    result, instances = replay(monkeypatch, rows)
    assert not result.error and len(result.trades) == 1
    assert len(instances) == 1 and instances[0].position_updates == 1
    assert result.execution_quality["gaps_with_position"] == 1
    assert result.summary["research_assessment"]["status"] == "execution_unverified"


def test_midnight_is_same_night_session(monkeypatch):
    result, _ = replay(monkeypatch, bars("2026-06-15T23:58:00+08:00", 5))
    assert not result.error and len(result.trades) == 1
    assert result.execution_quality["valid_for_research"]
    assert result.trades[0]["exit_price"] == 19998  # Finalization uses night slippage.


def test_pending_order_does_not_cross_sessions(monkeypatch):
    rows = bars("2026-06-16T09:00:00+08:00", 1) + bars("2026-06-16T15:00:00+08:00", 2)
    result, _ = replay(monkeypatch, rows)
    assert not result.fills
    assert result.execution_quality["cancelled_boundary_orders"] == 1


def test_unmatched_contract_never_trades_alias(monkeypatch):
    rows = bars("2026-06-16T09:00:00+08:00", 3)
    rows = annotate_contracts(rows, [])
    result, _ = replay(monkeypatch, rows)
    assert not result.fills and not result.execution_quality["valid_for_research"]


def test_roll_inside_session_aborts_open_position(monkeypatch):
    rows = bars("2026-06-16T09:00:00+08:00", 2) + bars("2026-06-16T09:02:00+08:00", 2, "TMFG6", "2026-07-15", 20600)
    result, _ = replay(monkeypatch, rows)
    assert result.error and not result.trades and len(result.fills) == 1


def test_direction_roll_cancels_pending_order(monkeypatch):
    rows = bars("2026-06-16T09:00:00+08:00", 3)
    tx = [rows[0], *[{**r, "contract_symbol": "TMFG6", "expiry_date": "2026-07-15"} for r in rows[1:]]]
    result, _ = replay(monkeypatch, rows, tx=tx)
    assert not result.fills
    assert result.execution_quality["contract_resets"] == 1


def test_legacy_data_remains_readable_but_unverified(monkeypatch):
    rows = [{k: v for k, v in row.items() if k not in ("contract_symbol", "expiry_date", "contract_metadata_status")}
            for row in bars("2026-06-16T09:00:00+08:00", 3)]
    result, _ = replay(monkeypatch, rows)
    assert not result.error and len(result.trades) == 1
    assert not result.execution_quality["valid_for_research"]


@pytest.mark.parametrize("invalid", ["duplicate", "reversed", "nan", "ohlc", "expiry"])
def test_invalid_input_never_partially_replays(invalid):
    rows = bars("2026-06-16T09:00:00+08:00", 3)
    if invalid == "duplicate":
        rows[1] = rows[0]
    elif invalid == "reversed":
        rows.reverse()
    elif invalid == "nan":
        rows[1]["close"] = float("nan")
    elif invalid == "ohlc":
        rows[1]["low"] = 21000
    else:
        rows[1]["expiry_date"] = "not-a-date"
    result = ReplayEngine().run(rows, rows)
    assert result.error and result.fills == [] and result.bar_count == 0


def test_exact_contract_matching_never_changes_prices_or_guesses():
    original = bars("2026-06-16T09:00:00+08:00", 3)
    contracts = [original[0], original[1], {**original[1], "contract_symbol": "TMFG6"}]
    enriched = annotate_contracts(original, contracts)
    assert [r["contract_metadata_status"] for r in enriched] == ["verified", "ambiguous", "unmatched"]
    assert "contract_symbol" not in enriched[1]
    assert [bar_fingerprint(r) for r in enriched] == [bar_fingerprint(r) for r in original]


def test_expiry_close_applies_even_to_overnight_positions():
    risk = RiskEngine(RiskConfig(holding_policy=HoldingPolicy.OVERNIGHT_ALLOWED))
    dt = datetime.fromisoformat("2026-06-17T13:25:00+08:00")
    assert minutes_to_session_close(dt, SessionType.DAY, is_expiry_day=True) == 5
    assert minutes_to_session_close(dt, SessionType.DAY) == 20
    assert risk.check_must_flatten(dt, SessionType.DAY, is_expiry_day=True)
    assert not risk.check_must_flatten(dt, SessionType.DAY)


def test_unverified_winner_is_diagnostic_only():
    row = {"candidate_id": "invalid", "assessment": dict(status="execution_unverified",
           sample_size=200, win_rate_pct=99, expectancy_net=500, profit_factor=10, max_drawdown_pct=1)}
    assert ranked([row]) == [row]
    assert ranked([row], minimum_trades=60) == []
    assert not balanced_eligible(row)
