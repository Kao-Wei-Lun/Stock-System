"""Deterministic stock watch-plan monitoring. A trigger is never a fill."""
from collections import Counter
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo
from opportunity_context import summarize_watchlist
from stock_bar_time import normalized

TZ = ZoneInfo('Asia/Taipei')
VERSION = 'stock-intraday-observation-v1'
LABELS = {'pending_trigger': '等待觸發', 'triggered': '條件已觸發', 'invalidated': '已失效',
          'too_extended': '超過追價上限', 'expired': '計畫到期', 'ambiguous': '同棒順序不明',
          'data_unavailable': '分鐘資料不足', 'not_eligible': '不適用'}


def timestamp(value):
    dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def evaluate_intraday_plan(plan, rows, now, trading_dates=(), no_trade=()):
    now = timestamp(now)
    result = {**plan, 'tracking_version': VERSION, 'watchlist_only': True,
              'execution_status': 'pending_trigger', 'events': [], 'as_of': now.isoformat(),
              'quality': 'unavailable', 'reasons': [], 'last_bar_time': None,
              'same_time_volume_ratio': None, 'portfolio_risk': None,
              'notice': '價格條件觸發不等於成交；量比需完整同來源歷史，個人持倉未知時不推估風險額度。'}
    admitted = timestamp(plan['created_at']) if plan.get('created_at') else None
    if not plan.get('plan_id') or (not admitted and plan.get('signal_date', '') >= now.date().isoformat()):
        result.update(execution_status='not_eligible', reasons=['只追蹤先前已凍結的一般股票計畫'])
        return result
    trigger, maximum, stop = (float(plan[k]) for k in ('entry_trigger', 'max_entry_price', 'stop_price'))
    if not all(math.isfinite(v) for v in (trigger, maximum, stop)) or not 0 < stop < trigger <= maximum:
        raise ValueError('Invalid frozen price plan')
    parsed = []
    try:
        rows = normalized([r for r in rows if timestamp(r.get('time') or r.get('date')) + timedelta(minutes=1) <= now
                           and (timestamp(r.get('time') or r.get('date')) >= admitted if admitted else
                                timestamp(r.get('time') or r.get('date')).date().isoformat() > plan['signal_date'])])
    except (ValueError, KeyError, TypeError):
        result.update(execution_status='data_unavailable', reasons=['分鐘資料重複衝突或格式無效'], actionable_observation=False)
        return result
    previous = None
    for row in rows:
        dt = timestamp(row.get('time') or row.get('date'))
        if (not admitted and dt.date().isoformat() <= plan['signal_date']) or dt + timedelta(minutes=1) > now:
            continue  # Never inspect unfinished candles or signal-day prices.
        if not time(9) <= dt.time().replace(tzinfo=None) <= time(13, 30):
            continue
        prices = [float(row[k]) for k in ('open', 'high', 'low', 'close')]
        o, h, low, c = prices
        volume = float(row.get('volume', 0))
        if (previous and dt <= previous) or dt.second or dt.microsecond or not all(math.isfinite(v) and v > 0 for v in prices) or not low <= min(o, c) <= max(o, c) <= h or not math.isfinite(volume) or volume < 0:
            result.update(execution_status='data_unavailable', reasons=['分鐘資料時間或 OHLC 無效'])
            return result
        previous = dt
        parsed.append((dt, o, h, low, c, volume))
    dates = sorted({str(d)[:10] for d in trading_dates if plan['signal_date'] < str(d)[:10] <= now.date().isoformat()} | {b[0].date().isoformat() for b in parsed})
    expires = int(plan.get('expiry_trading_bars', 3))
    previous = None
    gaps = False
    state = 'pending_trigger'

    def event(status, dt, reason, price):
        nonlocal state
        state = status
        key = f"{VERSION}:{plan['plan_id']}:{status}:{dt.isoformat()}"
        result['events'].append({'event_id': hashlib.sha256(key.encode()).hexdigest()[:24],
            'plan_id': plan['plan_id'], 'setup_id': plan.get('setup_id'), 'ticker': plan['ticker'],
            'status': status, 'label': LABELS[status], 'bar_time': dt.isoformat(),
            'available_at': (dt + timedelta(minutes=1)).isoformat(), 'reason': reason, 'price': price})

    terminal = {'invalidated', 'too_extended', 'expired', 'ambiguous'}
    for dt, o, h, low, c, volume in parsed:
        day = dt.date().isoformat()
        # Missing trading days or any missing opening/minute bar can conceal a
        # trigger or invalidation. Do not infer an order of events across it.
        if previous is None or previous.date() != dt.date():
            if previous and previous.time().replace(tzinfo=None) < time(13, 29):
                gaps = True
            expected_first = (admitted.replace(second=0, microsecond=0) + (timedelta(minutes=1) if admitted.second or admitted.microsecond else timedelta())) if admitted else datetime.combine(dt.date(), time(9), TZ)
            from minute_quality import missing_between
            if dt != expected_first and missing_between(expected_first, dt, no_trade, now):
                gaps = True
            earlier = {d for d in dates if d < day}
            observed = {b[0].date().isoformat() for b in parsed if b[0] < dt}
            if earlier - observed:
                gaps = True
        elif dt - previous != timedelta(minutes=1):
            if missing_between(previous+timedelta(minutes=1), dt, no_trade, now):
                gaps = True
        previous = dt
        result['last_bar_time'] = dt.isoformat()
        if state in terminal:
            continue
        if gaps:
            continue
        if state == 'pending_trigger' and dates.index(day) >= expires:
            event('expired', dt, '超過計畫有效交易日', c)
        elif volume <= 0:
            gaps = True
        elif state == 'triggered' and low <= stop:
            event('invalidated', dt, '觸發後跌破原計畫失效價；不是實際停損成交', c)
        elif state == 'triggered' and c > maximum:
            event('too_extended', dt, '觸發後超過追價上限，不再列為可進一步評估的新倉機會', c)
        elif state == 'pending_trigger':
            if o <= stop:
                event('invalidated', dt, '開盤已低於失效價', c)
            elif o > maximum:
                event('too_extended', dt, '開盤超過追價上限', c)
            elif low <= stop and h >= trigger:
                event('ambiguous', dt, '同分鐘同時觸及觸發與失效，無法確認先後', c)
            elif low <= stop:
                event('invalidated', dt, '觸發前已失效', c)
            elif h >= trigger and c >= trigger:
                # Record touch, but only flag actionable observation when the
                # completed close remains inside the precommitted chase limit.
                event('too_extended' if c > maximum else 'triggered', dt,
                      '收棒已超過追價上限' if c > maximum else '已完成分鐘棒觸及計畫觸發價，仍須人工評估', c)
    today = [b for b in parsed if b[0].date() == now.date()]
    expected = min(now, datetime.combine(now.date(), time(13, 31), TZ))
    fresh = bool(today and (expected - (today[-1][0] + timedelta(minutes=1))).total_seconds() <= 180)
    result['quality'] = 'gap' if gaps else 'current' if fresh else 'stale' if parsed else 'unavailable'
    if state == 'pending_trigger' and not gaps and fresh and len(dates) >= expires and now.time().replace(tzinfo=None) >= time(13, 31):
        event('expired', parsed[-1][0], '有效交易日已結束，未觸發', parsed[-1][4])
    result['execution_status'] = state if state != 'pending_trigger' or result['quality'] == 'current' else 'data_unavailable'
    result['status_label'] = LABELS[result['execution_status']]
    if result['quality'] != 'current':
        result['reasons'].append('分鐘資料缺漏或過期；既有事件只供追蹤，不是目前可執行訊號')
    result['actionable_observation'] = state == 'triggered' and result['quality'] == 'current' and not plan.get('research_only')
    from minute_quality import describe_gaps
    result['minute_coverage'] = describe_gaps(rows, plan, now, dates, no_trade)
    return result


def load_frozen_plans(log_dir, now):
    date_text = timestamp(now).date().isoformat()
    paths = [p for p in sorted((Path(log_dir) / 'trade_plans').glob('plans_*.json')) if p.stem[6:] < date_text][-5:]
    plans, seen = [], set()
    for path in paths:
        data = json.loads(path.read_text(encoding='utf-8'))
        for plan in data.get('plans', []):
            key = plan.get('setup_id') or plan.get('plan_id')
            if plan.get('plan_id') and key not in seen:
                seen.add(key)
                plans.append(plan)
    return sorted(plans, key=lambda p: p['signal_date'], reverse=True)


def read_opportunity_snapshot(log_dir, report_date):
    path = Path(log_dir) / 'opportunities' / f'opportunities_{report_date}.json'
    if not path.exists():
        return {'status': 'unavailable', 'date': report_date, 'items': [], 'events': [], 'notice': '尚無當日盤中追蹤紀錄'}
    return json.loads(path.read_text(encoding='utf-8'))


def _evidence_json(value):
    # Database status evidence includes native dates. Preserve their precision
    # and offset; never invent a timezone or stringify arbitrary invalid values.
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f'Unsupported evidence type: {type(value).__name__}')


def persist_snapshot(log_dir, items, now, *, omitted=0, previous=None, market_breadth=None, risk_profile=None, discovery=None, pipeline=None, queue=None):
    now = timestamp(now)
    day = now.date().isoformat()
    previous = previous if previous is not None else read_opportunity_snapshot(log_dir, day)
    events = {e['event_id']: e for e in previous.get('events', [])}
    new = 0
    for item in items:
        current_events = {e['event_id']: e for e in item['events'] if e['bar_time'][:10] == day}
        # Previously observed events are immutable. If backfilled data changes
        # their path, expose the revision rather than silently rewriting history.
        prior_events = [e for e in events.values() if e.get('plan_id') == item.get('plan_id')]
        if any(e['event_id'] not in current_events or e.get('price') != current_events[e['event_id']].get('price') for e in prior_events):
            item['quality'] = 'revised'
            item['actionable_observation'] = False
            item.setdefault('reasons', []).append('歷史分鐘資料與已保存事件不一致，保留原事件並停止目前判定')
        for event in item['events']:
            if event['bar_time'][:10] != day:
                continue
            if event['event_id'] not in events:
                events[event['event_id']] = {**event, 'observed_at': now.isoformat(),
                    'delayed_observation': (now - timestamp(event['available_at'])).total_seconds() > 180}
                new += 1
    # Budget only after immutable-event reconciliation can mark plans revised.
    from portfolio_budget import allocate_stock_budget
    budget = allocate_stock_budget(risk_profile, items, now)
    from opportunity_research import save_observation_events
    research_signals = save_observation_events(log_dir, items, now)
    # Remember terminal states even after a plan leaves the limited work queue.
    # Otherwise the next round (or restart) would resurrect a rejected setup.
    plan_states = dict(previous.get('plan_states') or {})
    observations = dict(previous.get('plan_observations') or {})
    for item in previous.get('items', []) + items:
        plan_states[item['plan_id']] = item.get('execution_status')
    for item in items:
        prior = observations.get(item['plan_id'], {})
        blocked = item.get('quality') != 'current'
        observations[item['plan_id']] = {'plan_id':item['plan_id'], 'ticker':item['ticker'],
            'execution_status':item.get('execution_status'), 'quality':item.get('quality'),
            'last_evaluated_at':now.isoformat(), 'blocked_since':(prior.get('blocked_since') or now.isoformat()) if blocked else None,
            'minute_coverage':item.get('minute_coverage'), 'repair':item.get('repair')}
    snapshot = {'version': VERSION, 'status': 'available' if items else 'awaiting_plans', 'date': day, 'as_of': now.isoformat(),
                'items': items, 'events': list(events.values()), 'counts': dict(Counter(i['execution_status'] for i in items)),
                'omitted_plans': omitted, 'new_events': new, 'watchlist_only': True,
                'watchlist_breadth': summarize_watchlist(items),
                'market_breadth': market_breadth or {'status': 'unavailable', 'notice': '尚無市場廣度資料，不以缺資料推定平盤。'},
                'portfolio_budget': budget,
                'market_discovery': discovery,
                'pipeline': pipeline or {}, 'queue': queue or [],
                'research_observation_count': len(research_signals['signals']),
                'plan_states': plan_states,
                'plan_observations': observations,
                'notice': '觀察條件不是成交或獲利保證；未連接真實下單。' if items else '尚無盤後凍結計畫；下一次報告產生合格計畫後才開始追蹤。'}
    folder = Path(log_dir) / 'opportunities'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'opportunities_{day}.json'
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False, default=_evidence_json), encoding='utf-8')
    temp.replace(path)
    return snapshot
