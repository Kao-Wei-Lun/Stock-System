from datetime import datetime, timedelta
import asyncio
import gzip
import json
import pytest
from flow_stream import StockFlowStream, unit_evidence, trade_side
from opportunity_tracking import TZ

START=datetime(2026,10,16,9,tzinfo=TZ)


def message(seconds, channel='trades', **kwargs):
    stamp=START+timedelta(seconds=seconds)
    data={'symbol':'2330','market':'TSE','price':10,'bid':9.9,'ask':10,'size':1,'volume':100+seconds,
          'serial':seconds,'time':int(stamp.timestamp()*1000000),'isContinuous':True,**kwargs}
    if channel=='aggregates':
        data.update(lastUpdated=data['time'],avgPrice=10,closePrice=10,
                    total={'tradeVolume':100+seconds*10,'tradeValue':(100+seconds*10)*10000,
                           'tradeVolumeAtBid':40+seconds*4,'tradeVolumeAtAsk':50+seconds*5})
    return {'market_type':'stock','event':'data','channel':channel,'account_id':1,'stream_session':'epoch1','data':data}


def stream(tmp_path):
    result=StockFlowStream(tmp_path);result.desired=frozenset(['2330.TW']);return result


@pytest.mark.anyio
async def test_latest_snapshot_write_failure_keeps_stream_consumer_alive(tmp_path, monkeypatch):
    consumer = StockFlowStream(tmp_path)
    first = asyncio.Event()

    async def failed_write(lane, function, *args):
        assert lane == 'flow-stream'
        first.set()
        raise OSError('temporary Windows file lock')

    monkeypatch.setattr('flow_stream.run_io', failed_write)
    task = asyncio.create_task(consumer.run())
    try:
        await asyncio.wait_for(first.wait(), 2)
        assert not task.done()
        assert consumer._health['publication_error'] == 'OSError'
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_aggregate_delta_unit_reconciliation_and_unknown_volume(tmp_path):
    s=stream(tmp_path)
    for second in range(61):s.process(message(second,'aggregates'),START+timedelta(seconds=second))
    result=s.view(START+timedelta(seconds=60))['items'][0]
    assert result['unit_evidence']['factor']==1000
    w=result['windows']['1']
    assert w['volume']==600 and w['at_bid']==240 and w['at_ask']==300 and w['unclassified_volume']==60
    assert w['classified_pct']==90 and w['amount']==6000000
    assert 'estimated_net_amount' not in w


def test_trade_reconciliation_duplicates_trial_and_ambiguous_side(tmp_path):
    s=stream(tmp_path)
    for second in range(61):s.process(message(second),START+timedelta(seconds=second))
    # Unit proof is independently obtained; no assumption that size means shares.
    s.states['2330.TW']['unit']=unit_evidence(message(60,'aggregates')['data'])
    s.process(message(60),START+timedelta(seconds=60))
    result=s.view(START+timedelta(seconds=60))['items'][0]['windows']['1']
    assert result['status']=='available' and result['estimated_net_amount']==600000
    assert s.counters['duplicates']==1
    assert trade_side(message(0,bid=10,ask=10)['data'])=='unknown'
    assert trade_side(message(0,isTrial=True)['data'])=='unknown'
    assert trade_side(message(0,isContinuous=False)['data'])=='unknown'
    assert trade_side(message(0,price=9.95)['data'])=='unknown'
    s.process(message(61,isTrial=True),START+timedelta(seconds=61))
    assert s.counters['trial_excluded']==1
    s._archive(s.pending)
    records=[json.loads(line) for line in gzip.open(next((tmp_path/'flow_stream_events').rglob('*.gz')),'rt',encoding='utf8')]
    assert len(records)==61 and len({r['serial'] for r in records})==61


def test_missing_trade_reconnect_and_conflicting_duplicate_do_not_show_flow(tmp_path):
    s=stream(tmp_path)
    for second in range(61):
        if second!=30:s.process(message(second),START+timedelta(seconds=second))
    assert s.view(START+timedelta(seconds=60))['items'][0]['windows']['1']['status']=='gap'
    restart=message(61);restart['stream_session']='epoch2'
    s.process(restart,START+timedelta(seconds=61))
    assert s.view(START+timedelta(seconds=61))['items'][0]['windows']['1']['status']=='warming_up'
    restart['data']['size']=5;s.process(restart,START+timedelta(seconds=61))
    assert s.counters['duplicate_conflict']==1 and not s.states['2330.TW']['trades']


def test_unknown_unit_and_source_inconsistency_stay_unknown(tmp_path):
    assert unit_evidence({'total':{'tradeValue':12345,'tradeVolume':1},'avgPrice':10}) is None
    s=stream(tmp_path)
    for second in range(61):s.process(message(second),START+timedelta(seconds=second))
    w=s.view(START+timedelta(seconds=60))['items'][0]['windows']['1']
    assert w['estimated_net_amount'] is None and not w['unit_verified']


def test_no_trade_requires_explicit_same_counter_observations(tmp_path):
    s=stream(tmp_path)
    for second in range(121):
        m=message(second,'aggregates');m['data']['total']=message(0,'aggregates')['data']['total']
        s.process(m,START+timedelta(seconds=second))
    proof=s.no_trade('2330.TW',START+timedelta(seconds=120))
    assert proof and proof[-1]['start']=='2026-10-16T09:01:00+08:00'
    assert proof[-1]['end']=='2026-10-16T09:02:00+08:00'
    s._drop_generation+=1
    assert s.no_trade('2330.TW',START+timedelta(seconds=120))==[]


def test_queue_capacity_and_immediate_drop_visibility(tmp_path):
    s=StockFlowStream(tmp_path,capacity=1);s.desired=frozenset(['2330.TW'])
    s.enqueue(message(0));s.enqueue(message(1))
    assert s.queue.qsize()==1 and s.counters['dropped']==1
    s.process(message(0),START)
    assert s.view(START)['items'][0]['windows']['1']['status']=='gap'


def test_interleaved_unassigned_books_do_not_destroy_a_pressure_window(tmp_path):
    from types import SimpleNamespace
    pool = SimpleNamespace(
        matches_stock_assignment=lambda ticker, account, channel: account == 1 and channel in ('aggregates', 'books'),
        get_source_assignment_status=lambda _: {},
    )
    consumer = StockFlowStream(tmp_path, pool=pool)
    consumer.desired = frozenset(['2330.TW'])
    for second in (0, 60, 300):
        at = START + timedelta(seconds=second)
        consumer.enqueue(message(second, 'aggregates'))
        consumer.enqueue({**message(second, 'books'), 'account_id': 2})
        assert consumer.queue.qsize() == 1
        payload, _, generation = consumer.queue.get_nowait()
        consumer.process(payload, at, generation)
    assert consumer.counters['other_assignment'] == 3
    snapshot = consumer.view(at)
    consumer._record_pressure_health(snapshot)
    assert consumer._health['pressure']['available'] == {'1': 0, '5': 1}
    assert consumer._health['pressure']['empty_since'] == {'1': at.isoformat()}


def test_future_event_has_a_separate_clock_diagnostic_and_cannot_start_a_window(tmp_path):
    consumer = stream(tmp_path)
    consumer.process(message(10), START)
    consumer.process(message(0, time=None), START)
    assert consumer.counters['invalid_time'] == 2
    assert consumer.counters['future_event'] == consumer.counters['invalid_timestamp'] == 1
    assert consumer._health['last_future_event']['ahead_seconds'] == 10
    assert not consumer.states


def test_busy_books_archive_every_second_and_expire(tmp_path):
    s=stream(tmp_path)
    for tenth in range(31):
        second=tenth/10
        s.process(message(second,'books',bids=[{'price':9.9,'size':2}],asks=[{'price':10,'size':1}]),START+timedelta(seconds=second))
    assert len(s.pending)==4
    assert s.view(START+timedelta(seconds=14))['items'][0]['books']['imbalance'] is None


def test_same_timestamp_executions_are_not_lost_at_window_boundary(tmp_path):
    s=stream(tmp_path)
    s.process(message(0),START)
    for second in range(1,61):
        s.process(message(second,volume=100+second*2-1,serial=second*2),START+timedelta(seconds=second))
        s.process(message(second,volume=100+second*2,serial=second*2+1),START+timedelta(seconds=second))
    assert s.view(START+timedelta(seconds=60))['items'][0]['windows']['1']['status']=='available'


def test_ranked_normal_slots_are_sticky_and_caps_stay_bounded(tmp_path):
    s=stream(tmp_path)
    watch=[{'ticker':'9999.TW'},{'ticker':'8888.TW'}]
    plans=[{'ticker':'6543.TW'}]
    liquid=[{'ticker':f'{value}.TW','instrument_type':'stock'} for value in range(1100,1140)]
    s.set_candidates(plans,watchlist=watch,liquid=liquid)
    selected,normal=s.select_subscriptions(START,100)
    assert len(selected)==20 and normal==['9999.TW','8888.TW','6543.TW','1100.TW']
    s.set_candidates([],watchlist=[{'ticker':'7777.TW'}],liquid=liquid)
    before,sticky=s.select_subscriptions(START,160)
    assert len(before)<=30 and sticky==normal
    _,rotated=s.select_subscriptions(START,710)
    assert rotated[0]=='7777.TW'


def test_only_passive_reconciled_normal_evidence_admits_exact_extra_symbol(tmp_path):
    s=stream(tmp_path)
    candidates=[{'ticker':'0050.TW','instrument_type':'etf'},{'ticker':'0056.TW','instrument_type':'etf'}]
    s.set_candidates([],liquid=candidates)
    assert not s._candidate_tickers and s._probe_tickers=={'0050.TW':'etf'}
    for second in (0,60,120):
        now=START+timedelta(seconds=second)
        s.process(message(second,'aggregates',symbol='0050'),now)
        if second<120:
            assert not s.contracts.verified
    assert s.contracts.verified['0050.TW']['observations']==2 and s.contracts.dirty
    from opportunity_queue import save_json
    save_json(s.contracts.path,s.contracts.verified)
    persisted=StockFlowStream(tmp_path).contracts
    assert persisted.supports('0050.TW','etf') and not persisted.supports('0056.TW','etf')
    assert not s.states
    s.set_candidates([],liquid=candidates)
    assert s._candidate_tickers==['0050.TW'] and s._probe_tickers=={'0056.TW':'etf'}
    assert s.select_subscriptions(START,100)[1]==['0050.TW']
