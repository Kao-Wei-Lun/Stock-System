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


async def verify(ingestion,ticker,day,*,now=None,method='dense'):
    now=now or datetime.now(TZ)
    if day>=str(now.date()) or calendar.session(day)['status']!='open':raise MinuteDataError('completed_prior_session_required')
    if ingestion.lock.locked():raise MinuteDataError('collector_busy')
    budget=ingestion.budget
    if budget and (budget.factor!=1 or budget.cooldown_seconds>0):raise MinuteDataError('quota_guard')
    from capital_flow import instrument
    kind=instrument({'ticker':ticker});market='OTC' if ticker.endswith('.TWO') else 'TSE'
    if kind not in {'stock','etf','etn','fund','reit'}:raise MinuteDataError('unsupported_instrument')
    if method not in ('dense','sparse_v1'):raise MinuteDataError('invalid_verification_method')
    if method=='sparse_v1' and kind not in ('etn','reit'):raise MinuteDataError('sparse_etn_reit_only')
    folder=ingestion.folder/'minute_source_contracts';key=digest([ticker,day] if method=='dense' else [ticker,day,method]);path=folder/(key+'.json')
    if path.exists():
        import json
        return json.loads(path.read_text(encoding='utf-8'))['summary']
    async with ingestion.lock:
        if budget and hasattr(budget,'activity') and any(budget.activity().get(k,0) for k in ('queued_requests','inflight_requests')):raise MinuteDataError('existing_downloads_active')
        payloads=[];requests=0
        # Reuse immutable original responses for offline verification when present.
        cached=folder/(digest([ticker,day])+'.json')
        if method=='sparse_v1' and cached.exists():
            import json
            old=json.loads(cached.read_text(encoding='utf-8'))
            if old.get('payload_hash')!=digest(old['payloads']):raise MinuteDataError('source_hash_mismatch')
            payloads=old['payloads']
        for timeframe in (() if payloads else ('1','5')):
            payload=await ingestion.provider.fetch_stock_historical_candles(ticker.split('.')[0],from_date=day,to_date=day,timeframe=timeframe,adjusted=False,sort='asc')
            if payload.get('symbol')!=ticker.split('.')[0] or payload.get('market')!=market or not payload.get('data'):raise MinuteDataError('source_contract_mismatch')
            if any(str(aware(r['date']).date())!=day for r in payload['data']):raise MinuteDataError('source_contract_mismatch')
            payloads.append(payload)
            requests+=1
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
        if contract['verified']:
            existing=ingestion.contracts();existing[f'{market}:{kind}']=contract
            await asyncio.to_thread(save_json,ingestion.contract_path,{'contracts':existing})
        return summary
