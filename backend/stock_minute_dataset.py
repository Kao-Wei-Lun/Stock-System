"""Immutable minute evidence and explicit point-in-time dataset selection."""
from collections import defaultdict
from datetime import datetime, timedelta
import hashlib
import json
import math
from stock_bar_time import TZ, instant
from stock_minute_history import validated_minutes, MinuteDataError

VERSION = 'stock-minute-evidence-v1'
MODES = ('as_observed', 'research_reconstructed')


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def aware(value):
    stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise MinuteDataError('invalid_timestamp')
    return stamp.astimezone(TZ)


def observations(payload, ticker, *, received_at, contract):
    """No unit or timestamp inference from prices or from an API name."""
    received = aware(received_at)
    dates = [aware(row['date']).date() for row in payload.get('data', [])]
    if not dates: return []
    rows = validated_minutes(payload, ticker, min(dates), max(dates))
    label = contract.get('timestamp_label', 'unknown')
    unit = contract.get('volume_unit', 'unknown')
    verified = contract.get('verified') is True and bool(contract.get('evidence_ref'))
    result = []
    for row in rows:
        start = instant(row['date']) - (timedelta(minutes=1) if label == 'end' else timedelta())
        end = start + timedelta(minutes=1)
        raw = {key: row[key] for key in ('open','high','low','close','volume')}
        finality = 'closed' if end <= received else 'provisional'
        revision = digest({'raw': raw, 'contract': contract, 'finality': finality})
        shares = raw['volume'] * (1000 if unit == 'lots' else 1) if verified and unit in ('lots','shares') else None
        item = {'schema_version': VERSION, 'ticker': ticker, 'market': payload['market'],
                'instrument_type': contract.get('instrument_type', 'unknown'),
                'source': 'fubon_neo', 'source_contract': dict(contract),
                'bar_start': start.isoformat(), 'bar_end': end.isoformat(),
                'received_at': received.isoformat(), 'persisted_at': None, 'available_at': None,
                'availability_status': 'pending', 'volume_unit': unit, 'volume_shares': shares,
                'raw_volume': raw['volume'], 'price_basis': 'unadjusted',
                'timestamp_verified': verified and label in ('start','end'),
                'finality': finality,
                'revision_hash': revision, **raw}
        item['observation_id'] = digest([item['source'],ticker,item['bar_start'],revision])
        result.append(item)
    return result


def select_observations(rows, *, cutoff, mode):
    if mode not in MODES: raise MinuteDataError('invalid_dataset_mode')
    cutoff = aware(cutoff)
    groups = defaultdict(list)
    for row in rows:
        if aware(row['bar_end']) > cutoff: continue
        if mode == 'as_observed':
            if row.get('availability_status') != 'known' or not row.get('available_at') or aware(row['available_at']) > cutoff: continue
        groups[(row['ticker'],row['bar_start'])].append(row)
    selected = []
    for key, values in sorted(groups.items()):
        closed=[r for r in values if r.get('finality')=='closed']
        signatures = {digest({k:r.get(k) for k in ('open','high','low','close','raw_volume','source')}) for r in closed or values}
        verified=[r for r in values if r.get('timestamp_verified') and r.get('volume_shares') is not None and r.get('finality')=='closed']
        verified_units={r.get('volume_unit') for r in verified}
        # Source corrections remain quarantined until explicitly reconciled;
        # do not select the revision yielding the best backtest.
        # A later verified contract can explain unchanged raw data. It cannot
        # reconcile changed prices/volume or conflicting verified units.
        item = dict(min(verified or values, key=lambda r:(r.get('finality')!='closed', r.get('available_at') or r.get('received_at',''))))
        item['quality'] = 'conflict' if len(signatures)>1 or len(verified_units)>1 else 'valid_bar' if verified else 'unknown'
        item['revision_ids'] = sorted({r['observation_id'] for r in values})
        selected.append(item)
    return selected


def dataset_manifest(rows, *, cutoff, mode, universe_id, quality_version, created_at=None):
    selected = select_observations(rows, cutoff=cutoff, mode=mode)
    value = {'schema_version': 'stock-minute-dataset-v1', 'mode': mode, 'cutoff': aware(cutoff).isoformat(),
             'universe_id': universe_id, 'quality_version': quality_version,
             'selected': [{'ticker':r['ticker'],'bar_start':r['bar_start'],'observation_ids':r['revision_ids'],'quality':r['quality']} for r in selected],
             'research_notice': '事後重建，不能代表系統當時已知' if mode=='research_reconstructed' else '只使用截止前已耐久保存的來源證據'}
    value['dataset_id'] = digest(value)
    value['created_at'] = (created_at or datetime.now(TZ)).isoformat()
    return value
