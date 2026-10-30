"""Finite source contract verification through the existing shared request pool."""
import asyncio
from datetime import datetime,timedelta,time
from math import isclose
from pathlib import Path
from stock_bar_time import TZ
from stock_minute_dataset import aware,digest,encoded
from stock_minute_history import MinuteDataError
from tw_trading_calendar import calendar

SOURCE='https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/historical/candles/'


def verify_labels(one,five):
    """Identify interval convention by reproducing independent five-minute bars.

    Require at least three complete five-bar groups and reject a competing
    convention. Sparse/no-trade groups are excluded, never filled artificially.
    """
    scores={};examples={}
    for label in ('start','end'):
        offset=1 if label=='end' else 0
        index={aware(r['date'])-timedelta(minutes=offset):r for r in one.get('data',[])}
        matches=[];mismatches=0
        for group in five.get('data',[]):
            start=aware(group['date'])-timedelta(minutes=5 if label=='end' else 0)
            if not time(9)<=start.time().replace(tzinfo=None)<=time(13,20):continue
            rows=[index.get(start+timedelta(minutes=i)) for i in range(5)]
            if any(r is None for r in rows):continue
            expected={'open':rows[0]['open'],'high':max(r['high'] for r in rows),'low':min(r['low'] for r in rows),'close':rows[-1]['close'],'volume':sum(r['volume'] for r in rows)}
            if all(isclose(float(group[k]),float(v),rel_tol=1e-7,abs_tol=1e-6) for k,v in expected.items()):matches.append(start.isoformat())
            else:mismatches+=1
        scores[label]={'matches':len(matches),'mismatches':mismatches};examples[label]=matches[:3]
    winners=[k for k,v in scores.items() if v['matches']>=3 and v['mismatches']==0]
    return {'timestamp_label':winners[0] if len(winners)==1 else 'unknown','comparison':scores,'example_blocks':examples}


async def verify(ingestion,ticker,day,*,now=None,method='dense',promote=True):
    now=now or datetime.now(TZ)
    if day>=str(now.date()) or calendar.session(day)['status']!='open':raise MinuteDataError('completed_prior_session_required')
    if ingestion.lock.locked():raise MinuteDataError('collector_busy')
    from capital_flow import instrument
    kind=instrument({'ticker':ticker});market='OTC' if ticker.endswith('.TWO') else 'TSE'
    if kind not in {'stock','etf','etn','fund','reit'}:raise MinuteDataError('unsupported_instrument')
    if method not in ('dense','sparse_v1'):raise MinuteDataError('invalid_verification_method')
    if method=='sparse_v1' and kind not in ('etn','reit'):raise MinuteDataError('sparse_etn_reit_only')
    folder=ingestion.folder/'minute_source_contracts';key=digest([ticker,day] if method=='dense' else [ticker,day,method]);path=folder/(key+'.json')
    if path.exists():
        import json
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('payload_hash')!=digest(value['payloads']):raise MinuteDataError('source_hash_mismatch')
        return {**value['summary'],'requests':0,'reused':True}
    async with ingestion.lock:
        payloads=[];requests=0
        from stock_minute_source_cache import fetch
        for timeframe in ('1','5'):
            payload,receipt=await fetch(ingestion,ticker,day,timeframe,now=now)
            if payload.get('symbol')!=ticker.split('.')[0] or payload.get('market')!=market or not payload.get('data'):raise MinuteDataError('source_contract_mismatch')
            if any(str(aware(r['date']).date())!=day for r in payload['data']):raise MinuteDataError('source_contract_mismatch')
            payloads.append(payload)
            requests+=receipt['requests']
        if len(payloads)!=2 or any(p.get('symbol')!=ticker.split('.')[0] or p.get('market')!=market or any(str(aware(r['date']).date())!=day for r in p['data']) for p in payloads):raise MinuteDataError('source_contract_mismatch')
        if method=='sparse_v1':
            from stock_sparse_contract import verify_sparse, qualified_dates
            finding=verify_sparse(*payloads)
            dates=await asyncio.to_thread(qualified_dates,folder,ticker,finding['timestamp_label'])
            finding['qualified_dates']=sorted(set(dates+[day])) if finding['timestamp_label']!='unknown' else []
        else:finding=verify_labels(*payloads)
        contract={'verified':finding['timestamp_label']!='unknown','evidence_ref':f'minute_source_contracts/{key}.json','instrument_type':kind,
                  'timestamp_label':finding['timestamp_label'],'volume_unit':'lots','daily_volume_unit':'shares','daily_price_basis':'unadjusted','daily_evidence_ref':SOURCE,
                  'verified_at':datetime.now(TZ).isoformat(),'documentation':SOURCE,'verification_method':'independent_1m_5m_aggregation_v1','sample_ticker':ticker,'sample_date':day}
        if method=='sparse_v1':
            contract.update(verified=len(finding['qualified_dates'])>=3,verification_method=finding['verification_method'],qualified_dates=finding['qualified_dates'])
        summary={'ticker':ticker,'market':market,'instrument_type':kind,'date':day,'requests':requests,'verified':contract['verified'],**finding,'evidence_ref':contract['evidence_ref']}
        value={'summary':summary,'contract':contract,'payloads':payloads,'payload_hash':digest(payloads)}
        from opportunity_queue import save_json
        await asyncio.to_thread(save_json,path,value)
        if contract['verified'] and promote:
            existing=ingestion.contracts();existing[f'{market}:{kind}']=contract
            await asyncio.to_thread(save_json,ingestion.contract_path,{'contracts':existing})
        return summary


async def verify_history(ingestion,ticker,days,*,dry_run=True,now=None):
    """Exactly three completed dates, bounded and resumable from durable responses."""
    from stock_minute_repair import validate
    from stock_minute_source_cache import cached
    from capital_flow import instrument
    now=now or datetime.now(TZ)
    if len(days)!=3 or len(set(days))!=3:raise MinuteDataError('three_distinct_dates_required')
    if instrument({'ticker':ticker}) not in ('etn','reit'):raise MinuteDataError('sparse_etn_reit_only')
    for day in days:validate(ticker,day,now)
    days=sorted(days);estimates=[]
    for day in days:
        missing=0
        for n in ('1','5'):
            if await asyncio.to_thread(cached,ingestion,ticker,day,n) is None:missing+=1
        estimates.append({'date':day,'estimated_requests':missing})
    result={'ticker':ticker,'dates':days,'dry_run':dry_run,'estimated_requests':sum(r['estimated_requests'] for r in estimates),
            'estimates':estimates,'maximum_requests':6,'requests':0,'items':[],
            'notice':'三個歷史完成交易日；相符仍須唯一時間解釋，不能用缺棒推定無成交。'}
    if dry_run:return result
    receipt_paths=[ingestion.folder/'minute_source_requests'/str(now.date())/(digest([ticker,day,n])+'.json') for day in days for n in ('1','5')]
    existed={p for p in receipt_paths if p.exists()}
    for day in days:
        try:
            value=await verify(ingestion,ticker,day,now=now,method='sparse_v1',promote=False)
            result['items'].append(value);result['requests']+=value['requests']
            if value['timestamp_label']=='unknown':
                result.update(status='blocked',reason='ambiguous_or_inconsistent_source');break
        except Exception as exc:
            from stock_minute_history import minute_failure
            result.update(status='blocked',reason=minute_failure(exc)['reason_code']);break
    else:
        labels={r['timestamp_label'] for r in result['items']}
        result.update(status='verified' if len(labels)==1 else 'blocked',reason=None if len(labels)==1 else 'timestamp_convention_changed')
        if result['status']=='verified':
            import json
            from opportunity_queue import save_json
            async with ingestion.lock:
                last=json.loads((ingestion.folder/result['items'][-1]['evidence_ref']).read_text(encoding='utf-8'))
                contract={**last['contract'],'verified':True,'qualified_dates':days,'verified_at':datetime.now(TZ).isoformat()}
                existing=ingestion.contracts();market='OTC' if ticker.endswith('.TWO') else 'TSE'
                existing[f'{market}:{instrument({"ticker":ticker})}']=contract
                await asyncio.to_thread(save_json,ingestion.contract_path,{'contracts':existing})
                result['contract_activated']=True
    result['requests']=sum(p.exists() and p not in existed for p in receipt_paths)
    result['checked_at']=datetime.now(TZ).isoformat()
    from opportunity_queue import save_json
    path=ingestion.folder/'minute_source_batches'/(digest([ticker,days,result['checked_at']])+'.json')
    result['evidence_ref']=str(path.relative_to(ingestion.folder))
    await asyncio.to_thread(save_json,path,result)
    return result
