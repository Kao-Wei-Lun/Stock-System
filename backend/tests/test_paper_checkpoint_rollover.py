import hashlib
import json
from datetime import datetime

import pytest

from paper_trading.bot_runner import PaperTradingBot
from paper_trading.checkpoint import canonical, decode, enable, encode, save
from paper_trading.cost_model import OrderSide
from paper_trading.expiry import final_settlement
from paper_trading.simulation_broker import Bar
from paper_trading.strategy_engine import StrategyConfig


def bot(month='J6', kind='v2', **kwargs):
    return PaperTradingBot(bot_id=91, tx_symbol='TXF' + month, tmf_symbol='TMF' + month,
        tx_requested_symbol='TXF', tmf_requested_symbol='TMF',
        strategy_config=StrategyConfig.from_dict({'strategy_type': kind}), **kwargs)


def old_checkpoint(tmp_path, *, legacy=False, kind='v2', month='J6'):
    old = bot(month, kind)
    enable(old, tmp_path)
    for side, price in [(OrderSide.BUY, 20000), (OrderSide.SELL, 20100)]:
        old.broker.create_market_order(old.tmf_symbol, side, 1)
        for fill in old.broker.process_bar(Bar(datetime(2026, 10, 20, 9), price, price, price, price, 100, old.tmf_symbol)):
            old.account.on_fill(fill)
    old.account.daily_realized_pnl = -42
    old.account.cooldown_remaining_bars = 9
    old.risk.record_risk_event('test', {})
    old._current_date = '2026-10-21'
    old._current_session_key = 'old-session'
    old._last_processed_minute = {old.tmf_symbol: '2026-10-20 09:00'}
    old._last_processed_tx_minute = {old.tx_symbol: '2026-10-20 09:00'}
    old._warmup_bar_count = 420
    old._bar_count = 17
    save(old)
    path = tmp_path / '91.json'
    if legacy:
        data = json.loads(path.read_bytes())['data']
        data['version'] = 1
        data.pop('contracts'); data.pop('rollover')
        path.write_bytes(canonical({'data': data, 'sha256': hashlib.sha256(canonical(data)).hexdigest()}))
    return old, path


def bars(symbol):
    return [{'date': '2026-10-21T15:00:00+08:00', 'ticker': symbol,
             'open': 20100, 'high': 20110, 'low': 20090, 'close': 20100, 'volume': 10}]


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('kind', ['v2', 'tmf_kd_macd_ma_v14', 'tmf_regime_pullback_v1', 'tmf_auto_kd_psar_5m'])
def test_rollover_keeps_financial_graph_and_warms_only_new_strategy(tmp_path, legacy, kind):
    old, path = old_checkpoint(tmp_path, legacy=legacy, kind=kind)
    raw = path.read_bytes()
    financial = encode([old.account, old.broker, old.risk])
    new = bot('K6', kind)
    fresh_strategy = new.strategy
    assert enable(new, tmp_path)
    assert new.strategy is fresh_strategy
    assert encode([new.account, new.broker, new.risk]) == financial
    assert new._warmup_bar_count == 0 and new._last_processed_minute == {}
    assert path.read_bytes() == raw
    assert (tmp_path / new._checkpoint_rollover['backup']).read_bytes() == raw
    with pytest.raises(ValueError): new.start()
    with pytest.raises(ValueError): save(new)
    assert new.warm_up(bars('TXFK6'), bars('TMFK6')) == 1
    assert encode([new.account, new.broker, new.risk]) == financial
    assert new._current_date == '2026-10-21' and new._bar_count == 17
    new.start()
    saved = json.loads(path.read_bytes())['data']
    assert saved['version'] == 2 and saved['contracts'] == {'tx': 'TXFK6', 'tmf': 'TMFK6'}
    resumed = bot('K6', kind)
    assert enable(resumed, tmp_path)
    assert not resumed._checkpoint_rollover_pending
    assert resumed._checkpoint_rollover == new._checkpoint_rollover
    assert encode([resumed.account, resumed.broker, resumed.risk]) == financial
    assert resumed.warm_up([], []) == 1


@pytest.mark.parametrize('exposure', ['position', 'order'])
def test_rollover_refuses_exposure_without_changing_source(tmp_path, exposure):
    old, path = old_checkpoint(tmp_path)
    old.broker.create_market_order(old.tmf_symbol, OrderSide.BUY, 1)
    if exposure == 'position':
        for fill in old.broker.process_bar(Bar(datetime(2026, 10, 21, 9), 20000, 20000, 20000, 20000, 100, old.tmf_symbol)):
            old.account.on_fill(fill)
    save(old); raw = path.read_bytes()
    with pytest.raises(ValueError, match='持倉或待成交'):
        enable(bot('K6'), tmp_path)
    assert path.read_bytes() == raw and not list(tmp_path.glob('*.rollover-*'))


@pytest.mark.parametrize('change', ['config', 'backward', 'fixed', 'product', 'corrupt', 'ambiguous'])
def test_rollover_rejects_unproven_migration(tmp_path, change):
    old, path = old_checkpoint(tmp_path, legacy=change == 'ambiguous')
    new = bot('K6')
    if change == 'config': new.risk_config.starting_equity += 1000
    if change == 'backward': new = bot('I6')
    if change == 'fixed': new.tmf_requested_symbol = 'TMFK6'
    if change == 'product': new.tmf_symbol = 'MXFK6'
    if change == 'corrupt':
        envelope = json.loads(path.read_bytes()); envelope['sha256'] = 'invalid'
        path.write_bytes(canonical(envelope))
    if change == 'ambiguous':
        old._last_processed_tx_minute = {}; save(old)
        envelope = json.loads(path.read_bytes()); data = envelope['data']
        data['version'] = 1; data.pop('contracts')
        envelope['sha256'] = hashlib.sha256(canonical(data)).hexdigest()
        path.write_bytes(canonical(envelope))
    raw = path.read_bytes()
    with pytest.raises(ValueError): enable(new, tmp_path)
    assert path.read_bytes() == raw


@pytest.mark.parametrize('before,after', [('L6', 'A7'), ('L9', 'A0')])
def test_forward_rollover_across_year_boundary(tmp_path, before, after):
    old_checkpoint(tmp_path, month=before)
    new = bot(after)
    assert enable(new, tmp_path) and new._checkpoint_rollover_pending


def test_missing_new_contract_bars_preserve_old_checkpoint(tmp_path):
    _, path = old_checkpoint(tmp_path)
    raw = path.read_bytes(); new = bot('K6'); enable(new, tmp_path)
    with pytest.raises(ValueError, match='K 線'): new.warm_up([], bars('TMFK6'))
    with pytest.raises(ValueError): new.start()
    assert path.read_bytes() == raw


SETTLEMENT_CSV = ('到期日,商品代號,商品名稱,契約月份,最後結算價\n'
                  '20261021,TX/MTX/TMF,臺股期貨,202610,20500\n'
                  '20261028,TX/MTX/TMF,臺股期貨,202610W4,21100\n')


@pytest.mark.parametrize('side', [OrderSide.BUY, OrderSide.SELL])
def test_expiry_settlement_is_committed_once_only_after_new_contract_warmup(tmp_path, monkeypatch, side):
    old, path = old_checkpoint(tmp_path)
    old.broker.create_market_order(old.tmf_symbol, side, 1)
    for fill in old.broker.process_bar(Bar(datetime(2026, 10, 21, 9), 20000, 20000, 20000, 20000, 100, old.tmf_symbol)):
        old.account.on_fill(fill)
    pending = old.broker.create_market_order(old.tmf_symbol, side, 1)
    pending.created_at = datetime(2026, 10, 21, 10)
    save(old)
    raw = path.read_bytes()
    now = datetime.fromisoformat('2026-10-21T16:00:00+08:00')
    lookups = []

    def lookup(symbol):
        lookups.append(symbol)
        return final_settlement(SETTLEMENT_CSV, symbol, now=now)

    new = bot('K6')
    assert enable(new, tmp_path, settlement_lookup=lookup)
    assert path.read_bytes() == raw
    assert new.account.position is None and not new.broker.pending_orders
    assert new.broker.all_orders[-1].status.value == 'cancelled'
    fill = new.broker.all_fills[-1]
    assert fill.fill_price == 20500 and fill.slippage_ticks == 0
    assert fill.fill_reason.value == 'contract_expiry_settlement'
    sign = 1 if side == OrderSide.BUY else -1
    assert new.account.cash == pytest.approx(old.account.cash +
        sign * (20500 - old.account.position.avg_entry_price) * old.product.point_value - fill.fee_amount)
    assert new.warm_up(bars('TXFK6'), bars('TMFK6')) == 1
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError('disk write failed')
        patch.setattr('paper_trading.checkpoint.save', fail)
        with pytest.raises(OSError): new.start()
        assert new.status.value != 'running' and path.read_bytes() == raw
    new.start()

    resumed = bot('K6')
    assert enable(resumed, tmp_path, settlement_lookup=lookup)
    assert lookups == ['TMFJ6']
    assert resumed.account.cash == new.account.cash
    assert [row.fill_id for row in resumed.broker.all_fills].count(fill.fill_id) == 1


def test_settlement_rejects_wrong_month_duplicates_and_same_day_before_publication():
    before = datetime.fromisoformat('2026-10-21T14:29:59+08:00')
    after = datetime.fromisoformat('2026-10-21T15:00:00+08:00')
    with pytest.raises(ValueError): final_settlement(SETTLEMENT_CSV, 'TMFJ6', now=before)
    with pytest.raises(ValueError): final_settlement(SETTLEMENT_CSV, 'TMFK6', now=after)
    with pytest.raises(ValueError):
        final_settlement(SETTLEMENT_CSV + SETTLEMENT_CSV.splitlines()[1], 'TMFJ6', now=after)
