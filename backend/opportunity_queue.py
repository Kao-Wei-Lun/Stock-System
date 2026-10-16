"""Durable observation admission. Discovery time must precede confirmation bars."""
import hashlib
import json
from pathlib import Path
from datetime import timedelta
from opportunity_tracking import timestamp


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    temp.replace(path)


def admit(log_dir, discovery, now):
    now = timestamp(now)
    path = Path(log_dir) / 'opportunity_queue' / f'candidates_{now.date()}.json'
    payload = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'date': str(now.date()), 'items': []}
    known = {p['ticker']: p for p in payload['items']}
    if discovery and discovery.get('date') == str(now.date()) and 0 <= (now-timestamp(discovery['as_of'])).total_seconds() <= 180:
        for row in discovery.get('items', []):
            if row['ticker'] in known or len(known) >= 200:
                continue
            identity = f"snapshot-followthrough-v1:{row['ticker']}:{now.date()}"
            key = hashlib.sha256(identity.encode()).hexdigest()[:20]
            anchor = float(row['price'])
            # Fixed observation levels, not fitted returns or an executable order.
            known[row['ticker']] = {**row, 'plan_id': key, 'setup_id': key,
                'strategy_id': 'snapshot_followthrough', 'strategy_version': 'snapshot-followthrough-v1',
                'created_at': now.isoformat(), 'signal_date': str(now.date()), 'research_only': True,
                'entry_trigger': anchor*1.005, 'max_entry_price': anchor*1.015, 'stop_price': anchor*.98,
                'expiry_trading_bars': 1, 'watchlist_only': True}
    payload['items'] = list(known.values())
    save_json(path, payload)
    return payload['items']


def select_plans(frozen, candidates, previous, now, sessions_after, limit=20, discovery=None):
    states = {p['plan_id']: p.get('execution_status') for p in previous}
    observations = {p['plan_id']: p for p in previous}
    live = {p['ticker']:p for p in (discovery or {}).get('items',[])}
    active, waiting, blocked = [], [], []
    for p in frozen + candidates:
        state = states.get(p['plan_id'])
        if state in ('invalidated', 'too_extended', 'expired', 'ambiguous'):
            continue
        age = len(sessions_after(p['signal_date'], now.date()))
        if state != 'triggered' and age > p.get('expiry_trading_bars', 3):
            continue
        prior = observations.get(p['plan_id'], {})
        (blocked if prior.get('quality') in ('gap','stale','unavailable','revised') else active if state == 'triggered' else waiting).append(p)
    selected, seen = [], set()
    # Reserve eight of twenty slots for today's discoveries; dedupe by stock.
    def priority(p):
        # Least recently evaluated first prevents early admissions monopolizing
        # the queue. Current evidence breaks ties without rewriting frozen levels.
        prior = observations.get(p['plan_id'], {})
        checked = prior.get('last_evaluated_at') or p.get('created_at') or p['signal_date']+'T09:00:00+08:00'
        return (timestamp(checked), -len(live.get(p['ticker'],{}).get('research_labels',[])), p['ticker'])
    waiting.sort(key=priority); active.sort(key=priority); blocked.sort(key=priority)
    fresh = [p for p in waiting if p.get('created_at')]
    old = [p for p in waiting if not p.get('created_at')]
    due = [p for p in blocked if not observations[p['plan_id']].get('last_evaluated_at') or
           (now-timestamp(observations[p['plan_id']]['last_evaluated_at'])).total_seconds() >= 300]
    # Reserve new discovery capacity; unhealthy old events get at most two
    # diagnostic slots per round and retain their historical events separately.
    active_limit = min(6, max(0,limit-8)) if fresh else limit
    active_head = active[:active_limit]
    old_count = max(0,limit-8-len(active_head)-min(2,len(due)))
    ordered = active_head + due[:2] + old[:old_count] + fresh + old[old_count:] + active[active_limit:]
    sectors = {}
    for p in ordered:
        sector = p.get('sector')
        if sector and sector != '未分類' and sectors.get(sector,0) >= max(5,limit//4):continue
        if p['ticker'] not in seen and len(selected) < limit:
            seen.add(p['ticker']); selected.append(p)
            if sector: sectors[sector] = sectors.get(sector,0)+1
    selected_ids = {p['plan_id'] for p in selected}
    queue = [{'ticker': p['ticker'], 'plan_id': p['plan_id'], 'created_at': p.get('created_at'),
              'status': 'tracking' if p['plan_id'] in selected_ids else 'queued',
              'lane': 'repair' if p in blocked else 'existing_event' if p in active else 'discovery',
              'last_evaluated_at': observations.get(p['plan_id'],{}).get('last_evaluated_at'),
              'reason': '本輪分鐘確認' if p['plan_id'] in selected_ids else '資料阻擋，降低頻率並送修復' if p in blocked else '等待額度／產業分散／同股去重'} for p in active+waiting+blocked]
    return selected, queue
