from types import SimpleNamespace
import pytest
import fubon_provider
import fubon_history_pool


@pytest.mark.anyio
async def test_history_calls_share_budget_even_after_failure(monkeypatch):
    clock = [100.0]
    starts = []
    monkeypatch.setattr(fubon_history_pool, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    async def sleep(delay): clock[0] += delay
    monkeypatch.setattr(fubon_provider.asyncio, 'sleep', sleep)
    manager = fubon_provider.FubonSDKManager()
    def request(*args, **kwargs):
        starts.append(clock[0])
        if len(starts) == 1: raise RuntimeError('provider unavailable')
        return {'data': []}
    async def ready(**kwargs): return True
    monkeypatch.setattr(manager, 'ensure_marketdata_ready', ready)
    monkeypatch.setattr(manager, 'get_rest_stock', lambda: SimpleNamespace(historical=SimpleNamespace(candles=request)))
    with pytest.raises(RuntimeError): await manager.fetch_stock_historical_candles('2330')
    await manager.fetch_stock_historical_candles('2317')
    await manager.fetch_stock_historical_candles('2609')
    assert starts == pytest.approx([100, 101.1, 102.2])
