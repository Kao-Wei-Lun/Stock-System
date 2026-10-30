"""Versioned sparse timestamp evidence; missing intervals never become no-trades."""
from datetime import timedelta, time
from math import isclose, isfinite
import json
from stock_minute_dataset import aware, digest
from stock_minute_history import MinuteDataError
from tw_trading_calendar import calendar

METHOD = 'sparse_independent_1m_5m_v1'


def verify_sparse(one, five):
    if not one.get('data') or not five.get('data'):
        raise MinuteDataError('empty_source')
    if any(str(p.get('timeframe')) != n for p, n in ((one, '1'), (five, '5'))):
        raise MinuteDataError('source_timeframe_mismatch')
    for payload in (one, five):
        stamps = [aware(r['date']) for r in payload['data']]
        if len(set(stamps)) != len(stamps): raise MinuteDataError('duplicate_source_timestamp')
        for stamp, row in zip(stamps, payload['data']):
            values = [float(row[k]) for k in ('open', 'high', 'low', 'close', 'volume')]
            o, h, l, c, v = values
            if (not all(isfinite(x) for x in values) or min(o,h,l,c)<=0 or v<0
                or not l<=min(o,c)<=max(o,c)<=h or stamp.second or stamp.microsecond
                or not time(9)<=stamp.time().replace(tzinfo=None)<=time(13,30)):
                raise MinuteDataError('invalid_source_bar')
    total_match = isclose(sum(float(r['volume']) for r in one['data']),
                         sum(float(r['volume']) for r in five['data']), rel_tol=1e-7, abs_tol=1e-6)
    scores = {}
    for label in ('start', 'end'):
        rows = sorted([(aware(r['date'])-timedelta(minutes=1 if label=='end' else 0), r) for r in one['data']])
        matched = 0; mismatches = 0; assigned = set()
        for group in five['data']:
            start = aware(group['date'])-timedelta(minutes=5 if label=='end' else 0)
            if start.minute % 5 or not time(9)<=start.time().replace(tzinfo=None)<=time(13,30):
                mismatches += 1; continue
            block = [(t,r) for t,r in rows if start<=t<start+timedelta(minutes=5)]
            if not block: mismatches += 1; continue
            assigned.update(t for t,_ in block)
            bars = [r for _,r in block]
            expected = dict(open=bars[0]['open'], close=bars[-1]['close'],
                            high=max(r['high'] for r in bars), low=min(r['low'] for r in bars),
                            volume=sum(r['volume'] for r in bars))
            if all(isclose(float(group[k]),float(v),rel_tol=1e-7,abs_tol=1e-6) for k,v in expected.items()): matched += 1
            else: mismatches += 1
        scores[label] = {'matches':matched, 'mismatches':mismatches, 'unassigned_minutes':len(rows)-len(assigned)}
    winners = [k for k,v in scores.items() if v['matches']>=3 and not v['mismatches'] and not v['unassigned_minutes'] and total_match]
    return {'timestamp_label':winners[0] if len(winners)==1 else 'unknown',
            'comparison':scores, 'total_volume_matches':total_match, 'verification_method':METHOD,
            'notice':'只驗證來源時間及聚合契約；缺少的分鐘仍為未知，不視為無成交。'}


def qualified_dates(folder, ticker, label):
    dates = set()
    for path in sorted(folder.glob('*.json'))[-1000:]:
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
            s = value['summary']
            if (s.get('verification_method')==METHOD and s.get('ticker')==ticker
                and s.get('timestamp_label')==label and label!='unknown'
                and calendar.session(s['date'])['status']=='open'
                and all(p.get('symbol')==ticker.split('.')[0] and p.get('market')==s['market']
                        and all(str(aware(r['date']).date())==s['date'] for r in p['data']) for p in value['payloads'])
                and value.get('payload_hash')==digest(value['payloads'])
                and verify_sparse(*value['payloads'])['timestamp_label']==label):
                dates.add(s['date'])
        except (ValueError, KeyError, OSError, TypeError): continue
    return sorted(dates)
