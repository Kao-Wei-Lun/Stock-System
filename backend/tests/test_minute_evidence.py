from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json
import pytest
from stock_minute_dataset import observations, select_observations, dataset_manifest, TZ
from repositories.stock_minutes import StockMinutesMixin
from database.minute_schema import TABLES, plan

CONTRACT={'instrument_type':'stock','volume_unit':'lots','timestamp_label':'start','verified':True,'evidence_ref':'fixture:source-v1'}


def evidence(volume=2):
    p={'symbol':'2330','market':'TSE','timeframe':'1','data':[{'date':'2026-10-27T09:00:00+08:00','open':100,'high':101,'low':99,'close':100,'volume':volume}]}
    return observations(p,'2330.TW',received_at='2026-10-27T09:02:00+08:00',contract=CONTRACT)[0]


def published(r, at='2026-10-27T09:03:00+08:00'):
    return {**r,'available_at':at,'persisted_at':at,'availability_status':'known'}


def test_future_publication_and_conflicts_never_leak_into_old_dataset():
    a=published(evidence());b=published(evidence(3),'2026-10-27T10:00:00+08:00')
    args={'cutoff':'2026-10-27T09:05:00+08:00','mode':'as_observed'}
    assert select_observations([a,b],**args)[0]['quality']=='valid_bar'
    assert select_observations([a,b],cutoff='2026-10-27T10:01:00+08:00',mode='as_observed')[0]['quality']=='conflict'
    assert select_observations([evidence()],**args)==[]
    assert dataset_manifest([a],universe_id='u',quality_version='v1',**args)['dataset_id']==dataset_manifest([a,b],universe_id='u',quality_version='v1',**args)['dataset_id']


def test_units_provisional_and_legacy_availability():
    row=evidence();assert row['raw_volume']==2 and row['volume_shares']==2000
    old={**published(row),'availability_status':'legacy_unknown'}
    assert select_observations([old],cutoff='2026-10-27T10:00:00+08:00',mode='as_observed')==[]
    assert select_observations([old],cutoff='2026-10-27T10:00:00+08:00',mode='research_reconstructed')
    with pytest.raises(ValueError):select_observations([old],cutoff='2026-10-27T10:00:00',mode='as_observed')


@pytest.mark.anyio
async def test_atomic_projection_then_publish_after_commit_and_no_overwrite():
    events=[]
    class Store(StockMinutesMixin):
        @asynccontextmanager
        async def transaction(self):
            events.append('begin');yield;events.append('commit')
        async def _execute(self,sql,params):events.append((sql,params))
    await Store().save_minute_observations([evidence()])
    assert events[3]=='commit' and events[4]=='begin'
    assert 'INSERT IGNORE INTO ohlcv' in events[2][0]
    assert 'available_at IS NULL' in events[5][0]
    assert json.loads(events[5][1][1])['availability_status']=='known'


def test_additive_migration_is_idempotent_and_does_not_touch_legacy():
    assert len(plan(SimpleNamespace(tables=set())))==5
    assert plan(SimpleNamespace(tables=set(TABLES)))==[]
    assert all('ALTER TABLE' not in s for s in TABLES.values())


@pytest.mark.anyio
async def test_failed_durable_commit_never_publishes():
    events=[]
    class Store(StockMinutesMixin):
        @asynccontextmanager
        async def transaction(self):
            yield
            raise OSError('fixture storage failure')
        async def _execute(self,sql,params):events.append(sql)
    with pytest.raises(OSError): await Store().save_minute_observations([evidence()])
    assert not any('UPDATE minute_bar_observations' in sql for sql in events)
