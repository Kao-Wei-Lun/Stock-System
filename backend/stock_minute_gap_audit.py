"""Retrospective, read-only source comparison; never certifies a no-trade minute."""
import asyncio
from collections import Counter
from datetime import date, datetime, timedelta
from math import isclose
import re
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
