"""Bounded local research jobs; HTTP polling never starts duplicate work."""
import asyncio
from collections import OrderedDict
from pathlib import Path
from time import monotonic
from weakref import WeakKeyDictionary
from isolated_io import run_io

_loops=WeakKeyDictionary()


async def request(folder,day,cutoff):
    jobs=_loops.setdefault(asyncio.get_running_loop(),OrderedDict())
    key=(str(Path(folder).resolve()),day,cutoff.isoformat())
    pending={'status':'preparing','windows':{},'mode':'review','basis':'research_reconstructed',
             'review_valid':False,'reason':'reconstruction_preparing','notice':'正在以本機原始快照重建，稍後更新即可；未下載外部行情。'}
    if key in jobs and jobs[key][0].done() and monotonic()-jobs[key][1]>60:jobs.pop(key)
    if key not in jobs:
        # Match the single physical research worker. Do not submit a second
        # build that would exhaust the I/O lane's admission timeout while a
        # valid large archive is still being read. HTTP polling holds no slot.
        if any(not task.done() for task,_ in jobs.values()):return {**pending,'reason':'reconstruction_busy'}
        for old in list(jobs):
            if len(jobs)<4:break
            if jobs[old][0].done():jobs.pop(old)
        def build():
            from flow_reconstruction import reconstruct
            from flow_review import FlowReview
            if (Path(folder)/'flow_snapshots'/day).exists():return reconstruct(folder,day,cutoff,save=True)
            return FlowReview(folder).snapshot(day,cutoff,'research_reconstructed')
        task=asyncio.create_task(run_io('flow-research',build))
        task.add_done_callback(lambda t:t.exception() if not t.cancelled() else None)
        jobs[key]=(task,monotonic())
    task=jobs[key][0]
    try:return await asyncio.wait_for(asyncio.shield(task),.15)
    except TimeoutError:return pending
    except Exception as exc:
        return {**pending,'status':'unavailable','reason':'reconstruction_failed',
                'error_type':type(exc).__name__,'notice':'本機重建失敗；原始封存未變更。請查看來源品質或儲存空間。'}
