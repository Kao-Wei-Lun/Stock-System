"""Predeclared flow observations. Never promote research to actionable signals."""
from datetime import timedelta
from pathlib import Path
import hashlib
import json
from capital_flow import finite
from stock_bar_time import instant
from opportunity_queue import save_json

VERSION='stock-flow-observation-v2'
RULES={'same_time_min_days':5,'heat_ratio_min':2,'persistence_minutes':3,
       'minimum_interval_amount':1000000,'minimum_baseline_amount':200000,
       'previous_ask_min_pct':60,'weak_ask_max_pct':40,'cooldown_minutes':30,
       'minimum_forward_days':20,'minimum_independent_events':50,'research_only':True}
NOTICE='固定規則研究觀察；尚未完成前瞻、成本與股務事件驗證，不提升推薦等級。'
PRESSURE_VERSION='stock-pressure-confirmation-v1'
PRESSURE_RULES={'minimum_consecutive_frames':3,'minimum_buy_pressure_pct':20,'holdout_from':'2026-12-21'}


def compare_pressure(prior, pressure, *, market_end, heat, now):
    """Minimum evidence is identical for both sides of the comparison."""
    if not heat or pressure.get('status')!='available' or not market_end or instant(market_end)>now:
        return {'version':PRESSURE_VERSION,'eligible':False,'streak':0,'buy_streak':0}
    method = pressure['method']
    end = pressure['end']
    adjacent = (prior.get('method')==method and prior.get('observed_at')
                and 30<=(now-instant(prior['observed_at'])).total_seconds()<=95
                and instant(end)>instant(prior['end']) and instant(market_end)>instant(prior['market_end']))
    streak = prior.get('streak',0)+1 if adjacent else 1
    strong = pressure['imbalance_pct']>=PRESSURE_RULES['minimum_buy_pressure_pct']
    buy_streak = (prior.get('buy_streak',0)+1 if adjacent else 1) if strong else 0
    return {'version':PRESSURE_VERSION, 'method':method, 'end':end,'market_end':market_end,
            'observed_at':now.isoformat(),'streak':streak,'buy_streak':buy_streak,
            'eligible':streak>=PRESSURE_RULES['minimum_consecutive_frames'],
            'persistent_buy':buy_streak>=PRESSURE_RULES['minimum_consecutive_frames']}


def observe(folder, items, activity, stream, now):
    from flow_activity import observe_activity, side_pressure
    observe_activity(folder,activity,stream,now)
    now=instant(now);folder=Path(folder)/'flow_research';day=str(now.date())
    path=folder/f'signals_{day}.json'
    payload=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'version':VERSION,'date':day,'rules':RULES,'signals':[],'state':{}}
    # Preserve v1 controls and signals; v2 restarts state and forward evidence.
    if payload.get('version')!=VERSION:
        payload.update(version=VERSION,rules=RULES,state={})
    control_path=folder/day/f'{now:%H%M}_v2.json'
    # A repeated evaluation in the same minute must not manufacture persistence.
    if control_path.exists():return json.loads(control_path.read_text(encoding='utf-8'))
    market_fresh=bool(activity.get('as_of')) and 0<=(now-instant(activity['as_of'])).total_seconds()<=180
    flow={r['ticker']:r for r in activity.get('windows',{}).get('5',{}).get('items',[]) if r.get('instrument_type')=='stock'} if market_fresh else {}
    sides={r['ticker']:r for r in stream.get('items',[])} if stream.get('as_of') and 0<=(now-instant(stream['as_of'])).total_seconds()<=10 else {}
    controls=[]
    for item in items:
        ticker=item['ticker'];setup=item.get('plan_id') or item.get('created_at') or ticker
        key=ticker+'|'+str(setup);prior=payload['state'].get(key,{})
        row=flow.get(ticker,{});history=row.get('same_time_history') or {};side=sides.get(ticker,{})
        w=side.get('windows',{}).get('5',{});retest=item.get('opening_retest') or {}
        base=item.get('quality')=='current' and retest.get('status')=='confirmed_observation' and 'relative_sector_strength' in item.get('research_labels',[])
        heat=history.get('status')=='available' and history.get('sample_count',0)>=5 and finite(history.get('ratio'),2) and finite(row.get('amount'),1000000) and finite(history.get('median_amount'),200000)
        # Dates and elapsed minutes are checked before extending any streak.
        source_end=activity.get('windows',{}).get('5',{}).get('market_windows',{}).get(row.get('market'),{}).get('end') or activity.get('as_of')
        adjacent=prior.get('at') and 30<=(now-instant(prior['at'])).total_seconds()<=95 and source_end!=prior.get('source_end')
        streak=prior.get('heat_streak',0)+1 if base and heat and adjacent else 1 if base and heat else 0
        pressure=side_pressure(w,now)
        pressure_comparison=compare_pressure(prior.get('pressure_comparison',{}),pressure,
                                             market_end=source_end,heat=heat and item.get('quality')=='current',now=now)
        price=side.get('price');ask=w.get('at_ask_pct') if w.get('method')=='provider_cumulative_volume' and pressure['status']=='available' else None
        previous_high=prior.get('high');previous_strong=prior.get('strong_at')
        weak=finite(price,.000001) and finite(previous_high,.000001) and price>previous_high and finite(ask) and ask<=40 and previous_strong and 0<(now-instant(previous_strong)).total_seconds()<=900
        weak_streak=prior.get('weak_streak',0)+1 if weak and adjacent else 1 if weak else 0
        ready=streak>=3;divergence=weak_streak>=3
        result={'version':VERSION,'status':'watch_only','baseline':base,'heat_available':history.get('status')=='available',
                'heat_ratio':history.get('ratio'),'heat_streak':streak,'weak_streak':weak_streak,'combined':ready,'divergence':bool(divergence),
                'reason':'熱度、相對強勢與回測已連續符合三次' if ready else '創高但外盤力道轉弱，連續三次觀察' if divergence else '等待完整資料與連續條件',
                'notice':NOTICE}
        item['flow_research']=result
        state={'at':now.isoformat(),'source_end':source_end,'heat_streak':streak,'weak_streak':weak_streak,
               'high':max(v for v in (price,previous_high) if finite(v,.000001)) if any(finite(v,.000001) for v in (price,previous_high)) else None,
               'strong_at':now.isoformat() if finite(ask) and ask>=60 else previous_strong,
               'pressure_comparison':pressure_comparison,
               'first_seen_at':prior.get('first_seen_at',now.isoformat()),'last_event':prior.get('last_event',{})}
        control={'ticker':ticker,'setup_id':setup,'observed_at':now.isoformat(),'first_seen_at':state['first_seen_at'],
                 'price':row.get('price') or price,'quality':item.get('quality'),'signal_status':'watch_only',
                 'execution_status':item.get('execution_status'),'sector':item.get('sector'),'result':result,
                 'source_cutoffs':activity.get('source_cutoffs',{}),'classification_source':row.get('classification_source'),
                 'classification_effective_date':row.get('classification_effective_date'),
                 'price_basis_status':'unverified_corporate_actions','research_only':True,
                 'pressure_comparison':pressure_comparison}
        controls.append(control)
        for rule,passed in [('baseline',base),('heat_retest',ready),('buying_divergence',divergence)]:
            identity=f'{VERSION}|{day}|{key}|{rule}'
            event_id=hashlib.sha256(identity.encode()).hexdigest()[:24]
            # One immutable event per setup/rule, including the control rule.
            if passed and not any(r['event_id']==event_id for r in payload['signals']):
                last=state['last_event'].get(rule)
                if last and now-instant(last)<timedelta(minutes=30):continue
                payload['signals'].append({**control,'event_id':event_id,'strategy_id':rule,'strategy_version':VERSION,'close':control['price'],'signal_date':day})
                state['last_event'][rule]=now.isoformat()
        payload['state'][key]=state
    result={'version':VERSION,'as_of':now.isoformat(),'rules':RULES,'items':controls}
    save_json(path,payload);save_json(control_path,result)
    return result
