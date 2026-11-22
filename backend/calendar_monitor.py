"""Official calendar maintenance and explicit closure-news monitoring."""
import asyncio
from datetime import date,datetime,timedelta
import hashlib
import json
from pathlib import Path
import re
import threading
from zoneinfo import ZoneInfo
import requests
from tw_trading_calendar import parse_annual,ROOT

DIRECTORY=ROOT/'.runtime'/'calendar-maintenance'
NEWS_URL='https://www.twse.com.tw/rwd/zh/news/newsList?limit=100'
TZ=ZoneInfo('Asia/Taipei')
LOCK=threading.Lock()


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8');tmp.replace(path)


def parse_notices(payload,today):
    if str(payload.get('stat')).lower()!='ok' or not isinstance(payload.get('data'),list) or not payload['data']:raise ValueError('官方公告清單不可用')
    closures={};review=[]
    for row in payload['data']:
        if not isinstance(row,list) or len(row)<4:raise ValueError('官方公告格式改變')
        title=str(row[1]);stamp=re.fullmatch(r'(\d{3})年(\d{1,2})月(\d{1,2})日',str(row[2]))
        if not stamp:raise ValueError('官方公告缺日期')
        published=date(int(stamp[1])+1911,int(stamp[2]),int(stamp[3]))
        if not today-timedelta(days=7)<=published<=today:continue
        if not re.search('休市|停止交易|颱風|天然災害',title):continue
        # Only an explicit whole-market one-day closure can change the calendar.
        match=re.fullmatch(r'臺灣證券交易所集中交易市場(\d{3,4})年(\d{1,2})月(\d{1,2})日休市一天',title.strip())
        if match:
            y=int(match[1]);day=date(y+1911 if y<1911 else y,int(match[2]),int(match[3]))
            if today-timedelta(days=7)<=day<=today+timedelta(days=7):
                closures[str(day)]={'status':'closed','reason':title,'source':NEWS_URL,'notice_id':str(row[3])}
        else:review.append({'title':title,'published':str(published),'notice_id':str(row[3]),'source':NEWS_URL})
    return closures,review


def refresh(directory=None,now=None):
    folder=Path(directory or DIRECTORY);now=now or datetime.now(TZ);today=now.date()
    with LOCK:
        prior=status(folder);result={**prior,'checked_at':now.isoformat(),'status':'unavailable',
            'notice':'依官方公告監測；明確單日全市場休市自動納入，其餘須核實。'}
        if prior.get('annual_checked_date')!=str(today):
            annual=[]
            for year in (today.year,today.year+1):
                url=f'https://www.twse.com.tw/holidaySchedule/holidaySchedule?response=json&queryYear={year}'
                try:
                    response=requests.get(url,timeout=15);response.raise_for_status();parse_annual(response.json(),year)
                    raw=response.content;directory=folder/'annual';directory.mkdir(parents=True,exist_ok=True)
                    tmp=directory/f'twse_{year}.tmp';tmp.write_bytes(raw);tmp.replace(directory/f'twse_{year}.json')
                    write(directory/f'twse_{year}.meta.json',{'source':url,'retrieved_at':now.isoformat(),'sha256':hashlib.sha256(raw).hexdigest()})
                    annual.append({'year':year,'status':'verified'})
                except Exception as exc:annual.append({'year':year,'status':'unavailable','error_type':type(exc).__name__})
            result.update(annual=annual,annual_checked_date=str(today))
        try:
            response=requests.get(NEWS_URL,timeout=15);response.raise_for_status()
            closures,review=parse_notices(response.json(),today)
            acknowledged=prior.get('acknowledged',{})
            review=[r for r in review if r['notice_id'] not in acknowledged]
            old=folder/'closures.json'
            saved=json.loads(old.read_text(encoding='utf-8')) if old.exists() else {}
            saved.update(closures);write(old,saved)
            result.update(status='review_required' if review else 'available',last_success_at=now.isoformat(),review=review,closure_count=len(saved),error_type=None)
            write(folder/'latest-news.json',{'source':NEWS_URL,'retrieved_at':now.isoformat(),'payload':response.json()})
        except Exception as exc:result['error_type']=type(exc).__name__
        write(folder/'status.json',result)
        return result


def status(directory=None):
    try:return json.loads((Path(directory or DIRECTORY)/'status.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):return {'status':'not_checked','notice':'官方公告尚未檢查，無法確認臨時異動。'}


async def refresh_async():
    from isolated_io import run_io
    return await run_io('calendar', refresh)


def confirm_notice(notice_id,day,decision,directory=None,overrides=None):
    """Explicit user confirmation of an observed official notice, with audit."""
    from tw_trading_calendar import OVERRIDES
    folder=Path(directory or DIRECTORY);path=Path(overrides or OVERRIDES)
    if decision not in ('open','closed'):raise ValueError('需明確開市或休市')
    with LOCK:
        current=status(folder)
        item=next((r for r in current.get('review',[]) if r['notice_id']==notice_id),None)
        if item is None:raise ValueError('沒有待核實的官方公告')
        if not date.fromisoformat(item['published'])<=day<=date.fromisoformat(item['published'])+timedelta(days=7):raise ValueError('日期超出公告核實範圍')
        existing=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        existing[str(day)]={'status':decision,'reason':'人工核實：'+item['title'],'source':item['source']}
        write(path,existing)
        current.setdefault('acknowledged',{})[notice_id]={'date':str(day),'decision':decision,'confirmed_at':datetime.now(TZ).isoformat()}
        current['review']=[r for r in current['review'] if r['notice_id']!=notice_id]
        current['status']='review_required' if current['review'] else 'available'
        write(folder/'status.json',current)
        return current
