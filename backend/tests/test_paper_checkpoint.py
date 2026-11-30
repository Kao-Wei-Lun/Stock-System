from datetime import datetime
import json
import pytest
from paper_trading.bot_runner import PaperTradingBot
from paper_trading.checkpoint import enable, save, encode, decode
from paper_trading.cost_model import OrderSide, SessionType
from paper_trading.simulation_broker import Bar
from paper_trading.strategy_engine import StrategyConfig


@pytest.mark.parametrize('kind',['v2','tmf_kd_macd_ma_v14','tmf_regime_pullback_v1','tmf_auto_kd_psar_5m'])
def test_full_graph_roundtrip_and_pending_order_identity(tmp_path,kind):
    config=StrategyConfig.from_dict({'strategy_type':kind})
    bot=PaperTradingBot(bot_id=3,strategy_config=config,tmf_symbol='TMFJ6',tx_symbol='TXJ6')
    enable(bot,tmp_path);bot.start()
    order=bot.broker.create_market_order('TMFJ6',OrderSide.BUY,1,reason='checkpoint-test')
    bot.account.cash=123456.78
    bot.account.daily_realized_pnl=-42
    bot.account.cooldown_remaining_bars=9
    bot._bar_count=17
    save(bot)
    new=PaperTradingBot(bot_id=3,strategy_config=config,tmf_symbol='TMFJ6',tx_symbol='TXJ6')
    assert enable(new,tmp_path)
    new.start()
    assert new._bar_count==17 and new.account.cash==123456.78
    assert new.account.daily_realized_pnl==-42 and new.account.cooldown_remaining_bars==9
    assert new.broker.pending_orders[0] is new.broker.all_orders[0]
    fills=new.broker.process_bar(Bar(datetime(2026,10,15,9),20000,20010,19990,20000,10,'TMFJ6'))
    assert len(fills)==1
    new.account.on_fill(fills[0]);save(new)
    third=PaperTradingBot(bot_id=3,strategy_config=config,tmf_symbol='TMFJ6',tx_symbol='TXJ6')
    enable(third,tmp_path)
    assert third.account.position.qty==1 and len(third.broker.all_fills)==1
    assert third.broker.pending_orders==[]


def test_corrupt_and_config_changed_fail_closed(tmp_path):
    bot=PaperTradingBot(bot_id=2);enable(bot,tmp_path);save(bot)
    changed=PaperTradingBot(bot_id=2,tmf_symbol='TMFZ6')
    with pytest.raises(ValueError):enable(changed,tmp_path)
    p=tmp_path/'2.json';p.write_text('{}')
    with pytest.raises((KeyError,ValueError)):enable(PaperTradingBot(bot_id=2),tmp_path)


@pytest.mark.parametrize('pending_order',[False, True])
def test_verified_margin_change_preserves_bot_and_checkpoint(tmp_path,pending_order):
    from paper_trading.risk_engine import RiskConfig

    old=PaperTradingBot(bot_id=2,tmf_symbol='TMFJ6',tx_symbol='TXFJ6')
    enable(old,tmp_path)
    old.account.cash=142000
    old._bar_count=81
    if pending_order:
        old.broker.create_market_order('TMFJ6',OrderSide.BUY,1)
    save(old)

    config=RiskConfig(initial_margin_per_contract=35050)
    resumed=PaperTradingBot(bot_id=2,risk_config=config,tmf_symbol='TMFJ6',tx_symbol='TXFJ6')
    assert enable(resumed,tmp_path,allow_margin_update=True)
    assert resumed.account.cash==142000 and resumed._bar_count==81
    assert resumed.account.margin_per_contract==(28900 if pending_order else 35050)
    assert resumed._pending_initial_margin==(35050 if pending_order else None)
    assert len(resumed.broker.pending_orders)==int(pending_order)
    if pending_order:
        resumed.broker.cancel_pending_orders()
        resumed._apply_pending_initial_margin()
    save(resumed)
    matched=PaperTradingBot(bot_id=2,risk_config=RiskConfig(initial_margin_per_contract=35050),
                            tmf_symbol='TMFJ6',tx_symbol='TXFJ6')
    assert enable(matched,tmp_path)
    assert matched.account.margin_per_contract==matched.risk.config.initial_margin_per_contract==35050
    assert matched.account.cash==142000


def test_margin_sync_does_not_authorize_other_risk_config_changes(tmp_path):
    from paper_trading.risk_engine import RiskConfig

    old=PaperTradingBot(bot_id=2,tmf_symbol='TMFJ6',tx_symbol='TXFJ6')
    enable(old,tmp_path)
    save(old)
    changed=PaperTradingBot(bot_id=2,risk_config=RiskConfig(initial_margin_per_contract=35050,starting_equity=180000),
                            tmf_symbol='TMFJ6',tx_symbol='TXFJ6')
    with pytest.raises(ValueError,match='設定不符'):
        enable(changed,tmp_path,allow_margin_update=True)


def test_untrusted_class_cannot_be_constructed():
    with pytest.raises(KeyError):decode({'id':0,'type':'os.system','items':{}})


def test_restore_with_offline_gap_does_not_fabricate_pending_fill(tmp_path):
    bot=PaperTradingBot(bot_id=5,tmf_symbol='TMFJ6');enable(bot,tmp_path);bot.start()
    bot.broker.create_market_order('TMFJ6',OrderSide.BUY,1)
    bot._last_processed_minute={'TMFJ6':'2026-10-15 09:00'}
    save(bot)
    new=PaperTradingBot(bot_id=5,tmf_symbol='TMFJ6');enable(new,tmp_path);new.start()
    new.process_candle('TMFJ6',{'date':'2026-10-15T09:05:00+08:00','open':20000,'high':20010,'low':19990,'close':20000,'volume':10})
    assert new.status.value=='error' and new.broker.all_fills==[]
    assert len(new.broker.pending_orders)==1


def test_resumed_tick_prefix_is_not_a_complete_fill_bar(tmp_path):
    from zoneinfo import ZoneInfo
    bot=PaperTradingBot(bot_id=6,tmf_symbol='TMFJ6');enable(bot,tmp_path);bot.start()
    bot.broker.create_market_order('TMFJ6',OrderSide.BUY,1)
    bot._last_processed_minute={'TMFJ6':'2026-10-15 09:00'};save(bot)
    new=PaperTradingBot(bot_id=6,tmf_symbol='TMFJ6');enable(new,tmp_path);new.start()
    for minute,second in [(1,30),(2,0),(3,0)]:
        stamp=datetime(2026,10,15,9,minute,second,tzinfo=ZoneInfo('Asia/Taipei'))
        new._on_ws_message({'event':'data','channel':'trades','data':{'symbol':'TMFJ6','price':20000,'volume':1,'time':int(stamp.timestamp()*1_000_000)}})
    assert not new.broker.all_fills and new.status.value=='error'
