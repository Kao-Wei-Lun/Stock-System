from datetime import datetime, timedelta

import pytest

from paper_trading.range_rejection_strategy import RangeRejectionStrategyEngine, STRATEGY_TYPE
from paper_trading.shared_pool_strategy import SharedRegimePoolStrategyEngine
from paper_trading.strategy_engine import SignalAction, StrategyConfig
from paper_trading.cost_model import OrderSide, SessionType, CostModel, TMF_SPEC
from paper_trading.simulation_broker import Bar
from paper_trading.replay_engine import ReplayEngine


def bar(n, **values):
    return Bar(**{**dict(time=datetime(2026,10,5,8,45)+timedelta(minutes=n),open=20000,
        high=20050,low=19950,close=20010 if n%2 else 19990,volume=100,symbol='TMFJ6'),**values})


def prime(skip=None, cost=None):
    engine=RangeRejectionStrategyEngine(cost_model=cost)
    for n in range(30):
        if n == skip: continue
        engine.update_tx_bar(bar(n))
        assert engine.update_tmf_bar(bar(n),SessionType.DAY) is None
    return engine


def candidate(engine, long=False, trending=False):
    candle=bar(30,high=19960 if long else 20060,low=19940 if long else 20040,close=19952 if long else 20048)
    engine.update_tx_bar(bar(30, close=20060) if trending else bar(30))
    assert engine.update_tmf_bar(candle,SessionType.DAY) is None
    confirmation=bar(31,high=19960 if long else 20049,low=19951 if long else 20040,close=19956 if long else 20044)
    engine.update_tx_bar(bar(31, close=20062) if trending else bar(31))
    return engine.update_tmf_bar(confirmation,SessionType.DAY)


@pytest.mark.parametrize('long',[False,True])
def test_separate_confirmation_and_adverse_first_exit(long):
    engine=prime()
    signal=candidate(engine,long)
    assert signal.action == (SignalAction.BUY if long else SignalAction.SELL) and signal.qty == 1
    engine.set_position_info(signal.entry_price,OrderSide.BUY if long else OrderSide.SELL)
    exit_signal=engine.update_tmf_bar(bar(32,high=20100,low=19900),SessionType.DAY,
        has_position=True,position_side=OrderSide.BUY if long else OrderSide.SELL,position_qty=1)
    assert 'stop_signal' in exit_signal.reason


@pytest.mark.parametrize('case',['gap','cost','future_tx','trend'])
def test_bad_regime_data_or_cost_blocks_entry(case):
    engine=prime(skip=3 if case=='gap' else None,cost=CostModel(broker_fee_per_side=1000) if case=='cost' else None)
    if case=='future_tx': engine.update_tx_bar(bar(99))
    if case=='trend': engine._tx=[bar(n,close=20000+n*2) for n in range(30)]
    assert candidate(engine, trending=case=='trend') is None


def test_replay_registration_and_bot_restriction(client):
    from paper_trading.bot_runner import PaperTradingBot
    for name,kind in [(STRATEGY_TYPE,RangeRejectionStrategyEngine),('tmf_shared_regime_pool_v1',SharedRegimePoolStrategyEngine)]:
        config=StrategyConfig.from_dict({'strategy_type':name})
        assert isinstance(ReplayEngine(strategy_config=config)._make_strategy(),kind)
        with pytest.raises(ValueError): PaperTradingBot(999,strategy_config=config)
        assert name in client.get('/api/paper-trading/research/strategies').json()['replay_only']


def test_shared_pool_delegates_existing_position_only_to_owner(monkeypatch):
    engine=SharedRegimePoolStrategyEngine(StrategyConfig(),CostModel(),TMF_SPEC)
    calls=[]
    monkeypatch.setattr(engine.trend,'update_tmf_bar',lambda *a,**kw:calls.append('trend') or 'signal')
    monkeypatch.setattr(engine.range,'update_tmf_bar',lambda *a,**kw:calls.append('range') or 'signal')
    monkeypatch.setattr(engine.range,'warmup_tmf_bar',lambda *a:calls.append('range_warmup'))
    engine.update_tmf_bar(bar(30),SessionType.DAY,has_position=False)
    assert calls == ['trend','range_warmup'] and engine.owner is engine.trend
    calls.clear()
    engine.update_tmf_bar(bar(31),SessionType.DAY,has_position=True)
    assert calls == ['range_warmup','trend']
