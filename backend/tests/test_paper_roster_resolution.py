"""The paper roster probe never needs a live account or a quote subscription."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

import fubon_futopt_provider as futopt
from futopt_session import TAIPEI_TZ
from paper_trading import roster_recovery as roster


NOW = datetime(2026, 12, 23, 7, 11, tzinfo=TAIPEI_TZ)


def contract(symbol, suffix="A7", expiry="2027-01-20"):
    return dict(requested_symbol=symbol, resolved_symbol=symbol + suffix,
                instrument_type="future", end_date=expiry)


def provider(*results):
    return SimpleNamespace(resolve_contract=AsyncMock(side_effect=results),
                           history_block_reason=Mock(return_value=None))


def test_retry_backoff_is_bounded_and_preserves_only_safe_reasons():
    previous = None
    for attempt, seconds in enumerate([60, 120, 240, 300, 300], start=1):
        previous = roster.defer(NOW, "missing_contract", previous)
        assert previous == roster.PendingRoster(
            attempt, NOW + timedelta(seconds=seconds), "missing_contract")
    assert roster.defer(NOW, "rate_limited").next_check_at == NOW + timedelta(seconds=120)
    assert roster.defer(NOW, "private provider details").reason == "unavailable"


@pytest.mark.anyio
async def test_18_bots_share_one_validated_pair_even_if_started_concurrently():
    source = provider(contract("TMF"), contract("TXF", expiry="2027-01-20T00:00:00+08:00"))
    probe = roster.RosterProbe(source, now=NOW)
    pairs = await asyncio.gather(*(probe.resolve_pair("TMF", "TXF") for _ in range(18)))
    assert source.resolve_contract.await_args_list == [
        call("TMF", session="AUTO", strict=True), call("TXF", session="AUTO", strict=True)]
    pairs[0][0]["resolved_symbol"] = "changed"
    assert all((tmf["resolved_symbol"], txf["resolved_symbol"]) == ("TMFA7", "TXFA7")
               for tmf, txf in pairs[1:])
    with pytest.raises(ValueError):
        await probe.resolve_pair("MXF", "TXF")


@pytest.mark.anyio
@pytest.mark.parametrize("failure,reason", [
    (None, "missing_contract"),
    (futopt.FutoptRosterUnavailable("rate_limited"), "rate_limited"),
    (futopt.FutoptRosterUnavailable("private details"), "unavailable"),
    (TimeoutError("private details"), "timeout"),
    (ConnectionError("private details"), "network"),
])
async def test_failure_is_shared_across_batch_only_and_next_probe_can_recover(failure, reason):
    source = provider(failure, contract("TMF"), contract("TXF"))
    probe = roster.RosterProbe(source, now=NOW)
    results = await asyncio.gather(*(probe.resolve_pair("TMF", "TXF") for _ in range(18)),
                                   return_exceptions=True)
    assert all(isinstance(exc, roster.RosterUnavailable) and exc.reason == reason for exc in results)
    assert "private" not in str(results)
    source.resolve_contract.assert_awaited_once_with("TMF", session="AUTO", strict=True)
    next_batch = roster.RosterProbe(source, now=NOW + timedelta(minutes=5))
    assert await next_batch.resolve_pair("TMF", "TXF") == (contract("TMF"), contract("TXF"))


@pytest.mark.anyio
@pytest.mark.parametrize("broken", [
    None, "bad", {}, {"resolved_symbol": "TXFA7"},
    dict(contract("TXF"), requested_symbol="TMF"),
    dict(contract("TXF"), instrument_type="option"),
    dict(contract("TXF"), end_date=None),
    dict(contract("TXF"), end_date="invalid"),
    dict(contract("TXF"), resolved_symbol="TXF"),
    dict(contract("TXF"), resolved_symbol="TMFA7"),
    contract("TXF", "A6"), contract("TXF", "B7"),
    contract("TXF", "B7", "2027-02-17"), contract("TXF", "A7", "2027-01-21"),
    contract("TXF", "L6", "2026-12-16"),
])
async def test_incomplete_or_conflicting_direction_never_releases_any_bot(broken):
    source = provider(contract("TMF"), broken)
    probe = roster.RosterProbe(source, now=NOW)
    for _ in range(2):
        with pytest.raises(roster.RosterUnavailable):
            await probe.resolve_pair("TMF", "TXF")
    assert source.resolve_contract.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize("expiry", ["2027-03-17", "2037-03-18"])
async def test_distant_month_cannot_substitute_for_missing_near_month(expiry):
    source = provider(*(contract(s, "C7", expiry) for s in ("TMF", "TXF")))
    with pytest.raises(roster.RosterUnavailable, match="contract_mismatch"):
        await roster.RosterProbe(source, now=NOW).resolve_pair("TMF", "TXF")
    assert source.resolve_contract.await_count == 1


@pytest.mark.anyio
async def test_expiry_close_is_checked_in_taipei_even_within_one_batch(monkeypatch):
    clock = datetime(2027, 1, 20, 5, 29, tzinfo=timezone.utc)
    monkeypatch.setattr(roster, "taipei_now", lambda: clock)
    source = provider(contract("TMF", expiry=date(2027, 1, 20)), contract("TXF"))
    probe = roster.RosterProbe(source)
    await probe.resolve_pair("TMF", "TXF")
    clock += timedelta(minutes=1)
    with pytest.raises(roster.RosterUnavailable, match="expired_contract"):
        await probe.resolve_pair("TMF", "TXF")
    assert source.resolve_contract.await_count == 2


@pytest.mark.anyio
async def test_retry_after_and_provider_unavailable_prevent_outbound_calls():
    source = provider(contract("TMF"))
    source.history_block_reason.side_effect = ["client_unavailable", None, "rate_limited"]
    with pytest.raises(roster.RosterUnavailable, match="client_unavailable"):
        await roster.RosterProbe(source, now=NOW).resolve_pair("TMF", "TXF")
    source.resolve_contract.assert_not_awaited()
    with pytest.raises(roster.RosterUnavailable, match="rate_limited"):
        await roster.RosterProbe(source, now=NOW).resolve_pair("TMF", "TXF")
    source.resolve_contract.assert_awaited_once_with("TMF", session="AUTO", strict=True)


@pytest.mark.anyio
async def test_timeout_is_bounded_and_shutdown_cancellation_is_propagated():
    started = asyncio.Event()

    async def hang(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    source = SimpleNamespace(resolve_contract=hang)
    with pytest.raises(roster.RosterUnavailable, match="timeout"):
        await roster.RosterProbe(source, now=NOW, timeout_seconds=.02).resolve_pair("TMF", "TXF")
    started.clear()
    probe = roster.RosterProbe(source, now=NOW)
    task = asyncio.create_task(probe.resolve_pair("TMF", "TXF"))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.anyio
async def test_broker_cooldown_outlives_retry_delay_and_recovers_on_fresh_roster(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(futopt, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: 0))
    error = RuntimeError("private details")
    error.response = SimpleNamespace(status_code=429, headers={"Retry-After": "210"})
    rows = [{"symbol": symbol, "type": "FUTURE", "contractType": "I", "endDate": "2027-01-20"}
            for symbol in ("TMFA7", "TXFA7")]
    fetch = AsyncMock(side_effect=[error, {"data": rows}, {"data": []}, {"data": []}])
    source = futopt.FubonFutoptProvider(SimpleNamespace(fetch_futopt_tickers=fetch))
    for second in (0, 120):
        clock[0] = second
        with pytest.raises(roster.RosterUnavailable, match="rate_limited"):
            await roster.RosterProbe(source, now=NOW).resolve_pair("TMF", "TXF")
        assert fetch.await_count == 1
    clock[0] = 211
    tmf, txf = await roster.RosterProbe(source, now=NOW).resolve_pair("TMF", "TXF")
    assert (tmf["resolved_symbol"], txf["resolved_symbol"]) == ("TMFA7", "TXFA7")
