"""Content-addressed gzip evidence with a durable index; never deletes hot rows."""
import gzip
import json
from pathlib import Path
import sqlite3
import uuid
from stock_minute_dataset import encoded,digest


class MinuteArchive:
    def __init__(self,folder):self.folder=Path(folder);self.index=self.folder/'index.sqlite3'
    def connect(self,write=False):
        if not write and not self.index.exists():return None
        if write:self.folder.mkdir(parents=True,exist_ok=True)
        c=sqlite3.connect(str(self.index) if write else self.index.resolve().as_uri()+'?mode=ro',uri=not write,timeout=5)
        if write:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute('CREATE TABLE IF NOT EXISTS observations(identity TEXT PRIMARY KEY,ticker TEXT,bar_start TEXT,blob TEXT)')
            c.execute('CREATE INDEX IF NOT EXISTS archived_times ON observations(ticker,bar_start,identity)')
        return c
    def save(self,rows):
        if not rows:return 0
        c=self.connect(True)
        try:
            c.execute('BEGIN IMMEDIATE')
            new=[r for r in rows if r.get('availability_status')=='known' and not c.execute('SELECT 1 FROM observations WHERE identity=?',(r['observation_id'],)).fetchone()]
            if not new:c.rollback();return 0
            value={'schema_version':'minute-archive-v1','rows':new};key=digest(value);folder=self.folder/'blobs'/key[:2];folder.mkdir(parents=True,exist_ok=True)
            path=folder/(key+'.json.gz')
            if not path.exists():
                temp=folder/(key+'.'+uuid.uuid4().hex+'.tmp')
                temp.write_bytes(gzip.compress(encoded(value).encode('utf-8'),mtime=0))
                restored=json.loads(gzip.decompress(temp.read_bytes()))
                if digest(restored)!=key:raise ValueError('archive_hash_mismatch')
                temp.replace(path)
            c.executemany('INSERT OR IGNORE INTO observations VALUES (?,?,?,?)',[(r['observation_id'],r['ticker'],r['bar_start'],key) for r in new]);c.commit();return len(new)
        except BaseException:c.rollback();raise
        finally:c.close()
    def read(self,ticker,start,end,limit=10000,after=None):
        c=self.connect()
        if c is None:return []
        args=[ticker,start,end];clause=''
        if after:
            clause=' AND (bar_start>? OR (bar_start=? AND identity>?))';args.extend([after[0],after[0],after[1]])
        args.append(min(10000,max(1,limit)))
        try:refs=c.execute('SELECT identity,blob FROM observations WHERE ticker=? AND bar_start>=? AND bar_start<?'+clause+' ORDER BY bar_start,identity LIMIT ?',args).fetchall()
        finally:c.close()
        wanted={r[0] for r in refs};result=[]
        for key in sorted({r[1] for r in refs}):
            value=json.loads(gzip.decompress((self.folder/'blobs'/key[:2]/(key+'.json.gz')).read_bytes()))
            if digest(value)!=key:raise ValueError('archive_hash_mismatch')
            result.extend(r for r in value['rows'] if r['observation_id'] in wanted)
        return sorted(result,key=lambda r:(r['bar_start'],r['observation_id']))
