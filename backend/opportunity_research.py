"""Versioned, observation-only stock research. Thresholds are fixed before evaluation."""
from collections import defaultdict
from datetime import datetime, time, timedelta
import math
from statistics import mean, median
import hashlib
import json
from pathlib import Path
from stock_bar_time import instant, normalized

VERSION = 'stock-opportunity-research-v1'
RULES = {'relative_5d_min_pp': 0, 'relative_20d_min_pp': 0, 'sector_up_min_pct': 60,
         'sector_min_stocks': 5, 'opening_minutes': 15, 'retest_tolerance_pct': .2,
         'resilience_min_pp': 2, 'research_only': True}


def daily_features(rows_by_ticker, sectors, prior_day):
    output = {}
    for ticker, rows in rows_by_ticker.items():
        rows = sorted((r for r in rows if str(r['date'])[:10] <= prior_day), key=lambda r: str(r['date']))
        dates = [str(r['date'])[:10] for r in rows]
        if len(rows) < 21 or dates[-1] != prior_day or len(set(dates)) != len(dates): continue
        values = [float(r['close']) for r in rows[-21:]]
        if not all(math.isfinite(v) and v > 0 for v in values): continue
        output[ticker] = {'return_5d': (values[-1]/values[-6]-1)*100, 'return_20d': (values[-1]/values[-21]-1)*100,
                          'date': prior_day, 'sample_dates': dates[-21:], 'sector': sectors.get(ticker),
                          'price_basis': '資料庫收盤價序列；未宣稱含息報酬，股務事件須另行核對'}
    groups = defaultdict(list)
    for ticker, value in output.items():
        if ticker in sectors and value['sector']: groups[value['sector']].append(value)
    for ticker, value in output.items():
        benchmark = output.get('^TWOII' if ticker.endswith('.TWO') else '^TWII')
        if benchmark and benchmark['sample_dates'] == value['sample_dates']:
            value.update(relative_5d_pp=value['return_5d']-benchmark['return_5d'],
                         relative_20d_pp=value['return_20d']-benchmark['return_20d'],
                         benchmark='^TWOII' if ticker.endswith('.TWO') else '^TWII')
        peers = groups[value['sector']]
        if len(peers) >= RULES['sector_min_stocks']:
            value['sector_relative_5d_pp'] = value['return_5d']-median(p['return_5d'] for p in peers)
    return output


def classify_snapshot(quote, sector_stats, cross_market_median, feature=None):
    labels = []
    change = float(quote['change_pct'])
    if 1 <= change <= 7: labels.append('snapshot_momentum')
    if cross_market_median < 0 and change >= 0 and change-cross_market_median >= RULES['resilience_min_pp']:
        labels.append('intraday_resilience')
    if feature and all(feature.get(k) is not None and feature[k] > 0 for k in ('relative_5d_pp', 'relative_20d_pp', 'sector_relative_5d_pp')):
        if sector_stats['count'] >= RULES['sector_min_stocks'] and sector_stats['up_pct'] >= RULES['sector_up_min_pct']:
            labels.append('relative_sector_strength')
    return labels


def opening_retest(rows, created_at, now):
    """Observe a break then later retest, never retrospectively confirm before admission."""
    now, created = instant(now), instant(created_at)
    base = {'version': VERSION, 'strategy_id': 'opening_range_retest', 'research_only': True,
            'status': 'unavailable', 'reason': '尚無完整開盤15分鐘或建立後資料'}
    try:
        rows = normalized([r for r in rows if instant(r['date']).date() == now.date() and instant(r['date'])+timedelta(minutes=1) <= now])
        start = datetime.combine(now.date(), time(9), now.tzinfo)
        opening = [r for r in rows if start <= instant(r['date']) < start+timedelta(minutes=15)]
        if {instant(r['date']) for r in opening} != {start+timedelta(minutes=i) for i in range(15)}: return base
        high, low = max(float(r['high']) for r in opening), min(float(r['low']) for r in opening)
        if not 0 < low < high or any(float(r['volume']) <= 0 for r in opening): return base
        base.update(status='watch_only', opening_high=high, invalidation_price=low, reason='等待突破後回測')
        broken = None
        expected = max(start+timedelta(minutes=15), created.replace(second=0,microsecond=0)+(timedelta(minutes=1) if created.second or created.microsecond else timedelta()))
        for row in rows:
            stamp = instant(row['date'])
            if stamp < max(created,start+timedelta(minutes=15)): continue
            if stamp != expected:
                return {**base, 'status':'unavailable', 'reason':'建立後分鐘缺漏，不能推斷順序'}
            expected = stamp+timedelta(minutes=1)
            if float(row['volume']) <= 0: return {**base,'status':'unavailable','reason':'分鐘無有效成交量'}
            if float(row['low']) <= low: return {**base, 'status':'invalidated', 'reason':'跌破開盤區間低點'}
            if broken and float(row['low']) <= high*1.002 and float(row['close']) >= high:
                return {**base, 'status':'confirmed_observation', 'break_time':broken, 'bar_time':stamp.isoformat(),
                        'close':float(row['close']),
                        'available_at':(stamp+timedelta(minutes=1)).isoformat(), 'reason':'建立後先突破、後回測守住；非成交'}
            if float(row['close']) > high and broken is None: broken = stamp.isoformat()
        return base
    except (ValueError, TypeError, KeyError):
        return {**base, 'reason':'分鐘資料無效或衝突'}


def save_observation_events(folder, items, now):
    """Append immutable first observations for independent later price validation."""
    now=instant(now);path=Path(folder)/'research_signals'/f'signals_{now.date()}.json'
    payload=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'schema_version':2,'report_date':str(now.date()),'signals':[]}
    known={r['event_id']:r for r in payload['signals']}
    setups={(r.get('strategy_version'),r.get('ticker'),r.get('created_at')) for r in known.values()}
    for item in items:
        result=item.get('opening_retest') or {}
        if result.get('status')!='confirmed_observation' or not item.get('created_at'):continue
        identity=(VERSION,item['ticker'],item['created_at'])
        if identity in setups:continue  # Also retain older archive IDs unchanged.
        # One first observation per admitted setup, even if a later data repair
        # changes the inferred retest minute. Never count that repair as a win.
        key=hashlib.sha256(f"{VERSION}:{item['ticker']}:{item['created_at']}".encode()).hexdigest()[:24]
        known.setdefault(key,{'event_id':key,'setup_id':key,'ticker':item['ticker'],'sector':item.get('sector'),
            'instrument_type':'個股','signal_date':str(now.date()),'signal_status':'watch_only',
            'strategy_id':'opening_range_retest','strategy_version':VERSION,'close':result['close'],
            'created_at':item['created_at'],'available_at':result['available_at'],'observed_at':now.isoformat(),
            'breakout_price':result['opening_high'],'signal_low':result['invalidation_price'],
            'performance_basis':'signal_close_observation_not_executable_return','research_only':True})
        setups.add(identity)
    payload['signals']=list(known.values())
    path.parent.mkdir(parents=True,exist_ok=True);temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False),encoding='utf-8');temp.replace(path)
    return payload
