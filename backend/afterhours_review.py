from flow_archive_io import read_json as archive_read, files as archive_files, exists as archive_exists, stat as archive_stat
"""Cutoff-safe daily and multi-session review; no provider calls or repairs."""
from datetime import date, timedelta
from functools import lru_cache
import json
from pathlib import Path
from flow_review import FlowReview
from flow_daily_review import session_summary
from research_clock import review_eligible
from stock_minute_dataset import aware,digest
from tw_trading_calendar import calendar


@lru_cache(maxsize=2048)
def _read(path,mtime,size):
    return archive_read(path)


def read(path):
    stat=archive_stat(path);return _read(str(path),stat.st_mtime_ns,stat.st_size)


def frames(folder,category,day,cutoff,basis):
    output=[]
    latest_name=aware(cutoff).strftime('%H%M')
    for path in archive_files(Path(folder)/category/day,'[0-9][0-9][0-9][0-9].json'):
        if path.stem > latest_name:
            continue
        value=read(path)
        if review_eligible(value,cutoff,basis):output.append(value)
    return output


def eligible_signals(folder,day,cutoff,basis):
    path=Path(folder)/'flow_activity'/f'signals_{day}.json'
    if not path.exists():return []
    cutoff=aware(cutoff)
    result=[]
    for item in read(path).get('signals',[]):
        if aware(item['confirmed_at'])>cutoff:continue
        if basis=='as_observed' and (item.get('availability_status')!='known' or not item.get('available_at') or aware(item['available_at'])>cutoff):continue
        result.append(item)
    return result


def events(folder,day,cutoff,basis):
    signals=eligible_signals(folder,day,cutoff,basis)
    if not signals:
        return []
    tickers={item['ticker'] for item in signals}
    controls=[]
    for frame in frames(folder,'flow_activity',day,cutoff,basis):
        rows={}
        for row in frame.get('items',[]):
            if row['ticker'] in tickers:
                # Preserve the first observation if a legacy frame contains duplicates.
                rows.setdefault(row['ticker'],row)
        controls.append((aware(frame['as_of']),rows))
    result=[]
    for item in signals:
        confirmed_at=aware(item['confirmed_at'])
        last=None;seconds=longest=run=missing=0;first_price=item.get('price');last_price=None
        for observed_at,rows in controls:
            if observed_at<confirmed_at:continue
            row=rows.get(item['ticker'])
            if not row or not row.get('source_end'):
                missing+=1;last=None;run=0;continue
            gap=(aware(row['source_end'])-aware(last['source_end'])).total_seconds() if last else None
            if gap is not None and gap>95:missing+=max(1,int(gap//60)-1)
            if last and last.get('hot') and row.get('hot') and 0<gap<=95:
                seconds+=gap;run+=gap;longest=max(longest,run)
            else:run=0
            if row.get('price') and row['price']>0:last_price=row['price']
            last=row
        result.append({**item,'observed_hot_minutes':seconds/60,'longest_continuous_minutes':longest/60,
                       'missing_followup_samples':missing,'followup_status':'followup_unknown' if missing or last is None else 'observed',
                       'latest_observed_hot':last.get('hot') if last else None,
                       'observed_price_change_pct':100*(last_price/first_price-1) if first_price and last_price else None})
    return result


def activity_labels(samples):
    """Samples newest first, each representing the same source-time window."""
    if not samples or any(s.get('quality')!='available' for s in samples):return ['資料不足']
    ratios=[s['ratio'] for s in samples];labels=[]
    if len(samples)>=4 and samples[0]['confirmed'] and all(not s['confirmed'] for s in samples[1:4]):labels.append('新出現')
    if len(samples)>=3 and all(s['confirmed'] for s in samples[:3]):labels.append('連續活躍')
    if len(ratios)>=3 and ratios[0]>=2 and ratios[0]>ratios[1]>ratios[2]:labels.append('逐日增強')
    if len(ratios)>=2 and ratios[1]>=2 and ratios[0]<2:labels.append('熱度消退')
    if ratios[0]>=2 and samples[0].get('price_change_pct') is not None and samples[0]['price_change_pct']<=0:labels.append('放量滯漲')
    return labels


def daily_review(folder,day,cutoff,*,basis='as_observed',days=5,instrument_type='stock',shared=None):
    end=aware(cutoff)
    if str(end.date())!=day or days not in (3,5):raise ValueError('invalid_review_range')
    shared = {} if shared is None else shared

    def load_once(key,read):
        if key not in shared:
            shared[key] = read()
        return shared[key]

    review_frames=load_once(('daily',day,end,basis),lambda:frames(folder,'flow_daily',day,end,basis))
    if instrument_type!='stock':
        review_frames=[{**f,'windows':{**f['windows'],'5':{**f['windows'].get('5',{}),
            'sectors':[r for r in f['windows'].get('5',{}).get('all_sectors',[]) if r.get('instrument_type')==instrument_type]}}} for f in review_frames]
    session=session_summary(review_frames,day,end,instrument_type)
    observed_events=events(folder,day,end,basis) if instrument_type=='stock' else []
    dates=[];current=date.fromisoformat(day)
    for _ in range(30):
        state=calendar.session(current)['status']
        if state=='unknown':break
        if state=='open':dates.append(str(current))
        if len(dates)==days:break
        current-=timedelta(days=1)
    samples=[];service=FlowReview(folder)
    comparison_clock=min(end,end.replace(hour=13,minute=25,second=0,microsecond=0))
    for d in dates:
        point=comparison_clock.replace(year=int(d[:4]),month=int(d[5:7]),day=int(d[8:10]))
        frame=load_once(('snapshot',d,point,basis),lambda:service.snapshot(d,point,basis))
        items={r['ticker']:r for r in frame.get('windows',{}).get('5',{}).get('items',[]) if r.get('instrument_type')==instrument_type}
        confirmed={r['ticker'] for r in eligible_signals(folder,d,point,basis)} if instrument_type=='stock' else set()
        samples.append((d,items,confirmed,frame.get('review_valid',False),frame.get('classification_version','legacy-v1')))
    versions={v for _,items,_,_,v in samples if items}
    tickers=sorted({t for _,items,_,_,_ in samples for t in items});comparison=[]
    for ticker in tickers:
        values=[]
        for d,items,confirmed,valid,version in samples:
            row=items.get(ticker,{});h=row.get('same_time_history',{})
            values.append({'date':d,'ratio':h.get('ratio'),'classification_version':version,'quality':'available' if len(versions)==1 and valid and h.get('status')=='available' and h.get('ratio') is not None and h.get('sample_count',0)>=5 and (h.get('median_amount') or 0)>=200000 else 'unknown',
                           'confirmed':ticker in confirmed,'price_change_pct':row.get('price_change_pct')})
        comparison.append({'ticker':ticker,'samples':values,'labels':activity_labels(values),'rule_version':'afterhours-comparison-v1'})
    result={'schema_version':'afterhours-review-v1','date':day,'cutoff':end.isoformat(),'basis':basis,'instrument_type':instrument_type,
            'status':'available' if review_frames else 'unavailable','session_summary':session,
            'events':observed_events,'comparison':comparison,'sample_dates':dates,
            'notice':'只描述已封存時段；時間加權占比不是全日成交額占比。缺資料不代表熱度消失，成交額不是淨流入。'}
    result['data_revision']=digest(result)
    return result
