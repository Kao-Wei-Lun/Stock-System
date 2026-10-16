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
    if discovery and discovery.get('date') == str(now.date()) and (now-timestamp(discovery['as_of'])).total_seconds() <= 180:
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


def select_plans(frozen, candidates, previous, now, sessions_after, limit=20):
    states = {p['plan_id']: p.get('execution_status') for p in previous}
    active, waiting = [], []
    for p in frozen + candidates:
        state = states.get(p['plan_id'])
        if state in ('invalidated', 'too_extended', 'expired', 'ambiguous'):
            continue
        age = len(sessions_after(p['signal_date'], now.date()))
        if state != 'triggered' and age > p.get('expiry_trading_bars', 3):
            continue
        (active if state == 'triggered' else waiting).append(p)
    selected, seen = [], set()
    # Reserve eight of twenty slots for today's discoveries; dedupe by stock.
    fresh = [p for p in waiting if p.get('created_at')]
    old = [p for p in waiting if not p.get('created_at')]
    ordered = active + old[:max(0, limit-8-len(active))] + fresh + old[max(0, limit-8-len(active)):]
    for p in ordered:
        if p['ticker'] not in seen and len(selected) < limit:
            seen.add(p['ticker']); selected.append(p)
    selected_ids = {p['plan_id'] for p in selected}
    queue = [{'ticker': p['ticker'], 'plan_id': p['plan_id'], 'created_at': p.get('created_at'),
              'status': 'tracking' if p['plan_id'] in selected_ids else 'queued',
              'reason': '本輪分鐘確認' if p['plan_id'] in selected_ids else '同股去重或本輪額度已滿'} for p in active+waiting]
    return selected, queue
