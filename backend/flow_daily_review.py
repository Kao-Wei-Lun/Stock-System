"""Cutoff-safe session summaries; overlapping turnover windows are not summed."""
from collections import defaultdict
from datetime import timedelta
import json
from capital_flow import finite
from stock_bar_time import instant


def session_summary(frames, day, cutoff, instrument_type='stock'):
    end=instant(cutoff)
    close=end.replace(hour=13,minute=30,second=0,microsecond=0)
    opening=end.replace(hour=9,minute=0,second=0,microsecond=0)
    target=min(end,close);expected=max(0,(target-opening).total_seconds())
    weighted=defaultdict(lambda:{'seconds':0,'weighted_share':0,'maximum_top1_pct':None,'samples':0})
    observed=0;previous=None;valid_samples=0
    for frame in frames:
        part=frame.get('windows',{}).get('5',{})
        cutoffs=frame.get('source_cutoffs',{})
        if not part.get('sectors') or not part.get('cross_market_aligned') or not all(cutoffs.get(m) for m in ('TSE','OTC')):
            previous=None;continue
        times={m:instant(cutoffs[m]) for m in ('TSE','OTC')}
        if any(str(t.date())!=day or t>end for t in times.values()):
            previous=None;continue
        valid_samples+=1
        if previous:
            old_times,old_sectors=previous
            deltas=[(times[m]-old_times[m]).total_seconds() for m in times]
            if all(0<d<=95 for d in deltas):
                seconds=max(0,(min(*times.values(),target)-max(*old_times.values(),opening)).total_seconds())
                observed+=seconds
                for row in part['sectors']:
                    old=old_sectors.get(row['sector'])
                    if row.get('instrument_type')!=instrument_type or not old or not finite(row.get('share_pct')) or not finite(old.get('share_pct')):continue
                    value=weighted[row['sector']];value['seconds']+=seconds
                    value['weighted_share']+=(row['share_pct']+old['share_pct'])/2*seconds
                    value['samples']+=1
                    concentrations=[r.get('top1_pct') for r in (row,old) if finite(r.get('top1_pct'))]
                    if concentrations:value['maximum_top1_pct']=max(*concentrations,value['maximum_top1_pct'] or 0)
        previous=(times,{r['sector']:r for r in part['sectors'] if r.get('instrument_type')==instrument_type})
    sectors=[{'sector':sector,'instrument_type':instrument_type,'observed_minutes':round(v['seconds']/60,2),
        'weighted_share_pct':v['weighted_share']/v['seconds'],'samples':v['samples'],'maximum_top1_pct':v['maximum_top1_pct']}
        for sector,v in weighted.items() if v['seconds']>0]
    return {'status':'available' if observed else 'insufficient_evidence','valid_samples':valid_samples,
        'observed_minutes':round(observed/60,2),'expected_minutes':round(expected/60,2),
        'coverage_pct':observed/expected*100 if expected else None,
        'sectors':sorted(sectors,key=lambda r:-r['weighted_share_pct']),
        'notice':'時間加權占比僅描述有連續採樣的期間；不是全日成交額占比。缺口不補值，不加總重疊五分鐘成交額。'}


def activity_summary(folder, day, cutoff, prices):
    end=instant(cutoff);root=folder/'flow_activity';path=root/f'signals_{day}.json'
    if not path.exists():return {'status':'unavailable','events':[],'notice':'尚無異常活躍度觀察封存。'}
    events=[r for r in json.loads(path.read_text(encoding='utf-8')).get('signals',[]) if instant(r['confirmed_at'])<=end]
    frames=[]
    for file in sorted((root/day).glob('*.json')):
        value=json.loads(file.read_text(encoding='utf-8'))
        if instant(value['as_of'])<=end and all(instant(t)<=end for t in value.get('source_cutoffs',{}).values()):
            frames.append(value)
    output=[]
    for event in events:
        start=instant(event['first_seen_at']);observations=[];missing=0
        for frame in frames:
            if instant(frame['as_of'])<start:continue
            found=next((r for r in frame['items'] if r['ticker']==event['ticker'] and r.get('source_end') and instant(r['source_end'])<=end),None)
            if found:observations.append(found)
            elif instant(frame['as_of'])>=instant(event['confirmed_at']):missing+=1
        total=longest=run=0;prior=None
        for row in observations:
            delta=(instant(row['source_end'])-instant(prior['source_end'])).total_seconds() if prior else None
            if prior and prior['hot'] and row['hot'] and delta is not None and 0<delta<=95:
                total+=delta;run+=delta;longest=max(longest,run)
            else:run=0
            prior=row
        price=prices.get(event['ticker'],{})
        valid_price=finite(price.get('price'),.000001) and price.get('source_at') and instant(event['confirmed_at'])-instant(price['source_at'])<=timedelta(seconds=180)
        change=(price['price']/event['price']-1)*100 if valid_price and finite(event.get('price'),.000001) else None
        output.append({**event,'observed_hot_minutes':round(total/60,2),'longest_continuous_minutes':round(longest/60,2),
            'missing_followup_samples':missing,'latest_price':price.get('price') if valid_price else None,
            'latest_price_at':price.get('source_at') if valid_price else None,'observed_price_change_pct':change,
            'latest_observed_hot':observations[-1]['hot'] if observations else None,
            'followup_notice':'價格比較截至所列來源時刻；缺口及離榜不判定失敗，不代表可成交報酬。'})
    return {'status':'available','events':output,'sample_count':len(frames),
        'notice':'每次三連續確認事件獨立保存；熱度分鐘依實際相鄰採樣估計，重複事件期間可能重疊，不能相加。'}
