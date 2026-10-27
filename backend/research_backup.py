"""Consistent local evidence backup and non-destructive restore drill.

SQLite uses its online backup API (including committed WAL). Content addressed
minute blobs are copied after the index snapshot. No live table/file is deleted.
"""
from datetime import datetime,timezone
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import uuid

DATABASES=('minute_evidence/index.sqlite3','stock_observation_plans/plans.sqlite3','stock_research/runs.sqlite3','afterhours_contexts/contexts.sqlite3')


def file_hash(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def create(folder,destination):
    folder=Path(folder);destination=Path(destination)
    if destination.exists():raise ValueError('destination_exists')
    destination.mkdir(parents=True);files=[]
    for relative in DATABASES:
        source=folder/relative
        if not source.exists():continue
        target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True)
        src=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True);dst=sqlite3.connect(target)
        try:src.backup(dst);assert dst.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        finally:src.close();dst.close()
        files.append(relative)
    index=destination/'minute_evidence/index.sqlite3'
    if index.exists():
        with closing(sqlite3.connect(index)) as c:keys=[r[0] for r in c.execute('SELECT DISTINCT blob FROM observations')]
        for key in keys:
            if len(key)!=64 or any(c not in '0123456789abcdef' for c in key):raise ValueError('invalid_archive_reference')
            relative=f'minute_evidence/blobs/{key[:2]}/{key}.json.gz';target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(folder/relative,target);files.append(relative)
    # Include only bounded research evidence/configuration, never credentials.
    for category in ('minute_source_contracts','stock_observation_plans'):
        for source in (folder/category).glob('*.json'):
            relative=str(source.relative_to(folder)).replace('\\','/');target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target);files.append(relative)
    for source in (folder/'stock_reference').rglob('*.json'):
        relative=str(source.relative_to(folder)).replace('\\','/');target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target);files.append(relative)
    manifest={'schema_version':'research-backup-v1','created_at':datetime.now(timezone.utc).isoformat(),'files':{f:{'sha256':file_hash(destination/f),'bytes':(destination/f).stat().st_size} for f in sorted(files)},'scope':'research evidence only; MySQL backup is separate'}
    (destination/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8');return manifest


def verify(folder):
    folder=Path(folder).resolve();manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    for relative,expected in manifest['files'].items():
        path=(folder/relative).resolve()
        if not path.is_relative_to(folder) or file_hash(path)!=expected['sha256']:raise ValueError('backup_integrity_failure')
        if path.suffix=='.sqlite3':
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as c:
                if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('sqlite_integrity_failure')
    return {'status':'passed','files':len(manifest['files'])}


def drill(folder):
    verify(folder)
    with tempfile.TemporaryDirectory(prefix='qv-research-restore-') as temporary:
        restored=Path(temporary)/'restored';shutil.copytree(folder,restored)
        return {**verify(restored),'restored_to_isolated_directory':True,'production_writes':False}


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('action',choices=('backup','verify','drill'));p.add_argument('path',type=Path);p.add_argument('--source',type=Path,default=Path(__file__).resolve().parents[1]/'log');a=p.parse_args()
    result=create(a.source,a.path) if a.action=='backup' else verify(a.path) if a.action=='verify' else drill(a.path)
    print(json.dumps(result))
