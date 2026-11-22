"""Retrospective, read-only source comparison; never certifies a no-trade minute."""
import asyncio
from collections import Counter
from datetime import date, datetime, timedelta
import gzip
import json
from math import isclose
from pathlib import Path
import re
from capital_flow import finite
from stock_bar_time import TZ
from stock_minute_dataset import aware, digest
from stock_minute_history import MinuteDataError, historical_availability, validated_minutes
from stock_minute_source_cache import cached, check_payload


def source_index(payload, ticker, day, frame, label):
    check_payload(payload,ticker,day,str(frame))
    # Validate numbers/timezones/OHLC and reject duplicate timestamps, even if
    # equal: an ambiguous response must not explain away a missing local bar.
    validated_minutes({**payload,'timeframe':'1'},ticker,date.fromisoformat(day),date.fromisoformat(day))
    result={}
    for row in payload['data']:
        start=aware(row['date'])-timedelta(minutes=frame if label=='end' else 0)
        if start in result:raise MinuteDataError('duplicate_source_timestamp')
        if frame==5 and start.minute%5:raise MinuteDataError('source_grid_mismatch')
        result[start]={k:float(row[k]) for k in ('open','high','low','close','volume')}
    return result


def compare(quality, one, five):
    """A matched five-minute aggregate is only same-provider consistency."""
    issues=[]
    for row in quality['minutes']:
        if row['status'] in ('valid_bar','verified_no_trade','not_applicable'):continue
        stamp=aware(row['start']);item={'start':stamp.isoformat(),'local_status':row['status']}
        if row['status']=='conflict':reason='local_conflict'
        elif one is None:reason='source_not_archived'
        elif stamp in one:reason='local_evidence_missing' if row['status']=='missing' else 'local_evidence_unverified'
        else:
            group_start=stamp.replace(minute=(stamp.minute//5)*5)
            group=five.get(group_start) if five is not None else None
            reason='source_absent_unconfirmed'
            if group is not None:
                bars=[one[t] for t in sorted(one) if group_start<=t<group_start+timedelta(minutes=5)]
                expected=None if not bars else {'open':bars[0]['open'],'high':max(r['high'] for r in bars),
                    'low':min(r['low'] for r in bars),'close':bars[-1]['close'],'volume':sum(r['volume'] for r in bars)}
                matching=bool(expected and all(isclose(group[k],v,rel_tol=1e-7,abs_tol=1e-6) for k,v in expected.items()))
                reason='source_absent_aggregate_consistent' if matching else 'source_aggregation_mismatch'
                item.update(group_start=group_start.isoformat(),returned_one_minute_count=len(bars),
                            one_minute_volume=sum(r['volume'] for r in bars),five_minute_volume=group['volume'])
        item['reason_code']=reason;issues.append(item)
    return {'counts':dict(Counter(r['reason_code'] for r in issues)),'issues':issues}


def stream_evidence(folder, ticker, day, issues):
    """Find auditable candidates in an existing, selectively recorded stream."""
    starts={aware(row['start']) for row in issues if row['local_status']=='missing'}
    if not starts:
        return {'status':'not_needed','counts':{},'items':[]}
    root=Path(folder)/'flow_stream_events'/day
    paths=[root/f'{day}T{hour:02}.jsonl.gz' for hour in range(9,14)]
    market='OTC' if ticker.endswith('.TWO') else 'TSE'
    previous={}; flat={}; trades={}; records=0; bytes_read=0
    for path in paths:
        if not path.is_file():
            continue
        with gzip.open(path, 'rb') as stream:
            for raw in stream:
                bytes_read+=len(raw)
                if bytes_read>128_000_000:
                    return {'status':'scan_limit','counts':{},'items':[]}
                row=json.loads(raw)
                if (row.get('ticker')!=ticker or row.get('market')!=market or row.get('source')!='fubon_neo'
                        or row.get('scope')!='regular_lot_excludes_block' or row.get('is_trial') is not False
                        or row.get('channel') not in ('aggregates','trades')):
                    continue
                stamp=aware(row['event_time']); received=aware(row['received_at'])
                if str(stamp.date())!=day or str(received.date())!=day or stamp>received+timedelta(seconds=1):
                    continue
                records+=1
                minute=stamp.replace(second=0,microsecond=0)
                ref={'file':path.name,'event_time':stamp.isoformat(),'sha256':digest(row)}
                if row['channel']=='trades' and finite(row.get('price'),.000001) and finite(row.get('size'),.000001):
                    if minute in starts:
                        trades.setdefault(minute,ref)
                    continue
                unit=row.get('volume_unit')
                if row['channel']!='aggregates' or unit!='lot_1000' or not row.get('segment'):
                    continue
                if not finite(row.get('volume')) or not finite(row.get('amount')):
                    continue
                reading=(row['volume'],row['amount'])
                prior=previous.get(row['segment'])
                previous[row['segment']]=(stamp,reading,ref)
                if not prior:
                    continue
                before,counts,first=prior
                boundary=before.replace(second=0,microsecond=0)+timedelta(minutes=1)
                if (boundary in starts and stamp>=boundary+timedelta(minutes=1)
                        and (stamp-before).total_seconds()<=95 and reading==counts):
                    flat[boundary]=[first,ref]
    items=[]
    for stamp in sorted(starts):
        if stamp in trades:
            status='conflicting_stream_evidence' if stamp in flat else 'trade_observed'
            items.append({'start':stamp.isoformat(),'status':status,'trade':trades[stamp],
                          'cumulative_observations':flat.get(stamp,[])})
        elif stamp in flat:
            items.append({'start':stamp.isoformat(),'status':'flat_cumulative_candidate',
                          'cumulative_observations':flat[stamp]})
    return {'status':'checked' if records else 'ticker_not_archived','stream_records':records,
            'unresolved_minutes':len(starts)-len(items),'counts':dict(Counter(r['status'] for r in items)),'items':items,
            'notice':'串流只涵蓋曾訂閱的標的與時段。單筆成交僅證明曾成交；累計相同仍需核對來源，不改寫歷史分鐘。'}


async def audit(ingestion,ticker,day,*,now=None):
    if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',ticker):raise MinuteDataError('invalid_ticker')
    now=now or datetime.now(TZ)
    availability=historical_availability(day,now=now)
    result={'ticker':ticker,'date':day,'checked_at':now.isoformat(),'mode':'retrospective_source_diagnosis',
            'availability':availability,'requests':0,'sources':{},'counts':{},'issues':[],
            'notice':'僅讀既有封存，不發送行情請求、不變更完整率。相符是同券商不同週期的一致性，並非獨立逐筆證據；不判定缺棒為無成交。'}
    if not availability['ready']:
        return {**result,'status':'unavailable','reason_code':availability['reason_code']}
    from stock_minute_repair import quality
    q=await quality(ingestion,ticker,day,now)
    result.update(local_quality=q['status'],local_counts=q['counts'],range=q['range'],data_revision=q['dataset_revision'])
    c=ingestion.contract_for(ticker)
    if not (c.get('verified') and c.get('evidence_ref') and c.get('timestamp_label') in ('start','end') and c.get('volume_unit') in ('lots','shares')):
        return {**result,'status':'unavailable','reason_code':'source_contract_unverified'}
    result['contract_hash']=digest(c);indexes=[]
    for frame in (1,5):
        value=await asyncio.to_thread(cached,ingestion,ticker,day,str(frame))
        if value is None:indexes.append(None);continue
        payload,path=value
        indexes.append(source_index(payload,ticker,day,frame,c['timestamp_label']))
        result['sources'][str(frame)]={'evidence_ref':path,'payload_hash':digest(payload),'rows':len(payload['data'])}
    result.update(compare(q,*indexes),status='checked')
    return result
