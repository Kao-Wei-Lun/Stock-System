from flow_archive_io import read_json as archive_read, files as archive_files, exists as archive_exists, stat as archive_stat
"""Read-only historical heatmap projection with explicit knowledge clocks."""
from datetime import date, datetime, timedelta
import json
from functools import lru_cache
from pathlib import Path
from stock_bar_time import TZ
from stock_minute_dataset import aware
from research_clock import default_review,review_eligible
from opportunity_queue import save_json
from tw_trading_calendar import calendar


@lru_cache(maxsize=5)
def _read_frame(path, modified_ns, size, inode):
    # Bounded immutable source cache; publication changes invalidate the key.
    # Callers must not mutate nested data. Knowledge-clock checks run every time.
    return archive_read(path)


def archive_frame(folder, day, name, value, *, category='capital_flow'):
    path=Path(folder)/category/day/name
    # Once recorded, a minute's original evidence is never rewritten by replay.
    if archive_exists(path):return
    stamp=datetime.now(TZ).isoformat()
    published={**value,'available_at':stamp,'availability_status':'known'}
    save_json(path,published)
    if category=='capital_flow':
        index=Path(folder)/'flow_review_index'/f'{day}.json'
        data=json.loads(index.read_text(encoding='utf-8')) if index.exists() else {'date':day,'points':{}}
        data['points'][name]={'as_of':value['as_of'],'cutoff':stamp,'availability_status':'known','source_cutoffs':value.get('source_cutoffs',{})}
        save_json(index,data)


class FlowReview:
    def __init__(self,folder):self.folder=Path(folder)

    def timeline(self,day,basis='as_observed'):
        date.fromisoformat(day)
        index=self.folder/'flow_review_index'/f'{day}.json'
        indexed=json.loads(index.read_text(encoding='utf-8')).get('points',{}) if index.exists() else {}
        points=[]
        for path in archive_files(self.folder/'capital_flow'/day,'[0-9][0-9][0-9][0-9].json'):
            value=indexed.get(path.name)
            if value:points.append({**value,'file':path.name})
            elif basis=='research_reconstructed':
                points.append({'file':path.name,'cutoff':f'{day}T{path.stem[:2]}:{path.stem[2:]}:59.999999+08:00','availability_status':'legacy_unknown'})
        if basis=='research_reconstructed':
            known={p['cutoff'] for p in points}
            for path in archive_files(self.folder/'flow_snapshots'/day,'TSE_*.json'):
                stamp=path.stem.split('_')[-1]
                at=aware(f'{day}T{stamp[:2]}:{stamp[2:4]}:{stamp[4:6]}+08:00')
                boundary=at.replace(second=0,microsecond=0)+(timedelta(minutes=1) if at.second else timedelta())
                if boundary<=datetime.now(TZ) and boundary.isoformat() not in known:
                    points.append({'file':f'{boundary:%H%M}.json','as_of':boundary.isoformat(),
                        'cutoff':boundary.isoformat(),'availability_status':'reconstruction_candidate'})
                    known.add(boundary.isoformat())
            points.sort(key=lambda p:p['cutoff'])
        previous=None
        for p in points:
            p['gap_before_seconds']=max(0,(aware(p['cutoff'])-aware(previous)).total_seconds()-60) if previous else 0
            previous=p['cutoff']
        return {'date':day,'basis':basis,'items':points,'status':'available' if points else 'no_observed_archive' if basis=='as_observed' else 'no_archive'}

    def calendar(self,start,end):
        if start>end or (end-start).days>92:raise ValueError('range_maximum_93_days')
        result=[];day=start
        while day<=end:
            files=archive_files(self.folder/'capital_flow'/str(day),'[0-9][0-9][0-9][0-9].json')
            result.append({'date':str(day),'session':calendar.session(day)['status'],'archive_exists':bool(files)})
            day+=timedelta(days=1)
        return {'items':result,'default':default_review()}

    def snapshot(self,day,cutoff,basis):
        at=aware(cutoff)
        if str(at.date())!=day or at>datetime.now(TZ):raise ValueError('invalid_cutoff')
        # Observed mode uses the same published index as the timeline. An orphan
        # frame is not yet published evidence; never scan old legacy files to
        # infer availability or block a request parsing an entire trading day.
        observed=None
        if basis=='as_observed':
            index=self.folder/'flow_review_index'/f'{day}.json'
            observed=json.loads(index.read_text(encoding='utf-8')).get('points',{}) if index.exists() else {}
        for path in list(reversed(archive_files(self.folder/'capital_flow'/day,'[0-9][0-9][0-9][0-9].json'))):
            if path.stem>at.strftime('%H%M'):continue
            if observed is not None and (path.name not in observed or aware(observed[path.name]['cutoff'])>at):continue
            stat=archive_stat(path)
            value=_read_frame(str(path.resolve()),stat.st_mtime_ns,stat.st_size,stat.st_ino)
            if not review_eligible(value,at,basis):continue
            times=value.get('source_cutoffs',{})
            valid=bool(times) and all(0<=(at-aware(t)).total_seconds()<=180 for t in times.values())
            return {**value,'basis':basis,'mode':'review','review_valid':valid,'review_cutoff':at.isoformat(),
                    'stale':(datetime.now(TZ)-aware(value['as_of'])).total_seconds()>180,
                    'notice':'歷史研究；成交額不是資金淨流入。'+('事後重建不代表當時已知。' if basis=='research_reconstructed' else '')}
        return {'status':'unavailable','date':day,'windows':{},'mode':'review','basis':basis,'review_valid':False,
                'reason':'no_observed_archive' if basis=='as_observed' else 'no_archive','notice':'所選時間沒有合格封存；可查看資料品質或切換事後重建。'}
