"""All-universe descriptive watch candidates, never inferred trade executions."""
from datetime import datetime,timedelta,time
import json
from pathlib import Path
from market_breadth import stock_candidate,_quote_reason,TZ
from tw_trading_calendar import calendar


def discover(universe,snapshots,now,limit=50):
    now=now.astimezone(TZ);day=str(now.date())
    result={'version':'snapshot-discovery-v1','date':day,'as_of':now.isoformat(),'status':'unavailable','items':[],
            'valid_sample_count':0,'notice':'全名冊快照中的觀察候選，依來源成交量排序；漲幅1%至7%僅為固定研究篩選，沒有突破確認或勝率保證。未驗證分鐘與多日條件，不產生買賣指令。'}
    if calendar.session(day)['status']!='open' or now.time().replace(tzinfo=None)<time(9):return result
    try:prior=calendar.previous_or_same(now.date()-timedelta(days=1))
    except ValueError:prior=None
    members={};duplicates=set()
    for row in universe or []:
        ticker=row.get('ticker');market=row.get('market')
        if stock_candidate(row,market,universe=True) and str(row.get('latest_snapshot_date')) in {day,prior}:
            if ticker in members:duplicates.add(ticker)
            members[ticker]=row
    seen=set();candidates={}
    for market in ('TSE','OTC'):
        payload=snapshots.get(market) or {}
        if payload.get('date')!=day or payload.get('market')!=market:continue
        for quote in payload.get('data') or []:
            ticker=quote.get('ticker')
            if ticker in seen:
                candidates.pop(ticker,None);duplicates.add(ticker);continue
            seen.add(ticker)
            if ticker in duplicates or ticker not in members or not stock_candidate(quote,market) or _quote_reason(quote,now):continue
            candidates[ticker]=quote
    valid=[q for t,q in candidates.items() if t not in duplicates]
    result['valid_sample_count']=len(valid)
    selected=sorted((q for q in valid if 1<=float(q['change_pct'])<=7),key=lambda q:(-float(q['volume']),q['ticker']))
    result.update(status='available' if valid else 'unavailable',eligible_count=len(selected))
    for q in selected[:limit]:
        result['items'].append({'ticker':q['ticker'],'name':q.get('name'),'sector':members[q['ticker']].get('sector') or '未分類',
            'price':q['price'],'change_pct':q['change_pct'],'volume':q['volume'],'quote_timestamp':q['quote_timestamp'],
            'signal_status':'watch_only','actionable_observation':False,'reason':'當日漲幅介於1%至7%；依來源成交量排序，待多日與分鐘確認'})
    return result


def save_discovery(log_dir,result):
    folder=Path(log_dir)/'market_discovery';folder.mkdir(parents=True,exist_ok=True)
    history=[]
    for p in sorted(folder.glob('signals_????-??-??.json'),reverse=True):
        if p.stem[-10:]>=result['date']:continue
        try:
            value=json.loads(p.read_text(encoding='utf-8'))
            if value.get('date')==p.stem[-10:] and value.get('status')=='available':history.append(value)
        except (OSError,ValueError):continue
        if len(history)==5:break
    result['historical_sample_dates']=[h['date'] for h in history]
    for row in result['items']:
        row['previous_seen_dates']=[h['date'] for h in history if any(r.get('ticker')==row['ticker'] for r in h.get('items',[]))]
    path=folder/f"signals_{result['date']}.json";temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),encoding='utf-8');temp.replace(path)
    return result
