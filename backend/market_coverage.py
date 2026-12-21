"""Coverage of observed data, explicitly distinct from official market completeness."""
from copy import deepcopy
from datetime import datetime, time
from pathlib import Path
import json

from capital_flow import frame_time
from opportunity_queue import save_json
from stock_bar_time import instant
from tw_trading_calendar import calendar

VERSION = 'market-coverage-v2'
LEGACY_VERSION = 'market-coverage-v1'
REASONS = {
    'missing_start': '缺少區間起點', 'snapshot_gap': '快照間隔缺漏',
    'missing_member': '區間內缺少標的', 'invalid_amount': '成交額無效',
    'amount_decreased': '累計成交額回退', 'trial': '區間含試撮資料',
    'classification_changed': '商品或產業分類改變',
    'snapshot_stale': '市場快照過期或時間無效',
}


def fresh(stamp, now, seconds=180):
    try:
        return 0 <= (instant(now)-instant(stamp)).total_seconds() <= seconds
    except (ValueError, TypeError, AttributeError):
        return False


def session_state(now):
    now=instant(now)
    status=calendar.session(now.date())['status']
    if status!='open':return 'closed' if status=='closed' else 'unknown'
    return 'open' if time(9)<=now.time().replace(tzinfo=None)<=time(13,35) else 'outside_session'


def ratio(valid, expected):
    return round(valid/expected*100,2) if valid is not None and expected and 0<=valid<=expected else None


def build_coverage(flow, breadth, stream, now):
    markets=[]
    for market in ('TSE','OTC'):
        b=next((r for r in breadth.get('markets',[]) if r['market']==market),{})
        try:quote_time=frame_time({'date':b['snapshot_date'],'time':b['snapshot_time']}).isoformat()
        except (KeyError,ValueError,TypeError):quote_time=None
        windows={}
        for minutes in ('1','5','15'):
            w=flow.get('windows',{}).get(minutes,{}).get('market_windows',{}).get(market,{})
            stocks=w.get('coverage_by_type',{}).get('stock',{})
            windows[minutes]={
                'status':w.get('status','unavailable'),'start':w.get('start'),'end':w.get('end'),
                'actual_seconds':w.get('actual_seconds'),'expected_stocks':stocks.get('expected'),
                'valid_stocks':stocks.get('valid'),'unavailable_stocks':stocks.get('unavailable'),
                'coverage_pct':ratio(stocks.get('valid'),stocks.get('expected')),
                'expected_mixed':w.get('expected'),'valid_mixed':w.get('valid'),
                'reasons':[{'code':code,'label':REASONS.get(code,code),'count':count}
                           for code,count in w.get('reason_counts',{}).items()],
                'diagnostics_available':'coverage_by_type' in w,
            }
        exclusions=[r for r in breadth.get('dated_eligibility',{}).get('exclusions',[])
                    if str(r.get('ticker','')).endswith('.TW' if market=='TSE' else '.TWO')]
        markets.append({
            'market':market,'name':'上市' if market=='TSE' else '上櫃',
            'source_at':flow.get('source_cutoffs',{}).get(market),
            'quote_source_at':quote_time,'breadth_as_of':breadth.get('as_of'),
            'expected_stocks':b.get('universe_count') or None,
            'received_stocks':b.get('received_count'),'valid_quotes':b.get('valid_count'),
            'received_coverage_pct':ratio(b.get('received_count'),b.get('universe_count')),
            'observable_quotes':b.get('observation_count'),
            'observation_coverage_pct':ratio(b.get('observation_count'),b.get('universe_count')),
            'observation_counts':b.get('observation_counts',{}),
            'observation_exclusions':b.get('observation_exclusions',{}),
            'diagnostics':b.get('diagnostics',[]), 'diagnostic_count':b.get('diagnostic_count',0),
            'dated_exclusions':exclusions[:200],
            'snapshot_fresh':b.get('snapshot_fresh',False),
            'quote_coverage_pct':ratio(b.get('valid_count'),b.get('universe_count')),
            'quote_exclusions':b.get('exclusions',[]),
            'unregistered_stocks':b.get('unregistered_stock_count'),
            'dated_excluded_count':len(exclusions),'windows':windows,
        })
    subscriptions=stream.get('health',{}).get('subscriptions',{})
    rows=stream.get('items',[])
    observed={str(n):sum(w.get('status')=='available' and fresh(w.get('end'),now,10)
                        for r in rows for w in [r.get('windows',{}).get(str(n),{})])
              for n in (1,5)}
    value={
        'version':VERSION,'as_of':instant(now).isoformat(),'markets':markets,
        'collection':breadth.get('collection',{}),
        'source_errors':breadth.get('source_errors',[]),
        'flow_source_errors':flow.get('source_errors',[]),
        'flow_source_rejections':flow.get('source_rejections',{}),
        'coverage_metric':'observable_quote_v2',
        'stream':{'as_of':stream.get('as_of'),
                  'desired':len(subscriptions['desired_tickers']) if 'desired_tickers' in subscriptions else None,
                  'assigned':len(subscriptions['assigned_tickers']) if 'assigned_tickers' in subscriptions else None,
                  'healthy':len(subscriptions['healthy_tickers']) if 'healthy_tickers' in subscriptions else None,
                  'received':len(subscriptions['received_tickers']) if 'received_tickers' in subscriptions else None,
                  'fresh_count':len(subscriptions['fresh_tickers']) if 'fresh_tickers' in subscriptions else None,
                  'freshness_seconds':subscriptions.get('freshness_seconds'),
                  'observed_windows':observed,'scope':'selected_stocks','candidate_limit':20,'tracking_limit':30},
        'notice':'普通股分母依本機有效名冊及當日排除；區間分母依來源快照，均非官方全市場完整率。成交額不是淨流入。',
    }
    return present_coverage(value,now)


def present_coverage(value, now):
    value=deepcopy(value)
    value['runtime_version']=VERSION  # Executing code, not an archived version claim.
    value['checked_at']=instant(now).isoformat()
    value['session']=session_state(now)
    value['stale']=not fresh(value.get('as_of'),now)
    value['stream']['fresh']=fresh(value['stream'].get('as_of'),now,10)
    for market in value.get('markets',[]):
        market['fresh']=all(fresh(market.get(k),now) for k in ('source_at','quote_source_at','breadth_as_of')) and not value['stale']
        for window in market.get('windows',{}).values():
            window['fresh']=market['fresh'] and fresh(window.get('end'),now)
    value['status']=('waiting' if not value.get('as_of') else
                     'historical' if value['session']!='open' else
                     'stale' if value['stale'] or not all(m['fresh'] for m in value['markets']) else
                     'available' if all(m.get('observation_coverage_pct' if value.get('version')==VERSION else 'quote_coverage_pct')==100 and m['windows']['5']['coverage_pct']==100 for m in value['markets']) else 'partial')
    return value


def save_coverage(folder, value):
    from flow_storage import check_storage
    check_storage(Path(folder))
    stamp=instant(value['as_of'])
    # Keep every attempt for diagnosis even when two completions share a minute.
    # The minute summary remains compatible and never manufactures extra slots.
    save_json(Path(folder)/'market_coverage'/str(stamp.date())/'attempts'/f'{stamp:%H%M%S_%f}.json',value)
    save_json(Path(folder)/'market_coverage'/str(stamp.date())/f'{stamp:%H%M}.json',value)
    save_json(Path(folder)/'market_coverage'/'latest.json',value)


def read_coverage(folder, now=None):
    now=instant(now or datetime.now().astimezone())
    path=Path(folder)/'market_coverage'/'latest.json'
    try:value=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):
        value=build_coverage({}, {}, {}, now)
        value['as_of']=None
    return present_coverage(value,now)
