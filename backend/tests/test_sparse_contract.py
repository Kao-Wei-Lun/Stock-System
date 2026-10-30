from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import json
import pytest
from stock_sparse_contract import verify_sparse
from stock_minute_capability import verify
from stock_minute_dataset import digest


def payloads(day='2026-10-27'):
    def row(minute, price, volume):
        return dict(date=f'{day}T09:{minute:02}:00+08:00',open=price,high=price,low=price,close=price,volume=volume)
    one=dict(symbol='020000',market='TSE',timeframe='1',data=[row(0,10,1),row(5,11,2),row(10,12,3)])
    five={**one,'timeframe':'5','data':deepcopy(one['data'])}
    return one,five


def test_sparse_has_unique_explanation_without_synthetic_rows():
    one,five=payloads();copy=deepcopy(one)
    result=verify_sparse(one,five)
    assert result['timestamp_label']=='start'
    assert result['comparison']['start']['matches']==3
    assert one==copy and len(one['data'])==3
    five['data'][1]['volume']+=1
    assert verify_sparse(one,five)['timestamp_label']=='unknown'


def test_ambiguous_or_duplicate_or_unassigned_never_pass():
    one,five=payloads()
    for payload in (one,five):
        for row,minute in zip(payload['data'],(5,10,15)):row['date']=f'2026-10-27T09:{minute:02}:00+08:00'
    assert verify_sparse(one,five)['timestamp_label']=='unknown'
    one,five=payloads();one['data'].append(deepcopy(one['data'][0]))
    with pytest.raises(ValueError,match='duplicate'):verify_sparse(one,five)


def test_three_dates_reuse_raw_evidence_no_network_or_early_promotion(tmp_path):
    asyncio.run(check_three_dates(tmp_path))


async def check_three_dates(tmp_path):
    folder=tmp_path/'minute_source_contracts';folder.mkdir()
    provider=SimpleNamespace(fetch_stock_historical_candles=AsyncMock())
    ingestion=SimpleNamespace(lock=asyncio.Lock(),budget=None,folder=tmp_path,provider=provider,
        contracts=lambda:{},contract_path=tmp_path/'contracts.json')
    for day in ('2026-10-27','2026-10-28','2026-10-29'):
        raw=list(payloads(day))
        (folder/(digest(['020000.TW',day])+'.json')).write_text(json.dumps({'payloads':raw,'payload_hash':digest(raw)}))
        result=await verify(ingestion,'020000.TW',day,now=datetime.fromisoformat('2026-10-30T08:00:00+08:00'),method='sparse_v1')
        assert result['verified']==(day=='2026-10-29')
        assert result['requests']==0
    provider.fetch_stock_historical_candles.assert_not_called()
    assert len(json.loads(ingestion.contract_path.read_text())['contracts']['TSE:etn']['qualified_dates'])==3
