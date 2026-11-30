"""Bounded independent archive budgets; never silently delete research evidence."""
from pathlib import Path
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo
import os
import shutil
import time
from threading import Lock

from archive_inventory import archive_files

ARCHIVES=('flow_snapshots','capital_flow','flow_daily','flow_stream_events','flow_stream','flow_research','flow_activity','market_coverage','flow_review_index','flow_storage')
_cache={}
_inventory_locks={}
_inventory_lock=Lock()
GiB=1024**3


class ArchiveCapacityError(OSError):
    """Safe operational error containing only scope and capacity reason."""


def _positive_env(name, default):
    value=int(os.environ.get(name, default))
    if value <= 0: raise ValueError('invalid_storage_setting:'+name)
    return value


def _lock_for(key):
    with _inventory_lock:
        return _inventory_locks.setdefault(key, Lock())


def _scan_inventory(folder, scope):
    sizes, daily = {}, Counter()
    for name in ARCHIVES if scope == 'flow' else ('history_quota',):
        total = 0
        for first, size in archive_files(folder / name):
            total += size
            day = first[:10]
            daily[day] += size
        sizes[name] = total
    days = {}
    for day, size in sorted(daily.items()):
        try:
            datetime.strptime(day, '%Y-%m-%d')
        except ValueError:
            continue
        days[day] = size
    return sizes, days


def invalidate_inventory(folder):
    key = (str(Path(folder).resolve()), 'flow')
    with _lock_for(key):
        _cache.pop(key, None)


def _inventory(folder, scope, refresh):
    key = (str(folder), scope)
    with _lock_for(key):
        cached = _cache.get(key)
        if refresh or cached is None or time.monotonic() - cached[0] >= 60:
            sizes, days = _scan_inventory(folder, scope)
            cached = _cache[key] = (time.monotonic(), sizes, days)
        return cached[1:]


def storage_status(folder, *, budget_bytes=None, minimum_free_bytes=None, scope='flow', refresh=False):
    if scope not in ('flow','telemetry'): raise ValueError('invalid_storage_scope')
    folder=Path(folder).resolve()
    budget_bytes=budget_bytes if budget_bytes is not None else _positive_env(
        'FLOW_ARCHIVE_BUDGET_BYTES' if scope=='flow' else 'HISTORY_TELEMETRY_BUDGET_BYTES',64*GiB if scope=='flow' else GiB)
    minimum_free_bytes=minimum_free_bytes if minimum_free_bytes is not None else _positive_env('FLOW_ARCHIVE_MIN_FREE_BYTES',2*GiB)
    if budget_bytes<=0 or minimum_free_bytes<0: raise ValueError('invalid_storage_budget')
    sizes,days=_inventory(folder,scope,refresh)
    # Disk headroom and configured limits are NEVER cached with inventory.
    probe=folder
    while not probe.exists(): probe=probe.parent
    free=shutil.disk_usage(probe).free;used=sum(sizes.values());ratio=used/budget_bytes
    reason='disk_free_low' if free<minimum_free_bytes else 'archive_budget_reached' if ratio>=1 else None
    today=str(datetime.now(ZoneInfo('Asia/Taipei')).date())
    samples=[size for day,size in days.items() if day<today][-5:]
    growth=sum(samples)/len(samples) if samples else None
    status='error' if reason else 'warning' if ratio>=.8 else 'healthy'
    return {'scope':scope,'status':status,'allowed':reason is None,'reason':reason,
        'used_bytes':used,'free_bytes':free,'budget_bytes':budget_bytes,'minimum_free_bytes':minimum_free_bytes,
        'usage_pct':round(ratio*100,2),'warning_level':'blocked' if reason else 'critical' if ratio>=.9 else 'warning' if ratio>=.8 else 'normal',
        'by_category':sizes,'by_date':days,'average_collection_day_bytes':growth,
        'estimated_collection_days_remaining':round(min(max(0,budget_bytes-used),max(0,free-minimum_free_bytes))/growth,1) if growth else None,
        'estimate_note':'最近5個已封存日期的目前實體大小；壓縮程度與市場資料量會影響估計，非保證天數。',
        'policy':'歷史大型封存自動無損壓縮；80%預警、90%緊急預警、100%停止本類別寫入；不刪研究證據。'}


def check_storage(folder, *, budget_bytes=None, minimum_free_bytes=None, scope='flow'):
    result=storage_status(folder,budget_bytes=budget_bytes,minimum_free_bytes=minimum_free_bytes,scope=scope)
    if not result['allowed']:
        raise ArchiveCapacityError('flow_archive_capacity_reached: '+result['scope']+': '+result['reason'])
    return result


def health(folder):
    from flow_archive_io import read_json
    flow=storage_status(folder);telemetry=storage_status(folder,scope='telemetry')
    path=Path(folder)/'flow_storage'/'maintenance.json'
    try: maintenance=read_json(path) if path.exists() else {}
    except (ValueError,OSError): maintenance={'status':'error','reason':'maintenance_state_unreadable'}
    failed=maintenance.get('status')=='error'
    status='error' if failed or 'error' in (flow['status'],telemetry['status']) else 'warning' if 'warning' in (flow['status'],telemetry['status']) else 'healthy'
    return {'status':status,'label':'行情封存容量正常' if status=='healthy' else '行情封存容量或壓縮維護需處理',
        **{k:v for k,v in flow.items() if k not in ('status','scope')},'telemetry':telemetry,'maintenance':maintenance}
