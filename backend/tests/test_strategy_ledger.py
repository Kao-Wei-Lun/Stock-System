import pytest
from strategy_ledger import PoolInput,LedgerEvent,create_pool,append_event,read_pool


def event(key,**kw):
    return LedgerEvent(request_id=key,at='2026-10-12T09:00:00+08:00',kind='trade',strategy='a',symbol='2330.TW',sector='半導體',quantity=1,price=100,**kw)


def test_one_pool_capital_contributions_fees_and_idempotence(tmp_path):
    path=tmp_path/'ledger.db';pool=create_pool(PoolInput(name='test',mode='manual_simulation',starting_cash=1000),path)
    e=event('buy',fee=1,tax=1);append_event(pool,e,path)
    assert append_event(pool,e,path)['duplicate']
    append_event(pool,LedgerEvent(request_id='mark',at=e.at,kind='mark',symbol='2330.TW',price=120),path)
    result=read_pool(pool,path)['summary']
    assert result['cash']==898 and result['equity']==1018 and result['investment_pnl']==18
    assert result['strategies']['a']['net_pnl']==18
    with pytest.raises(ValueError):append_event(pool,e.model_copy(update={'fee':2}),path)
    with pytest.raises(ValueError):append_event(pool,e.model_copy(update={'request_id':'over','strategy':'b','quantity':20}),path)
    assert len(read_pool(pool,path)['events'])==2


def test_futures_margin_not_notional_is_reserved_and_pnl_reconciles(tmp_path):
    path=tmp_path/'ledger.db';pool=create_pool(PoolInput(name='future',mode='manual_actual',starting_cash=100000),path)
    base=dict(at='2026-10-12T09:00:00+08:00',kind='trade',symbol='TMFJ6',instrument='future',sector='台股方向',multiplier=10,margin=30000)
    append_event(pool,LedgerEvent(request_id='a',strategy='trend',quantity=2,price=20000,fee=100,**base),path)
    with pytest.raises(ValueError):append_event(pool,LedgerEvent(request_id='b',strategy='range',quantity=2,price=20000,**base),path)
    append_event(pool,LedgerEvent(request_id='c',strategy='trend',quantity=-1,price=20100,fee=50,**base),path)
    s=read_pool(pool,path)['summary']
    assert s['cash']==100850 and s['equity']==101850 and s['margin_used']==30000
    assert s['strategies']['trend']['net_pnl']==s['investment_pnl']==1850
    assert s['gross_notional']==201000
    with pytest.raises(ValueError):append_event(pool,LedgerEvent(request_id='withdraw',kind='withdrawal',at=base['at'],amount=90000),path)


def test_unknown_pool_order_time_and_invalid_numbers(tmp_path):
    path=tmp_path/'ledger.db';pool=create_pool(PoolInput(name='test',mode='manual_simulation',starting_cash=1000),path)
    with pytest.raises(ValueError):append_event(999,event('x'),path)
    append_event(pool,event('a'),path)
    with pytest.raises(ValueError):append_event(pool,event('b').model_copy(update={'at':event('a').at.replace(day=11)}),path)
    for field in ('price','fee','tax','multiplier'):
        with pytest.raises(ValueError):LedgerEvent(**{**event('z').model_dump(),field:float('nan')})


def test_api_modes_remain_separate(client,monkeypatch,tmp_path):
    import strategy_ledger
    monkeypatch.setattr(strategy_ledger,'LEDGER_PATH',tmp_path/'api.db')
    a=client.post('/api/strategy-tools/pools',json={'name':'actual','mode':'manual_actual','starting_cash':500}).json()['id']
    b=client.post('/api/strategy-tools/pools',json={'name':'sim','mode':'manual_simulation','starting_cash':1000}).json()['id']
    assert client.get(f'/api/strategy-tools/pools/{a}').json()['summary']['equity']==500
    assert client.get(f'/api/strategy-tools/pools/{b}').json()['summary']['equity']==1000


def test_dividends_and_expenses_are_returns_not_external_deposits(tmp_path):
    path=tmp_path/'ledger.db';pool=create_pool(PoolInput(name='income',mode='manual_actual',starting_cash=1000),path)
    for key,kind,amount in [('div','income',100),('cost','expense',20)]:
        append_event(pool,LedgerEvent(request_id=key,at='2026-10-12T09:00:00+08:00',kind=kind,strategy='income',amount=amount),path)
    result=read_pool(pool,path)['summary']
    assert result['equity']==1080 and result['net_contributions']==1000
    assert result['investment_pnl']==result['strategies']['income']['net_pnl']==80
