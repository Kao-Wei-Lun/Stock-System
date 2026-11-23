"""Publish verified archive bundles and report their age without reading dumps."""
import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from isolated_io import run_io
from mysql_backup import latest_backup_status
from opportunity_queue import save_json
from research_backup import create, verify, drill
from stock_bar_time import TZ


def latest_research_backup(folder,now=None):
    now=now or datetime.now(timezone.utc)
    receipts=sorted(Path(folder).glob('????-??-??/verification.json'),reverse=True)
    if not receipts:
        return {'status':'warning','healthy':False,'scope':'research','reason':'backup_missing'}
    try:
        receipt=json.loads(receipts[0].read_text(encoding='utf-8'))
        manifest=receipts[0].parent/'manifest.json'
        age=(now-datetime.fromisoformat(receipt['verified_at'])).total_seconds()/3600
        healthy=manifest.is_file() and receipt['status']=='passed' and 0<=age<=96
        return {'status':'healthy' if healthy else 'warning','healthy':healthy,'scope':'research',
                'date':receipt['closed_day'],'age_hours':round(age,2),'file_count':receipt['files'],
                'verified_at':receipt['verified_at'],'restore_drill':receipt.get('restore_drill')}
    except (OSError,ValueError,KeyError,TypeError):
        return {'status':'warning','healthy':False,'scope':'research','reason':'invalid_backup_receipt'}


class EvidenceBackupSchedule:
    def __init__(self,root,mysql_dir,market_backup):
        self.root=Path(root)
        self.folder=self.root/'backups'/'research'
        self.mysql_dir=mysql_dir
        self.market_backup=market_backup

    def health(self):
        return {'market_history':latest_backup_status(self.mysql_dir,scope='market-history',max_age_hours=168),
                'research_evidence':latest_research_backup(self.folder)}

    def _publish(self,day):
        destination=self.folder/day
        if destination.exists():
            return
        receipts=sorted(self.folder.glob('????-??-??/verification.json'),reverse=True)
        previous=receipts[0].parent if receipts else None
        self.folder.mkdir(parents=True,exist_ok=True)
        with TemporaryDirectory(prefix='.building-',dir=self.folder) as staging:
            partial = Path(staging)/day
            create(self.root/'log',partial,runtime=self.root/'.runtime',closed_day=day,previous=previous)
            date=datetime.fromisoformat(day)
            result=drill(partial) if date.weekday()==4 or previous is None else verify(partial,deep=False)
            if not result['files']:
                raise ValueError('empty_research_backup')
            save_json(partial/'verification.json',{'status':result['status'],'files':result['files'],
                      'closed_day':day,'verified_at':datetime.now(timezone.utc).isoformat(),
                      'restore_drill':result if result.get('restored_to_isolated_directory') else None})
            partial.rename(destination)

    async def tick(self,now=None):
        from tw_trading_calendar import calendar

        now=now or datetime.now(TZ)
        if now.time()<time(21) or calendar.session(now.date())['status']!='open':
            return {'status':'waiting'}
        day=now.date().isoformat()
        await run_io('evidence-backup',self._publish,day)
        health=await run_io('evidence-backup',self.health)
        if not health['market_history']['healthy']:
            await run_io('evidence-backup',self.market_backup,now.date()-timedelta(days=6),now.date())
        return {'status':'ready','date':day}
