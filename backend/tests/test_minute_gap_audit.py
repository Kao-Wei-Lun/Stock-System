from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import json
import gzip
import pytest
from stock_bar_time import TZ
from stock_minute_gap_audit import audit, compare, source_index, stream_evidence
from stock_minute_dataset import digest
from test_minute_evidence import CONTRACT


DAY='2026-10-29'
def stamp(m):return f'{DAY}T09:{m:02}:00+08:00'
def row(m,v=1):return {'date':stamp(m),'open':100,'high':101,'low':99,'close':100,'volume':v}
def payload(frame,rows):return {'symbol':'2330','market':'TSE','timeframe':str(frame),'data':rows}


def test_matching_aggregate_is_not_no_trade_and_local_missing_is_repairable():
    one=source_index(payload(1,[row(0),row(1),row(3),row(4)]),'2330.TW',DAY,1,'start')
    five=source_index(payload(5,[row(0,4)]),'2330.TW',DAY,5,'start')
    q={'minutes':[{'start':stamp(2),'status':'missing'},{'start':stamp(1),'status':'missing'},{'start':stamp(3),'status':'conflict'}]}
    found=compare(q,one,five)
    assert found['counts']=={'source_absent_aggregate_consistent':1,'local_evidence_missing':1,'local_conflict':1}
    assert q['minutes'][0]['status']=='missing'
    assert found['issues'][0]['one_minute_volume']==4
    assert 'verified_no_trade' not in str(found)


def test_mismatch_and_missing_archives_are_distinct():
    one=source_index(payload(1,[row(0)]),'2330.TW',DAY,1,'start')
    five=source_index(payload(5,[row(0,99)]),'2330.TW',DAY,5,'start')
    q={'minutes':[{'start':stamp(2),'status':'missing'}]}
    assert compare(q,one,five)['counts']=={'source_aggregation_mismatch':1}
    assert compare(q,one,None)['counts']=={'source_absent_unconfirmed':1}
    assert compare(q,None,five)['counts']=={'source_not_archived':1}


def test_end_label_and_outside_scope():
    one=source_index(payload(1,[row(1),row(2),row(4),row(5)]),'2330.TW',DAY,1,'end')
    five=source_index(payload(5,[row(5,4)]),'2330.TW',DAY,5,'end')
    q={'minutes':[{'start':stamp(2),'status':'missing'},{'start':stamp(5),'status':'not_applicable'}]}
    assert compare(q,one,five)['counts']=={'source_absent_aggregate_consistent':1}


@pytest.mark.parametrize('p,frame,reason',[
    (payload(1,[row(0),row(0)]),1,'duplicate_source_timestamp'),
    (payload(5,[row(1)]),5,'source_grid_mismatch'),
    (payload(5,[row(0,float('nan'))]),5,'無效'),
    ({**payload(1,[row(0)]),'symbol':'2317'},1,'source_contract_mismatch'),
])
def test_invalid_source_never_explains_gaps(p,frame,reason):
    with pytest.raises(ValueError,match=reason):source_index(p,'2330.TW',DAY,frame,'start')


@pytest.mark.anyio
async def test_audit_is_local_only_with_provenance_and_no_quality_mutation(tmp_path,monkeypatch):
    import stock_minute_repair
    q={'status':'partial','counts':{'missing':1},'range':{'start':stamp(0),'end':stamp(5)},'dataset_revision':'test',
       'minutes':[{'start':stamp(2),'status':'missing'}]}
    monkeypatch.setattr(stock_minute_repair,'quality',AsyncMock(return_value=q))
    for frame,p in [(1,payload(1,[row(0),row(1),row(3),row(4)])),(5,payload(5,[row(0,4)]))]:
        path=tmp_path/'minute_source_requests'/(digest(['2330.TW',DAY,str(frame)])+'.json')
        path.parent.mkdir(exist_ok=True);path.write_text(json.dumps({'payload':p,'payload_hash':digest(p)}))
    provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock())
    s=SimpleNamespace(folder=tmp_path,contract_for=lambda _:CONTRACT,provider=provider)
    before={str(p):p.read_bytes() for p in tmp_path.rglob('*.json')}
    result=await audit(s,'2330.TW',DAY,now=datetime(2026,10,30,10,tzinfo=TZ))
    assert result['requests']==0 and result['local_quality']=='partial'
    assert result['counts']=={'source_absent_aggregate_consistent':1}
    assert result['sources']['1']['payload_hash'] and result['mode']=='retrospective_source_diagnosis'
    assert before=={str(p):p.read_bytes() for p in tmp_path.rglob('*.json')}
    provider.fetch_stock_historical_candles.assert_not_awaited()
    assert q['counts']=={'missing':1}


def test_read_only_source_gaps_route(client,monkeypatch):
    import stock_minute_gap_audit
    method=AsyncMock(return_value={'requests':0,'status':'checked'})
    monkeypatch.setattr(stock_minute_gap_audit,'audit',method)
    r=client.get('/api/market-data/minutes/source-gaps?ticker=2330.TW&date=2026-10-29')
    assert r.status_code==200 and r.json()['requests']==0
    assert method.call_args.args[1:]==('2330.TW','2026-10-29')


def test_stream_evidence_requires_same_segment_and_flags_conflicting_trade(tmp_path):
    path = tmp_path/'flow_stream_events'/DAY/f'{DAY}T09.jsonl.gz'
    path.parent.mkdir(parents=True)
    base = dict(ticker='2330.TW', market='TSE', source='fubon_neo',
                scope='regular_lot_excludes_block', is_trial=False, volume_unit='lot_1000', volume=22, amount=100)
    entries = [('01:59', 'first', 'aggregates'), ('03:01', 'first', 'aggregates'),
               ('03:59', 'first', 'aggregates'), ('05:01', 'second', 'aggregates'),
               ('05:59', 'second', 'aggregates'), ('06:30', 'second', 'trades'), ('07:01', 'second', 'aggregates')]
    with gzip.open(path, 'wt', encoding='utf8') as out:
        for clock, segment, channel in entries:
            stamp_at = f'{DAY}T09:{clock}+08:00'
            out.write(json.dumps(dict(base, segment=segment, channel=channel, event_time=stamp_at,
                received_at=stamp_at, price=100, size=1))+'\n')
    issues = [{'start':stamp(m), 'local_status':'missing'} for m in (2,4,6)]
    result = stream_evidence(tmp_path, '2330.TW', DAY, issues)
    assert result['counts']=={'flat_cumulative_candidate':1,'conflicting_stream_evidence':1}
    assert result['unresolved_minutes']==1
    assert result['items'][0]['cumulative_observations'][0]['file']==path.name
