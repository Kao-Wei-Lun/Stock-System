from contextlib import asynccontextmanager
from datetime import datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import etf_status_notices
from reconcile_etf_notices import reconcile
from stock_minute_dataset import digest
from stock_minute_ingestion import jobs_for


@pytest.fixture
def held(monkeypatch):
    day, ticker = '2026-12-03', '0053.TW'
    manifest = dict(date=day, version='v1', available_at=day+'T17:00:00+08:00',
                    members=[dict(ticker=ticker, instrument_type='etf')],
                    dated_eligibility=dict(exclusions=[], exclusion_counts={}, status_excluded_tickers=[]))
    job = jobs_for([ticker], day, day, universe_id=digest(manifest))[0]
    job['last_result'] = dict(state='blocked', reason_code='not_found_unknown', http_status=404)
    event = dict(ticker=ticker, kind='suspended', effective_from=datetime(2026,12,2),
                 effective_to=datetime(2026,12,8), source='twse_etf_split',
                 source_url='https://www.twse.com.tw/', evidence={'code':'0053'})
    monkeypatch.setattr(etf_status_notices, 'fetch_notice', lambda _: event)
    row = dict(ticker=ticker, state='blocked', lease_owner=None, lease_expires_at=None, payload_json=job)
    saved = {}

    @asynccontextmanager
    async def transaction():
        yield

    async def persist(table, value, **kwargs):
        saved[table] = value
        return digest(value)

    repo = SimpleNamespace(
        _fetchone=AsyncMock(side_effect=lambda sql, p: None if 'ohlcv' in sql else row),
        _execute=AsyncMock(return_value=1), transaction=transaction,
        list_minute_manifests=AsyncMock(return_value=[manifest]),
        read_minute_observations=AsyncMock(return_value=[]),
        save_minute_manifest=persist,
        get_minute_manifest=AsyncMock(side_effect=lambda table, key: saved[table]),
    )
    return repo, job, row, event, manifest, saved


@pytest.mark.anyio
async def test_etf_evidence_appends_new_version_and_preserves_original_404(held):
    repo, job, row, event, prior, saved = held
    key = job['job_key']
    assert not (await reconcile(repo, key))['applied']
    assert not saved and not repo._execute.await_count
    assert (await reconcile(repo, key, apply=True))['applied']
    assert saved['minute_quality_daily']['counts'] == {'not_applicable': 265}
    revision = saved['minute_universe_manifests']
    assert revision['revises'] == digest(prior) == job['universe_id']
    assert revision['available_at'] > prior['available_at']
    assert prior['dated_eligibility']['exclusions'] == []
    assert revision['members'] == prior['members']
    updated = json.loads(repo._execute.await_args.args[1][0])
    assert updated['reconciliation_log'][0]['prior_result']['http_status'] == 404
    assert updated['last_result']['quality'] == 'not_applicable'
    row['state'] = 'succeeded'
    with pytest.raises(ValueError):
        await reconcile(repo, key, apply=True)
    assert repo._execute.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize('problem', ['price', 'observed', 'wrong_day', 'wrong_ticker', 'lease', 'network', 'roster'])
async def test_404_without_uncontested_official_evidence_never_changes_data(held, problem):
    repo, job, row, event, prior, saved = held
    if problem == 'price':
        repo._fetchone.side_effect = [row, row, {'volume': 1}]
    elif problem == 'observed':
        repo.read_minute_observations.return_value = [{'quality': 'valid_bar'}]
    elif problem == 'wrong_day':
        event['effective_from'] = datetime(2026,12,4)
    elif problem == 'wrong_ticker':
        event['ticker'] = '0050.TW'
    elif problem == 'lease':
        row['lease_owner'] = 'collector'
    elif problem == 'network':
        job['last_result']['http_status'] = 500
    else:
        prior['members'].clear()
    with pytest.raises(ValueError):
        await reconcile(repo, job['job_key'], apply=True)
    assert not saved and not repo._execute.await_count
