"""Verified total-return reference series, separate from portfolio cash flows."""
from datetime import date,datetime,timedelta,timezone
import hashlib
import json
import math
from pathlib import Path
import threading
import requests
from tw_trading_calendar import calendar

ROOT=Path(__file__).resolve().parents[1]/'.runtime'/'benchmarks'
LOCK=threading.RLock()
IDENTIFIER='twse_taiex_total_return'
TITLE='發行量加權股價報酬指數'


def atomic(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False),encoding='utf-8');temp.replace(path)


def parse_month(payload,month):
    if str(payload.get('stat')).upper()!='OK' or TITLE not in payload.get('title','') or payload.get('date')!=month.strftime('%Y%m01'):
        raise ValueError('來源非指定月份的含息報酬指數')
    if len(payload.get('fields',[]))!=2 or payload['fields'][1]!=TITLE:raise ValueError('報酬指數欄位不符')
    result={}
    for row in payload.get('data',[]):
        y,m,d=map(int,row[0].split('/'));day=date(y+1911,m,d);value=float(row[1].replace(',',''))
        if day.year!=month.year or day.month!=month.month or day>date.today() or not math.isfinite(value) or value<=0 or str(day) in result:raise ValueError('報酬指數日期／數值無效')
        result[str(day)]=value
    if not result:raise ValueError('報酬指數月份無資料')
    return result


def refresh_month(month,root=None):
    root=Path(root or ROOT);month=date.fromisoformat(str(month)).replace(day=1)
    if month>date.today() or month<date(2003,1,1):raise ValueError('不支援的月份')
    url=f'https://www.twse.com.tw/indicesReport/MFI94U?response=json&date={month:%Y%m01}'
    response=requests.get(url,timeout=20);response.raise_for_status()
    values=parse_month(response.json(),month)
    artifact={'id':IDENTIFIER,'name':TITLE,'currency':'TWD','total_return':True,'source':url,
              'retrieved_at':datetime.now(timezone.utc).isoformat(),'raw_sha256':hashlib.sha256(response.content).hexdigest(),'values':values}
    with LOCK:atomic(root/f'{month:%Y-%m}.json',artifact)
    return {'month':str(month),'count':len(values),'source':url}


def settings(root=None):
    root=Path(root or ROOT)
    try:selected=json.loads((root/'selection.json').read_text(encoding='utf-8'))['id']
    except (OSError,ValueError,KeyError):selected=None
    return {'selected':selected,'available':[{'id':IDENTIFIER,'name':TITLE,'currency':'TWD'}],
            'months':[p.stem for p in sorted(root.glob('????-??.json'))],
            'notice':'台灣上市股市含息參考，不代表海外資產或個人策略的風險相同。'}


def select(identifier,root=None):
    if identifier not in (None,IDENTIFIER):raise ValueError('未知基準')
    with LOCK:atomic(Path(root or ROOT)/'selection.json',{'id':identifier})


def comparison(series,twr,currency,root=None):
    root=Path(root or ROOT)
    out={'benchmark_total_return_pct':None,'excess_return_pp':None,'benchmark_status':'unavailable'}
    if settings(root)['selected']!=IDENTIFIER:return {**out,'benchmark_reason':'尚未選擇含息基準'}
    out['benchmark_name']=TITLE
    if currency!='TWD' or len(series)<2 or twr is None:return {**out,'benchmark_reason':'幣別不符或資產調整報酬不可用'}
    values={};sources=[]
    try:
        for p in sorted(root.glob('????-??.json')):
            data=json.loads(p.read_text(encoding='utf-8'))
            if data['id']!=IDENTIFIER or data['currency']!='TWD' or data['total_return'] is not True:raise ValueError()
            values.update(data['values']);sources.append(data['source'])
        boundaries=[]
        for point in (series[0],series[-1]):
            day=date.fromisoformat(point['date']);original=day
            # Missing open-session values must not be silently forward-filled.
            while str(day) not in values:
                if calendar.session(day)['status']!='closed' or (original-day).days>20:raise ValueError()
                day-=timedelta(days=1)
            boundaries.append((str(day),float(values[str(day)])))
        if boundaries[0][0]>=boundaries[1][0] or any(not math.isfinite(v) or v<=0 for _,v in boundaries):raise ValueError()
        result=(boundaries[1][1]/boundaries[0][1]-1)*100
        return {**out,'benchmark_status':'available','benchmark_total_return_pct':round(result,4),
                'excess_return_pp':round(twr-result,4),'benchmark_start':boundaries[0][0],'benchmark_end':boundaries[1][0],
                'benchmark_sources':sources,'benchmark_reason':'同期間資產TWR減含息指數報酬（百分點）；非風險調整後alpha。休市日使用前一有效收盤。'}
    except (OSError,ValueError,KeyError,TypeError):return {**out,'benchmark_reason':'基準起訖資料缺漏或格式無效，沒有補造報酬'}


def attach(report):
    summary=report.get('summary',{})
    values=comparison(report.get('series',[]),summary.get('twr_pct'),report.get('base_currency'))
    summary.update(values)
    if values['benchmark_status']=='available':
        summary['return_warnings']=[w for w in summary.get('return_warnings',[]) if '尚未提供含息基準序列' not in w]
    return report
