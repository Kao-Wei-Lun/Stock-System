"""Independent abnormal-activity watch events with source-time persistence."""
from pathlib import Path
from datetime import timedelta, datetime
import hashlib
import json
from capital_flow import finite, NOTICE
from stock_bar_time import instant
from opportunity_queue import save_json

VERSION='stock-abnormal-activity-v1'
RULES={'ratio_min':2,'minimum_days':5,'minimum_amount':1000000,'minimum_baseline':200000,
       'consecutive_samples':3,'cooldown_minutes':30,'minimum_classified_pct':80}


def side_pressure(window, now):
    """Same denominator throughout: source volume OR verified estimated amount."""
    unknown={'status':'unknown','label':'買賣力道未知','imbalance_pct':None}
    if window.get('status')!='available' or not window.get('end'):
        return unknown
    if not 0<=(instant(now)-instant(window['end'])).total_seconds()<=10:
        return {**unknown,'label':'買賣力道已過期'}
    coverage=window.get('classified_pct')
    if not finite(coverage) or not 80<=coverage<=100:
        return {**unknown,'label':'成交側別分類不足'}
    method=window.get('method')
    if method=='provider_cumulative_volume':
        buy,sell,total=window.get('at_ask'),window.get('at_bid'),window.get('volume')
        basis='來源內外盤量'
    elif method=='quote_rule_estimate' and window.get('unit_verified'):
        amounts=window.get('amounts') or {}
        buy,sell=amounts.get('buy_estimate'),amounts.get('sell_estimate')
        unknown_amount=amounts.get('unknown')
        if not all(finite(v) for v in (buy,sell,unknown_amount)):
            return unknown
        total=buy+sell+unknown_amount
        if total<=0 or (buy+sell)/total<.8:
            return {**unknown,'label':'成交額側別分類不足'}
        basis='逐筆主動成交額估計'
    else:
        return unknown
    if not all(finite(v) for v in (buy,sell,total)) or total<=0 or buy+sell>total or (buy+sell)/total<.8:
        return unknown
    imbalance=(buy-sell)/total*100
    return {'status':'available','method':method,'basis':basis,'classified_pct':coverage,
            'imbalance_pct':imbalance,'end':window['end'],
            'label':'買方主動偏高' if imbalance>=20 else '賣方主動偏高' if imbalance<=-20 else '買賣力道混合'}


def observe_activity(folder, activity, stream, now):
    from flow_storage import check_storage
    check_storage(folder)
    now=instant(now);day=str(now.date());folder=Path(folder)/'flow_activity'
    path=folder/f'signals_{day}.json'
    payload=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
        'version':VERSION,'date':day,'rules':RULES,'signals':[],'state':{}}
    minute_path=folder/day/f'{now:%H%M}.json'
    if minute_path.exists():return json.loads(minute_path.read_text(encoding='utf-8'))
    fresh=activity.get('as_of') and 0<=(now-instant(activity['as_of'])).total_seconds()<=180
    part=activity.get('windows',{}).get('5',{}) if fresh else {}
    sides={r['ticker']:r for r in stream.get('items',[])} if stream.get('as_of') and 0<=(now-instant(stream['as_of'])).total_seconds()<=10 else {}
    observed=[];seen=set()
    for row in part.get('items',[]):
        if row.get('instrument_type')!='stock':continue
        ticker=row['ticker'];seen.add(ticker);prior=payload['state'].get(ticker,{})
        span=part.get('market_windows',{}).get(row.get('market'),{})
        source=span.get('end');h=row.get('same_time_history') or {}
        valid_source=span.get('status') in ('available','partial') and source and str(instant(source).date())==day and 0<=(now-instant(source)).total_seconds()<=180
        hot=bool(valid_source and h.get('status')=='available' and h.get('sample_count',0)>=5
            and finite(h.get('median_amount'),200000) and finite(row.get('amount'),1000000) and finite(h.get('ratio'),2) and finite(row.get('price'),.000001))
        # Re-evaluating one unchanged snapshot cannot create three observations.
        if source and source==prior.get('source_end'):
            continue
        elapsed=(instant(source)-instant(prior['source_end'])).total_seconds() if source and prior.get('source_end') else None
        adjacent=elapsed is not None and 30<=elapsed<=95
        streak=prior.get('streak',0)+1 if hot and adjacent else 1 if hot else 0
        first=prior.get('first_seen_at') if streak>1 else now.isoformat() if hot else None
        pressure=side_pressure(sides.get(ticker,{}).get('windows',{}).get('5',{}),now)
        if pressure['status']=='available' and (not source or abs((instant(pressure['end'])-instant(source)).total_seconds())>30):
            pressure={'status':'unknown','label':'成交額與側別時刻未對齊','imbalance_pct':None}
        change=row.get('price_change_pct')
        label='異常活躍，方向未確認'
        if pressure['status']=='available' and finite(abs(change) if isinstance(change,(int,float)) else None):
            if pressure['imbalance_pct']>=20 and change>0:label='買方力道支持的放量觀察'
            elif pressure['imbalance_pct']<=-20 and change<0:label='賣壓放大'
        state={'source_end':source,'streak':streak,'first_seen_at':first,
               'active_event':prior.get('active_event',False) if hot and adjacent else False,
               'last_event_at':prior.get('last_event_at')}
        record={'ticker':ticker,'name':row.get('name'),'sector':row.get('sector'),'observed_at':now.isoformat(),
            'source_end':source,'first_seen_at':first,'streak':streak,'hot':hot,'label':label,'pressure':pressure,
            'price':row.get('price'),'amount':row.get('amount'),'same_time_history':h,
            'signal_status':'watch_only','research_only':True,'version':VERSION}
        cooldown=not state['last_event_at'] or (now-instant(state['last_event_at'])).total_seconds()>=1800
        if streak>=3 and not state['active_event'] and cooldown:
            event_id=hashlib.sha256(f'{VERSION}|{day}|{ticker}|{first}'.encode()).hexdigest()[:24]
            payload['signals'].append({**record,'event_id':event_id,'strategy_id':'abnormal_activity',
                'strategy_version':VERSION,'signal_date':day,'close':row.get('price'),'confirmed_at':now.isoformat(),
                'price_basis_status':'unverified_corporate_actions','notice':NOTICE})
            state.update(active_event=True,last_event_at=now.isoformat())
        payload['state'][ticker]=state
        # Persist all hot observations and subsequent prices of any alerted stock.
        if hot or state['last_event_at']:observed.append(record)
    for ticker in set(payload['state'])-seen:
        payload['state'][ticker].update(streak=0,active_event=False,first_seen_at=None,source_end=None)
    result={'version':VERSION,'as_of':now.isoformat(),'source_cutoffs':activity.get('source_cutoffs',{}),
            'items':observed,'rules':RULES,'notice':NOTICE}
    new_events=[r for r in payload['signals'] if r.get('confirmed_at')==now.isoformat() and not r.get('available_at')]
    save_json(path,payload)
    if new_events:
        available=instant(datetime.now().astimezone()).isoformat()
        for event in new_events:event.update(available_at=available,availability_status='known')
        save_json(path,payload)
    from flow_review import archive_frame
    archive_frame(folder.parent,day,minute_path.name,result,category='flow_activity')
    return result
