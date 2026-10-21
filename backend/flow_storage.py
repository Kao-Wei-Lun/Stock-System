"""Bounded flow archives without silently deleting research evidence."""
from pathlib import Path
import shutil
import time

ARCHIVES=('flow_snapshots','capital_flow','flow_daily','flow_stream_events','flow_stream','flow_research','flow_activity','market_coverage','history_quota')
_cache={}


def check_storage(folder, *, budget_bytes=20*1024**3, minimum_free_bytes=2*1024**3):
    folder=Path(folder).resolve();folder.mkdir(parents=True,exist_ok=True)
    key=str(folder);cached=_cache.get(key);now=time.monotonic()
    if cached and now-cached[0]<60:result=cached[1]
    else:
        size=sum(p.stat().st_size for name in ARCHIVES for p in (folder/name).rglob('*') if p.is_file())
        result={'used_bytes':size,'free_bytes':shutil.disk_usage(folder).free,'budget_bytes':budget_bytes,
                'minimum_free_bytes':minimum_free_bytes,'policy':'到達容量門檻停止新增封存，保留既有證據，需移轉後恢復'}
        _cache[key]=(now,result)
    if result['used_bytes']>=budget_bytes or result['free_bytes']<minimum_free_bytes:
        raise OSError('flow_archive_capacity_reached')
    return result
