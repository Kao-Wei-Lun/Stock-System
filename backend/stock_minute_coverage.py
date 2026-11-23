"""Coverage describes observed evidence; silence never manufactures a tradable bar."""
from datetime import datetime, time, timedelta
from stock_bar_time import TZ
from stock_minute_dataset import aware, digest
from minute_quality import covered_no_trade

VERSION = 'stock-minute-quality-v1'


def assess(ticker, day, rows, *, cutoff, session_status, start='09:00', end='13:25', no_trade=(), exclusions=()):
    cutoff = aware(cutoff)
    low = datetime.fromisoformat(f'{day}T{start}:00').replace(tzinfo=TZ)
    high = min(datetime.fromisoformat(f'{day}T{end}:00').replace(tzinfo=TZ),cutoff.replace(second=0,microsecond=0))
    result = {'version':VERSION,'ticker':ticker,'date':day,'range':{'start':low.isoformat(),'end':high.isoformat()},
              'checked_at':cutoff.isoformat(),'status':'unknown','counts':{},'coverage_pct':None,'minutes':[],'reason_codes':[]}
    if session_status not in ('open','closed'):
        result['reason_codes']=['calendar_unavailable'];return result
    if session_status=='closed':
        result.update(status='not_applicable',reason_codes=['non_trading_date']);return result
    by_time = {aware(r['bar_start']):r for r in rows if r.get('ticker')==ticker}
    stamp=low
    while stamp<high:
        row=by_time.get(stamp)
        excluded=any(e.get('verified') is True and e.get('source') and e.get('available_at') and aware(e['available_at'])<=cutoff
                     and aware(e['start'])<=stamp and aware(e['end'])>=stamp+timedelta(minutes=1) for e in exclusions)
        status='not_applicable' if excluded else row.get('quality','unknown') if row else 'verified_no_trade' if covered_no_trade(stamp,no_trade,cutoff) else 'missing'
        result['minutes'].append({'start':stamp.isoformat(),'status':status})
        result['counts'][status]=result['counts'].get(status,0)+1
        stamp+=timedelta(minutes=1)
    counts=result['counts'];applicable=sum(counts.values())-counts.get('not_applicable',0)
    resolved=counts.get('valid_bar',0)+counts.get('verified_no_trade',0)
    result.update(applicable_minutes=applicable,resolved_minutes=resolved,coverage_pct=100*resolved/applicable if applicable else None,
                  status='complete' if applicable and resolved==applicable else 'partial' if applicable else 'not_applicable')
    result['reason_codes']=[s for s in counts if s not in ('valid_bar','verified_no_trade','not_applicable')]
    result['dataset_revision']=digest([(r.get('observation_id'),r.get('revision_ids'),r.get('quality')) for r in rows])
    return result


def aggregate(rows, coverage, minutes):
    if minutes not in (1,5,15):raise ValueError('unsupported_interval')
    index={r['bar_start']:r for r in rows};states=coverage.get('minutes',[]);result=[]
    for offset in range(0,len(states),minutes):
        block=states[offset:offset+minutes]
        valid=[index[s['start']] for s in block if s['status']=='valid_bar' and s['start'] in index]
        resolved=all(s['status'] in ('valid_bar','verified_no_trade') for s in block)
        status='complete' if len(block)==minutes and resolved else 'partial'
        if not valid:
            empty_quality='not_applicable' if all(s['status']=='not_applicable' for s in block) else 'verified_no_trade' if status=='complete' else status
            result.append({'bar_start':block[0]['start'],'quality':empty_quality,'open':None,'high':None,'low':None,'close':None,'volume_shares':None})
        else:
            result.append({'bar_start':block[0]['start'],'bar_end':(aware(block[-1]['start'])+timedelta(minutes=1)).isoformat(),
                           'quality':status,'source':'local_aggregation','interval':f'{minutes}m','open':valid[0]['open'],
                           'high':max(r['high'] for r in valid),'low':min(r['low'] for r in valid),'close':valid[-1]['close'],
                           'volume_shares':sum(r['volume_shares'] for r in valid),
                           'available_at':max((r.get('available_at') for r in valid if r.get('available_at')),default=None),
                           'price_basis':'unadjusted', 'volume_unit':'shares',
                           'source_ids':[r['observation_id'] for r in valid]})
    return result
