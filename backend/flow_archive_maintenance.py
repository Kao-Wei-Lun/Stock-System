"""Bounded, restartable lossless compression. Only closed-day immutable files."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, date
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from zoneinfo import ZoneInfo

from flow_archive_io import COMPRESSIBLE
from flow_storage import storage_status, invalidate_inventory
from opportunity_queue import save_json


@contextmanager
def maintenance_lock(root):
    """OS lock releases on crashes; the marker is not a stale PID lock."""
    root.mkdir(parents=True,exist_ok=True)
    with (root/'maintenance.lock').open('a+b') as stream:
        stream.seek(0,2)
        if stream.tell()==0: stream.write(b'0');stream.flush()
        stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try: yield True
        finally:
            stream.seek(0)
            if os.name=='nt': msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else: fcntl.flock(stream,fcntl.LOCK_UN)


def candidates(folder, today=None):
    today=today or datetime.now(ZoneInfo('Asia/Taipei')).date()
    folder=Path(folder).resolve()
    for category in COMPRESSIBLE:
        for day in sorted((folder/category).glob('????-??-??')):
            if day.is_symlink() or not day.is_dir(): continue
            try: closed=date.fromisoformat(day.name)<today
            except ValueError: continue
            if not closed: continue
            for path in sorted(day.glob('*.json')):
                if path.is_symlink() or not path.resolve().is_relative_to(folder): continue
                yield path


def _digest(stream):
    digest=hashlib.sha256()
    for chunk in iter(lambda:stream.read(1024*1024),b''): digest.update(chunk)
    return digest.hexdigest()


def compress_one(path, root):
    """Publish verified gzip before removing only its identical raw copy."""
    path=Path(path);root=Path(root).resolve()
    if path.is_symlink() or not path.resolve().is_relative_to(root): raise ValueError('unsafe_archive_path')
    before=path.stat();target=path.with_name(path.name+'.gz')
    # Keep disk guard even while over archive quota; reserve raw-size headroom
    # for incompressible input, temporary output and evidence receipts.
    limits=storage_status(root)
    if limits['free_bytes']-before.st_size-1024*1024<limits['minimum_free_bytes']:
        raise OSError('compression_disk_headroom_low')
    temporary=None
    try:
        with path.open('rb') as source: original=_digest(source)
        if not target.exists():
            fd,name=tempfile.mkstemp(prefix=path.name+'.',suffix='.packing',dir=path.parent)
            temporary=Path(name)
            with os.fdopen(fd,'wb') as out:
                with gzip.GzipFile(filename='',fileobj=out,mode='wb',compresslevel=6,mtime=0) as packed:
                    with path.open('rb') as source: shutil.copyfileobj(source,packed,1024*1024)
                out.flush();os.fsync(out.fileno())
            with gzip.open(temporary,'rb') as verify:
                if _digest(verify)!=original: raise OSError('compression_verify_failed')
            os.replace(temporary,target);temporary=None
        # Also validate any gzip left behind by a previous interrupted run.
        with gzip.open(target,'rb') as verify:
            if _digest(verify)!=original: raise OSError('archive_copy_conflict')
        with path.open('rb') as source:
            if _digest(source)!=original or path.stat().st_mtime_ns!=before.st_mtime_ns:
                raise OSError('archive_source_changed')
        receipt={'path':str(path.relative_to(root)).replace('\\','/'),'sha256':original,
                 'raw_bytes':before.st_size,'compressed_bytes':target.stat().st_size,
                 'verified_at':datetime.now(ZoneInfo('Asia/Taipei')).isoformat()}
        receipts=Path(root)/'flow_storage'/'receipts'
        receipts.mkdir(parents=True,exist_ok=True)
        with (receipts/(receipt['verified_at'][:10]+'.jsonl')).open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(receipt,ensure_ascii=False)+'\n');stream.flush();os.fsync(stream.fileno())
        # Absolute validated path, within the named archive root. No tree delete.
        if not path.resolve().is_relative_to(Path(root).resolve()): raise ValueError('unsafe_archive_path')
        path.unlink()
        return receipt
    finally:
        if temporary is not None: temporary.unlink(missing_ok=True)


def maintain(folder, *, apply=False, max_files=200, max_seconds=15, today=None):
    if max_files<1 or max_seconds<=0: raise ValueError('invalid_maintenance_limit')
    folder=Path(folder).resolve();started=time.monotonic()
    result={'status':'ok','apply':apply,'processed':0,'attempted':0,'failures':[],
            'raw_bytes':0,'compressed_bytes':0,'remaining_files':0}
    if not apply:
        pending=list(candidates(folder,today));result.update(remaining_files=len(pending),pending_bytes=sum(p.stat().st_size for p in pending))
        return result
    with maintenance_lock(folder/'flow_storage') as acquired:
        if not acquired: return {**result,'status':'busy'}
        try:
            for path in candidates(folder,today):
                if result['attempted']>=max_files or time.monotonic()-started>=max_seconds: break
                result['attempted']+=1
                try:
                    # Recover only abandoned temporary output for this still
                    # intact source, under the exclusive maintenance lock.
                    for stale in path.parent.glob(path.name+'.*.packing'):
                        if not stale.is_symlink() and stale.resolve().is_relative_to(folder) and time.time()-stale.stat().st_mtime>3600:
                            stale.unlink()
                    item=compress_one(path,folder)
                except Exception as exc:
                    result.update(status='error',error=str(exc)[:250])
                    if len(result['failures'])<20:
                        result['failures'].append({'path':str(path.relative_to(folder)),'error':str(exc)[:250]})
                    continue  # One corrupt source must not block every date.
                result['processed']+=1
                for key in ('raw_bytes','compressed_bytes'):result[key]+=item[key]
            result['remaining_files']=sum(1 for _ in candidates(folder,today))
        except Exception as exc:
            result.update(status='error',error=str(exc)[:250])
        finally:
            if result['attempted']:
                invalidate_inventory(folder)
            result.update(finished_at=datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),elapsed_seconds=round(time.monotonic()-started,2))
            save_json(folder/'flow_storage'/'maintenance.json',result)
    return result


async def tick():
    root=Path(__file__).resolve().parents[1]/'log'
    result=await asyncio.to_thread(maintain,root,apply=True)
    if result['status']=='error': raise OSError(result['error'])
    return result
