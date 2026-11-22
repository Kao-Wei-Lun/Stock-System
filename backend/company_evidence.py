"""Official company evidence archive. Publication time is never inferred from revenue month."""
import asyncio
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import ssl
import urllib.request
from stock_bar_time import TZ, instant
from opportunity_queue import save_json

SOURCES = {
    'twse_revenue':('https://openapi.twse.com.tw/v1/opendata/t187ap05_L','.TW','revenue'),
    'tpex_revenue':('https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O','.TWO','revenue'),
    'twse_announcements':('https://openapi.twse.com.tw/v1/opendata/t187ap04_L','.TW','announcement'),
    'tpex_announcements':('https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O','.TWO','announcement'),
}


def roc_date(value):
    digits=re.sub(r'\D','',str(value))
    if len(digits)==7: digits=str(int(digits[:3])+1911)+digits[3:]
    return datetime.strptime(digits,'%Y%m%d').date().isoformat()


def parse(payload, source, fetched_at):
    url,suffix,kind=SOURCES[source]
    if not isinstance(payload,list):raise ValueError('官方資料格式不符')
    result=[]
    for raw in payload:
        row={k.strip():v for k,v in raw.items()}
        code=str(row.get('公司代號') or row.get('SecuritiesCompanyCode') or '').strip()
        if not re.fullmatch(r'\d{4}',code):continue
        period=row.get('資料年月')
        published=None
        if kind=='announcement':
            day=roc_date(row['發言日期']);clock=str(row['發言時間']).strip()
            if ':' not in clock: clock=':'.join([clock.zfill(6)[i:i+2] for i in (0,2,4)])
            published=instant(day+'T'+clock+'+08:00').isoformat()
            title=str(row.get('主旨') or '')
            if not title:raise ValueError('官方公告缺主旨')
        else:
            if not period or '營業收入-當月營收' not in row:raise ValueError('官方營收缺必要欄位')
            title=f'{period} 月營收資料'
        key=hashlib.sha256(json.dumps(row,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        result.append({'ticker':code+suffix,'kind':kind,'title':title,'source':source,'source_url':url,
                       'published_at':published,'available_at':fetched_at,'fetched_at':fetched_at,
                       'data_period':period,'publication_note':'官方發言日期時間' if published else '未提供原始公告時間；以首次取得時間作可知上界',
                       'sector':row.get('產業別'),'raw':row,'evidence_id':key})
    if payload and not result:raise ValueError('官方資料無可辨識普通股')
    return result


class CompanyEvidenceService:
    def __init__(self, folder):
        self.folder=Path(folder)/'company_evidence';self.lock=asyncio.Lock()

    async def refresh(self):
        if self.lock.locked():return 0
        async with self.lock:
            now=datetime.now(TZ); current=self.folder/'latest.json'
            old=json.loads(current.read_text(encoding='utf-8')) if current.exists() else {}
            if old.get('checked_at') and (now-instant(old['checked_at'])).total_seconds()<1800:return 0
            known={i['evidence_id']:i for i in old.get('items',[])}
            items=[];statuses=[]
            def fetch(url):
                context=ssl.create_default_context();context.verify_flags &= ~ssl.VERIFY_X509_STRICT
                with urllib.request.urlopen(url,context=context,timeout=15) as response:return json.load(response)
            for source,(url,_,_) in SOURCES.items():
                try:
                    from isolated_io import run_io
                    payload=await run_io('official-data',fetch,url)
                    rows=parse(payload,source,now.isoformat())
                    for r in rows:
                        if r['evidence_id'] in known:r['available_at']=known[r['evidence_id']]['available_at']
                    items+=rows;statuses.append({'source':source,'status':'available','count':len(rows),'source_url':url})
                except Exception as exc:
                    statuses.append({'source':source,'status':'failed','error_type':type(exc).__name__,'source_url':url})
                    items += [i for i in old.get('items',[]) if i['source']==source]
            value={'checked_at':now.isoformat(),'items':items,'sources':statuses}
            save_json(self.folder/f"snapshot_{now.strftime('%Y%m%dT%H%M%S%f')}.json",value)
            save_json(current,value)
            return len(items)

    def read(self, cutoff):
        cutoff=instant(cutoff)
        paths=sorted(self.folder.glob('snapshot_*.json'),reverse=True)
        for path in paths:
            value=json.loads(path.read_text(encoding='utf-8'))
            if instant(value['checked_at'])>cutoff:continue
            value['items']=[i for i in value['items'] if instant(i['available_at'])<=cutoff and (not i['published_at'] or instant(i['published_at'])<=cutoff)]
            value['status']='stale' if cutoff-instant(value['checked_at'])>timedelta(days=2) else 'available'
            return value
        return {'status':'unavailable','items':[],'sources':[],'notice':'截止前沒有封存的官方公司資料；不可用今天快照冒充歷史。'}
