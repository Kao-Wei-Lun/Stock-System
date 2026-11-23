"""Consistent local evidence backup and non-destructive restore drill.

SQLite uses its online backup API (including committed WAL). Content addressed
minute blobs are copied after the index snapshot. No live table/file is deleted.
"""
from datetime import datetime,timezone
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import uuid

DATABASES=('minute_evidence/index.sqlite3','stock_observation_plans/plans.sqlite3','stock_research/runs.sqlite3','afterhours_contexts/contexts.sqlite3')
RUNTIME_DATABASES=('market-intelligence.sqlite3',)


def file_hash(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def create(folder,destination,*,runtime=None,closed_day=None,previous=None):
    folder=Path(folder);destination=Path(destination)
    if destination.exists():raise ValueError('destination_exists')
    destination.mkdir(parents=True);files=[]
    databases={relative:folder/relative for relative in DATABASES}
    if runtime is not None:
        databases.update({f'runtime/{name}':Path(runtime)/name for name in RUNTIME_DATABASES})
    for relative,source in databases.items():
        if not source.exists():continue
        target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True)
        src=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True);dst=sqlite3.connect(target)
        try:
            src.backup(dst)
            if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise ValueError('sqlite_integrity_failure')
        finally:src.close();dst.close()
        files.append(relative)
    index=destination/'minute_evidence/index.sqlite3'
    previous=Path(previous) if previous is not None else None
    previous_files={}
    if previous is not None:
        try:
            previous_files=json.loads((previous/'manifest.json').read_text(encoding='utf-8'))['files']
        except (OSError,ValueError,KeyError,TypeError):
            previous=None  # An unusable older package cannot block a fresh backup.
    if index.exists():
        with closing(sqlite3.connect(index)) as c:keys=[r[0] for r in c.execute('SELECT DISTINCT blob FROM observations')]
        for key in keys:
            if len(key)!=64 or any(c not in '0123456789abcdef' for c in key):raise ValueError('invalid_archive_reference')
            relative=f'minute_evidence/blobs/{key[:2]}/{key}.json.gz';target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True)
            existing=previous/relative if previous is not None else None
            # Minute blobs are immutable and content addressed. Reuse a verified
            # copy on the backup volume where supported, with a copy fallback.
            if (existing is not None and relative in previous_files and existing.is_file() and not existing.is_symlink()
                    and file_hash(existing)==previous_files[relative]['sha256']):
                try:
                    os.link(existing,target)
                except OSError:
                    shutil.copy2(folder/relative,target)
            else:
                shutil.copy2(folder/relative,target)
            files.append(relative)
    # Include only bounded research evidence/configuration, never credentials.
    for category in ('minute_source_contracts','stock_observation_plans'):
        for source in (folder/category).glob('*.json'):
            relative=str(source.relative_to(folder)).replace('\\','/');target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target);files.append(relative)
    for source in (folder/'stock_reference').rglob('*.json'):
        relative=str(source.relative_to(folder)).replace('\\','/');target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target);files.append(relative)
    def copy(source,root,prefix=''):
        if source.is_symlink() or not source.resolve().is_relative_to(root.resolve()):
            raise ValueError('invalid_backup_path')
        relative=prefix+source.relative_to(root).as_posix()
        target=destination/relative
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(source,target);files.append(relative)

    if closed_day is not None:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',closed_day):
            raise ValueError('invalid_closed_day')
        for name in ('signals','report_snapshot','codex_report_context','report_readiness'):
            source=folder/f'{name}_{closed_day}.json'
            if source.is_file():copy(source,folder)
        for category in ('flow_snapshots','capital_flow','flow_stream_events','flow_daily','flow_activity',
                         'flow_research','research_signals','market_discovery','opportunities'):
            root=folder/category
            paths=list((root/closed_day).glob('*'))
            paths+=list(root.glob(f'*_{closed_day}.json*'))
            for source in sorted(paths):
                if source.is_file() and (source.name.endswith('.json') or source.name.endswith('.gz')):
                    copy(source,folder)
        for source in sorted((folder/'flow_stream'/'pressure'/closed_day).glob('*.json*')):
            if source.is_file() and (source.name.endswith('.json') or source.name.endswith('.json.gz')):
                copy(source,folder)
        source=folder/'flow_stream'/'source_contracts.json'
        if source.is_file():
            copy(source,folder)
    if runtime is not None:
        runtime=Path(runtime)
        for category in ('paper-checkpoints','paper-recovery'):
            for source in (runtime/category).glob('*.json'):
                if source.stem.isdigit():copy(source,runtime,'runtime/')
    manifest={'schema_version':'research-backup-v1','created_at':datetime.now(timezone.utc).isoformat(),'files':{f:{'sha256':file_hash(destination/f),'bytes':(destination/f).stat().st_size} for f in sorted(files)},'scope':'research evidence only; MySQL backup is separate'}
    if closed_day is not None:manifest['closed_day']=closed_day
    (destination/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8');return manifest


def verify(folder,*,deep=True):
    folder=Path(folder).resolve();manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    for relative,expected in manifest['files'].items():
        path=(folder/relative).resolve()
        if not path.is_relative_to(folder) or file_hash(path)!=expected['sha256']:raise ValueError('backup_integrity_failure')
        if path.suffix=='.sqlite3':
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as c:
                if deep:
                    # The multi-gigabyte minute index otherwise rereads its
                    # search pages repeatedly with SQLite's small default cache.
                    c.execute('PRAGMA cache_size = -262144')
                check = 'PRAGMA integrity_check' if deep else 'PRAGMA quick_check'
                if c.execute(check).fetchone()[0]!='ok':raise ValueError('sqlite_integrity_failure')
    return {'status':'passed','files':len(manifest['files'])}


def drill(folder):
    # Check restored bytes against the manifest and run the expensive SQLite
    # index consistency check once, against the isolated copy.
    with tempfile.TemporaryDirectory(prefix='qv-research-restore-') as temporary:
        restored=Path(temporary)/'restored';shutil.copytree(folder,restored,symlinks=True)
        return {**verify(restored),'restored_to_isolated_directory':True,'production_writes':False}


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('action',choices=('backup','verify','drill'));p.add_argument('path',type=Path);p.add_argument('--source',type=Path,default=Path(__file__).resolve().parents[1]/'log');a=p.parse_args()
    result=create(a.source,a.path) if a.action=='backup' else verify(a.path) if a.action=='verify' else drill(a.path)
    print(json.dumps(result))
