"""Research-only reconstruction from actual cumulative turnover snapshots.

No interpolation, zero filling, or conversion of day volume into minute data.
The original as-observed archives are never modified.
"""
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
import hashlib
import json

from capital_flow import window_delta, sector_summary, WINDOWS, CLASSIFICATION_VERSION
from flow_archive_io import files, read_json, stat
from stock_bar_time import instant, TZ


def source_paths(folder, day, boundary, *, historical=False):
    low=(boundary-timedelta(minutes=17 if historical else 16)).strftime('%H%M%S')
    high=(boundary+timedelta(seconds=30 if historical else 0)).strftime('%H%M%S')
    return [p for p in files(Path(folder)/'flow_snapshots'/day)
            if p.stem.split('_')[0] in ('TSE','OTC') and low<=p.stem.split('_')[-1]<=high]


def raw_frames(paths, day, boundary):
    frames={'TSE':[], 'OTC':[]}; invalid=0
    for path in paths:
        try:
            frame=read_json(path);at=instant(frame['event_time'])
            if frame['date']!=day or str(at.date())!=day or at>boundary or frame['market'] not in frames:
                raise ValueError('source_identity')
            if frame.get('source')!='fubon_snapshot' or frame.get('amount_currency')!='TWD' or frame.get('volume_scope')!='regular_lot_excludes_block':
                raise ValueError('source_contract')
            # Validate structure before window_delta; corrupt archives fail closed.
            if not isinstance(frame['rows'],dict):raise ValueError('rows')
            frames[frame['market']].append(frame)
        except (OSError,ValueError,KeyError,TypeError):invalid+=1
    for market in frames:frames[market].sort(key=lambda f:f['event_time'])
    return frames,invalid


def fixed_window(frames, boundary, minutes, *, reference=None):
    start_boundary=boundary-timedelta(minutes=minutes)
    stamps=[instant(frame['event_time']) for frame in frames]
    if reference:
        # Historical days are fully prior to the review cutoff. Match the real
        # source clock on either side, with the same 30s / 5s safety gates.
        end=instant(reference['end'])
        clock=end.replace(year=boundary.year,month=boundary.month,day=boundary.day)
        ends=sorted((i for i,t in enumerate(stamps) if abs((t-clock).total_seconds())<=30),
                    key=lambda i:(abs((stamps[i]-clock).total_seconds()),stamps[i]))
        starts=range(len(stamps))
    else:
        ends=[i for i,t in reversed(list(enumerate(stamps))) if 0<=(boundary-t).total_seconds()<60]
        starts=[i for i,t in enumerate(stamps) if 0<=(start_boundary-t).total_seconds()<60]
    if not ends or not starts:
        return {'status':'unavailable','reason_code':'missing_boundary','items':[], 'reason':'固定區間邊界缺少真實快照'}
    gap = None
    for end in ends:
        # Use the closest real duration for this source end. If that chain
        # contains a gap, shortening it to a less comparable start is unsafe.
        candidates=[]
        for i in starts:
            if i>=end:
                continue
            duration=(stamps[end]-stamps[i]).total_seconds()
            error=abs(duration-minutes*60)
            if error<=5 and (not reference or abs(duration-reference['actual_seconds'])<=5):
                candidates.append((error,i))
        if not candidates:
            continue
        _,start=min(candidates)
        part=window_delta(frames[start:end+1],minutes)
        if part['status']=='gap':
            gap=part
            continue
        part.update(boundary_start=start_boundary.isoformat(),boundary_end=boundary.isoformat())
        return part
    return gap or {'status':'unavailable','reason_code':'duration_mismatch','items':[], 'reason':'實際區間長度不符，未插值補齊'}


def reconstruct(folder, day, cutoff, *, save=False):
    folder=Path(folder);at=instant(cutoff).replace(second=0,microsecond=0)
    if str(at.date())!=day or at>datetime.now(TZ):raise ValueError('invalid_cutoff')
    days=sorted(p.name for p in (folder/'flow_snapshots').glob('????-??-??') if p.is_dir() and p.name<day)[-20:]
    provenance=[]; observed={}; invalid=0
    # Load each relevant raw file once for all three windows. History remains
    # limited to twenty prior dates and a sixteen-minute band per date.
    for date in [day]+days:
        boundary=at.replace(year=int(date[:4]),month=int(date[5:7]),day=int(date[8:10]))
        historical=date!=day
        limit=boundary+timedelta(seconds=30) if historical else boundary
        paths=source_paths(folder,date,boundary,historical=historical)
        for p in paths:
            meta=stat(p);provenance.append((str(p.relative_to(folder)),meta.st_size,meta.st_mtime_ns))
        frames,bad=raw_frames(paths,date,limit);invalid+=bad
        observed[date]={str(n):{m:fixed_window(f,boundary,n,
            reference=observed[day][str(n)][m] if historical and observed[day][str(n)][m].get('end') else None)
            for m,f in frames.items()} for n in WINDOWS}
    windows={}
    indexes={date:{w:{m:{r['ticker']:r for r in p['items']} for m,p in parts.items()}
                   for w,parts in spans.items()} for date,spans in observed.items()}
    for n in WINDOWS:
        parts=observed[day][str(n)];items=[]
        for market,part in parts.items():
            for row in part['items']:
                values=[];excluded=Counter()
                for date in days:
                    old=observed[date][str(n)][market]
                    # Reject incompatible observed durations instead of widening
                    # the existing five-second comparison tolerance.
                    if not old.get('actual_seconds') or abs(old['actual_seconds']-part['actual_seconds'])>5:
                        excluded[old.get('reason_code','gap_or_unavailable')]+=1;continue
                    current_end=instant(part['end']);old_end=instant(old['end'])
                    if abs((old_end-current_end.replace(year=old_end.year,month=old_end.month,day=old_end.day)).total_seconds())>30:
                        excluded['source_time_mismatch']+=1;continue
                    prior=indexes[date][str(n)][market].get(row['ticker'])
                    if not prior:excluded['missing_ticker']+=1;continue
                    if any(prior.get(k)!=row.get(k) for k in ('instrument_type','sector','market')):
                        excluded['classification_changed']+=1;continue
                    values.append(prior['amount'])
                base=median(values) if len(values)>=5 else None
                row={**row,'same_time_history':{'version':'raw-fixed-boundary-v2','basis':'research_reconstructed',
                    'sample_count':len(values),'minimum_days':5,'eligible_days':len(days),'excluded_days':dict(excluded),
                    'median_amount':base,'ratio':row['amount']/base if base else None,
                    'excess_amount':row['amount']-base if base is not None else None,
                    'status':'available' if base else 'zero_baseline' if base==0 else 'insufficient_evidence',
                    'relative_market_ratio':None,'relative_sample_count':0}}
                items.append(row)
        aligned=all(parts[m].get('end') for m in ('TSE','OTC')) and abs((instant(parts['TSE']['end'])-instant(parts['OTC']['end'])).total_seconds())<=30
        windows[str(n)]={'status':'available' if items and all(p['status']=='available' for p in parts.values()) else 'partial' if items else 'unavailable',
            'items':sorted(items,key=lambda r:-r['amount']),'sectors':sector_summary(items) if aligned else [],
            'market_windows':{m:{k:v for k,v in p.items() if k!='items'} for m,p in parts.items()},
            'valid':len(items),'expected':sum(p.get('expected',0) for p in parts.values()),'cross_market_aligned':bool(aligned),
            'reason_code':None if items else 'reconstruction_gap'}
    generated=datetime.now(TZ).isoformat()
    result={'version':'raw-fixed-boundary-v2','classification_version':CLASSIFICATION_VERSION,'date':day,'as_of':at.isoformat(),
        'mode':'review','basis':'research_reconstructed','reconstructed_at':generated,'available_at':generated,
        'availability_status':'reconstructed','review_cutoff':instant(cutoff).isoformat(),
        'review_valid':any(w['items'] for w in windows.values()),'status':'partial','windows':windows,'stale':True,
        'source_cutoffs':{m:p['end'] for m,p in observed[day]['1'].items() if p.get('end')},
        'provenance':{'file_count':len(provenance),'invalid_files':invalid,'manifest_sha256':hashlib.sha256(json.dumps(provenance).encode()).hexdigest(),
                      'source':'fubon_snapshot','boundary_selection':'actual_compatible_source_clocks',
                      'history_source_time_tolerance_seconds':30,'duration_tolerance_seconds':5},
        'notice':'事後重建，非當時已知；僅使用真實快照，缺口不補零。成交額不是淨流入；市場相對倍數尚未重建。'}
    if save:
        from flow_storage import check_storage
        from opportunity_queue import save_json
        check_storage(folder)
        save_json(folder/'flow_research'/day/'reconstructed'/f'{at:%H%M}.json',result)
    return result
