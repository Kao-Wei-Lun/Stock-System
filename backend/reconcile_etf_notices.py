"""Reassess a held ETF minute job using a published exchange notice only."""
import argparse
import asyncio
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re

from database import db
from minute_archive import MinuteArchive
from minute_eligibility import assess_session
from repositories.stock_minutes import unpack, sqltime
from stock_bar_time import TZ
from stock_minute_dataset import digest, encoded
from stock_minute_ingestion import jobs_for
from trading_status import classify_exclusions


def _validate_job(row, key, now):
    if not row or row['state'] != 'blocked' or row['lease_owner'] or row['lease_expires_at']:
        raise ValueError('not_an_unowned_blocked_job')
    job = unpack(row)
    ticker, day = job['ticker'], job['date']
    last = job.get('last_result') or {}
    if (row['ticker'] != ticker or job.get('job_key') != key or job.get('interval') != '1m'
            or job.get('purpose') not in ('archive', 'history') or not job.get('universe_id')
            or last.get('reason_code') != 'not_found_unknown' or last.get('http_status') != 404
            or last.get('state') != 'blocked' or date.fromisoformat(day) >= now.date()):
        raise ValueError('ineligible_job')
    expected = jobs_for([ticker], day, day, purpose=job['purpose'])
    if not expected or expected[0]['job_key'] != key:
        raise ValueError('invalid_job_identity')
    return job


def _revision(job, manifest, event, now):
    ticker, day = job['ticker'], job['date']
    if manifest.get('date') != day or digest(manifest) != job['universe_id']:
        raise ValueError('roster_changed')
    members = [r for r in manifest['members'] if r['ticker'] == ticker]
    if len(members) != 1 or members[0].get('instrument_type') != 'etf':
        raise ValueError('unverified_etf')
    if (event['ticker'] != ticker or event['kind'] not in ('suspended', 'delisted')
            or not event.get('source_url') or not event.get('evidence')):
        raise ValueError('notice_mismatch')
    excluded, _ = classify_exclusions([ticker], [event], day)
    if ticker not in excluded:
        raise ValueError('notice_outside_session')
    prior = manifest['dated_eligibility']
    if any(r['ticker'] == ticker for k in ('exclusions', 'status_conflicts') for r in prior.get(k, [])):
        raise ValueError('existing_eligibility_evidence')
    # Append a new dated version. Original roster, publication time and all
    # previous research cutoffs stay reproducible under their original keys.
    counts = dict(prior['exclusion_counts'])
    counts[event['kind']] = counts.get(event['kind'], 0) + 1
    tickers = sorted([*prior['status_excluded_tickers'], ticker])
    eligibility = {**prior, 'exclusion_counts': counts, 'status_excluded_tickers': tickers,
                   'status_excluded_count': len(tickers),
                   'exclusions': [*prior['exclusions'], excluded[ticker]]}
    revision = {**manifest, 'available_at': now.isoformat(), 'revises': job['universe_id'],
                'dated_eligibility': eligibility}
    quality = assess_session(ticker, day, [], cutoff=now.isoformat(), session_status='open', universe=revision)
    if quality['status'] != 'not_applicable' or quality['counts'] != {'not_applicable': 265}:
        raise ValueError('incomplete_notice')
    quality.update(universe_id=digest(revision), event_key=event['event_key'])
    return revision, quality


async def reconcile(repository, key, *, apply=False):
    from etf_status_notices import fetch_notice

    if not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('invalid_job_identity')
    sql = 'SELECT * FROM minute_ingestion_jobs WHERE job_key=%s'
    initial = _validate_job(await repository._fetchone(sql, (key,)), key, datetime.now(TZ))
    # Fetch outside the transaction. Only the fixed exchange sources in
    # fetch_notice may supply dates, never a 404 or a user-entered date.
    ticker, day = initial['ticker'], initial['date']
    event = await asyncio.to_thread(fetch_notice, ticker)
    identity = f"{event['source']}|{ticker}|{event['kind']}|{event['effective_from']}"
    event_key = hashlib.sha256(identity.encode()).hexdigest()
    event = {**event, 'event_key': event_key, 'verified': True}
    async with repository.transaction():
        now = datetime.now(TZ)
        job = _validate_job(await repository._fetchone(sql + ' FOR UPDATE', (key,)), key, now)
        if job != initial:
            raise ValueError('job_changed')
        manifests = await repository.list_minute_manifests('minute_universe_manifests', day, limit=1)
        if not manifests:
            raise ValueError('missing_roster')
        revision, quality = _revision(job, manifests[0], event, now)
        after = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        existing = await repository._fetchone(
            'SELECT 1 FROM ohlcv WHERE ticker=%s AND date>=%s AND date<%s LIMIT 1', (ticker, day, after))
        if existing or await repository.read_minute_observations(
                ticker, day + 'T00:00:00+08:00', after + 'T00:00:00+08:00', limit=1):
            raise ValueError('conflicting_price_evidence')
        result = {'ticker': ticker, 'date': day, 'reason': event['kind'], 'applied': apply,
                  'quality': quality['status'], 'event_key': event_key, 'source_url': event['source_url']}
        if not apply:
            return result
        # Plain insertion prevents silently replacing another official event.
        await repository._execute('''INSERT INTO tw_security_events
            (event_key,ticker,kind,effective_from,effective_to,source,source_url,verified,evidence_json)
            VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s)''',
            (event_key, ticker, event['kind'], event['effective_from'], event['effective_to'],
             event['source'], event['source_url'], encoded(event['evidence'])))
        new_id = await repository.save_minute_manifest('minute_universe_manifests', revision, day=day,
                                                       version=revision['version'])
        quality_id = await repository.save_minute_manifest('minute_quality_daily', quality, day=day,
                                                           ticker=ticker, version=quality['version'])
        if new_id != quality['universe_id'] or quality_id != digest(quality):
            raise ValueError('invalid_evidence_identity')
        for table, identity in (('minute_universe_manifests', new_id), ('minute_quality_daily', quality_id)):
            saved = await repository.get_minute_manifest(table, identity)
            if not saved or digest(saved) != identity:
                raise ValueError('evidence_not_persisted')
        job.setdefault('reconciliation_log', []).append(
            {'at': now.isoformat(), 'prior_result': job['last_result'], 'event_key': event_key})
        job['last_result'] = {'state': 'succeeded', 'reason_code': 'not_applicable',
                              'quality': quality['status'], 'counts': quality['counts'],
                              'universe_id': new_id, 'quality_id': quality_id, 'event_key': event_key}
        changed = await repository._execute("""UPDATE minute_ingestion_jobs SET payload_json=%s,
            state='succeeded',updated_at=%s,next_retry_at=NULL WHERE job_key=%s AND state='blocked'
            AND lease_owner IS NULL""", (encoded(job), sqltime(now), key))
        if changed != 1:
            raise ValueError('job_changed')
        return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job-key', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    db.minute_archive = MinuteArchive(Path(__file__).resolve().parents[1] / 'log' / 'minute_evidence')
    await db.connect()
    try:
        print(json.dumps(await reconcile(db, args.job_key, apply=args.apply), ensure_ascii=False))
    finally:
        await db.close()


if __name__ == '__main__':
    asyncio.run(main())
