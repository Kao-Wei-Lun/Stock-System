"""Read the recorded pressure or reconstruct a small window from actual events."""
from collections import defaultdict
from datetime import timedelta
from functools import lru_cache
import gzip
import json
from pathlib import Path

from capital_flow import finite
from flow_archive_io import exists as archive_exists, read_json
from flow_pressure_windows import pressure_window
from opportunity_queue import save_json
from stock_bar_time import instant

VERSION = 'flow-pressure-review-v1'
_FACTORS = {'share':1, 'lot_1000':1000}


def _payload(cutoff, basis, items, *, as_of=None, reason=None):
    ready = {period: sum(row.get('windows', {}).get(period, {}).get('pressure', {}).get('status') == 'available'
                         for row in items) for period in ('1', '5')}
    usable = any(ready.values())
    if items and not usable and not reason:
        reason = '追蹤標的尚無通過區間與買賣側別驗證的資料。'
    return {'version':VERSION, 'basis':basis, 'cutoff':cutoff.isoformat(),
            'as_of':as_of, 'status':'available' if usable else 'unavailable', 'pressure_available':ready,
            'items':items, 'reason':reason}


def record_pressure(folder, snapshot):
    if not snapshot.get('items') or snapshot.get('health',{}).get('archive_error'):
        return
    at = instant(snapshot['as_of'])
    path = Path(folder)/'flow_stream'/'pressure'/str(at.date())/f'{at:%H%M}.json'
    if archive_exists(path):
        return
    from flow_storage import check_storage
    check_storage(folder)
    fields = ('ticker','name','instrument_type','status','last_market_observation_at','windows','source_mode')
    rows = [{k:r[k] for k in fields if k in r} for r in snapshot['items']]
    save_json(path,_payload(at,'as_observed',rows,as_of=at.isoformat()))


def _observed(folder, cutoff):
    minute = cutoff.replace(second=0,microsecond=0)
    for at in (minute,minute-timedelta(minutes=1)):
        if at.date()!=cutoff.date():
            continue
        path = folder/'flow_stream'/'pressure'/str(at.date())/f'{at:%H%M}.json'
        if archive_exists(path):
            data = read_json(path)
            stamp = instant(data['as_of'])
            if data['version']==VERSION and stamp<=cutoff:
                # Older archives marked a non-empty subscription list as available.
                return {**data, **_payload(cutoff, 'as_observed', data['items'], as_of=data['as_of'],
                                           reason=data.get('reason'))}
    return _payload(cutoff,'as_observed',[],reason='此時段沒有即時判讀封存，可查詢事後重建。')


def _window_rows(events, cutoff):
    output = []
    for ticker,rows in sorted(events.items()):
        latest = rows[-1]
        segment = latest['segment']
        active = [row for row in rows if row['segment']==segment]
        aggregates = [row for row in active if row['channel']=='aggregates']
        last_gap = max((i for i,row in enumerate(active) if row['channel']=='trade_gap'),default=-1)
        history = aggregates or [row for row in active[last_gap+1:] if row['channel']=='trades']
        clean = []
        seen = {}
        conflict = False
        for row in history:
            serial = str(row.get('serial'))
            if not aggregates and serial in seen:
                conflict |= row != seen[serial]
                continue
            if clean and (row['volume'] < clean[-1]['volume'] or
                          (aggregates and row['amount'] < clean[-1]['amount'])):
                clean.clear()
                seen.clear()
            clean.append(row)
            if not aggregates:
                seen[serial] = row
        labels = {row['volume_unit'] for row in clean} if clean else set()
        label = next(iter(labels)) if len(labels)==1 else None
        unit = {'volume_unit':label, 'factor':_FACTORS[label]} if label in _FACTORS else None
        windows = {str(minutes):pressure_window(clean,cutoff,minutes,aggregates=bool(aggregates),unit=unit,
                                                 gap=conflict or (not aggregates and last_gap>=0
                                                                 and instant(active[last_gap]['event_time'])>=cutoff-timedelta(minutes=minutes,seconds=5)))
                   for minutes in (1,5)}
        output.append({'ticker':ticker, 'status':'observing', 'instrument_type':latest.get('instrument_type','stock'),
                       'source_mode':'Normal' if aggregates else 'Speed',
                       'last_market_observation_at':clean[-1]['event_time'] if clean else None, 'windows':windows})
    return output


@lru_cache(maxsize=24)
def _reconstructed(cutoff, files):
    events = defaultdict(list)
    earliest = cutoff-timedelta(minutes=5,seconds=5)
    retained = 0
    for file,_,_ in files:
        with gzip.open(file,'rt',encoding='utf-8') as stream:
            for line in stream:
                row = json.loads(line)
                if (row.get('scope')!='regular_lot_excludes_block' or row.get('source')!='fubon_neo'
                        or row.get('is_trial') is not False or row.get('channel') not in ('aggregates','trades','books','trade_gap')):
                    continue
                if not earliest<=instant(row['event_time'])<=cutoff or instant(row['received_at'])>cutoff:
                    continue
                if row['channel']=='trades' and (
                    row.get('serial') is None or not finite(row.get('price'),.000001) or not finite(row.get('size'),.000001)
                    or row.get('side') not in ('buy_estimate','sell_estimate','unknown')
                ):
                    continue
                if row['channel'] in ('aggregates','trades') and not finite(row.get('volume')):
                    continue
                if row['channel']=='aggregates' and not finite(row.get('amount')):
                    continue
                if row['channel'] in ('aggregates','trades'):
                    row['volume']=float(row['volume'])
                if row['channel']=='aggregates':
                    row['amount']=float(row['amount'])
                retained += 1
                if retained > 200_000:
                    raise ValueError('區間封存超過單次可驗證範圍')
                events[row['ticker']].append(row)
    for rows in events.values():
        rows.sort(key=lambda row:row['received_at'])
    return _window_rows(events,cutoff)


def review_pressure(folder, cutoff, basis):
    cutoff = instant(cutoff)
    folder = Path(folder)
    try:
        if basis=='as_observed':
            return _observed(folder,cutoff)
        hours = {(cutoff-timedelta(minutes=5,seconds=5)).strftime('%Y-%m-%dT%H'),cutoff.strftime('%Y-%m-%dT%H')}
        files = []
        for hour in sorted(hours):
            path = folder/'flow_stream_events'/hour[:10]/(hour+'.jsonl.gz')
            if hour[:10]==str(cutoff.date()) and path.is_file():
                stat = path.stat()
                files.append((str(path), stat.st_mtime_ns, stat.st_size))
        rows = _reconstructed(cutoff,tuple(files))
        return _payload(cutoff,basis,rows,as_of=cutoff.isoformat() if rows else None,
                        reason=None if rows else '此區間沒有可用成交封存。')
    except (OSError, EOFError, ValueError, TypeError, KeyError):
        return _payload(cutoff,basis,[],reason='封存無法完整核驗，暫停判讀。')
