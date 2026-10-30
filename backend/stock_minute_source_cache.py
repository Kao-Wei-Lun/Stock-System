"""Bounded, durable historical requests through the existing shared pool."""
import asyncio
from datetime import datetime
import json
from stock_bar_time import TZ
from stock_minute_dataset import aware,digest
from stock_minute_history import MinuteDataError,minute_failure
from opportunity_queue import save_json


def check_payload(payload,ticker,day,timeframe):
    market='OTC' if ticker.endswith('.TWO') else 'TSE'
    if (payload.get('symbol'),payload.get('market'),str(payload.get('timeframe')))!=(ticker.split('.')[0],market,timeframe):
        raise MinuteDataError('source_contract_mismatch')
    if not isinstance(payload.get('data'),list) or any(str(aware(r['date']).date())!=day for r in payload['data']):
        raise MinuteDataError('source_contract_mismatch')
    return payload


def cached(ingestion,ticker,day,timeframe):
    root=ingestion.folder
    path=root/'minute_source_requests'/(digest([ticker,day,timeframe])+'.json')
    if path.exists():
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('payload_hash')!=digest(value['payload']):raise MinuteDataError('source_hash_mismatch')
        return check_payload(value['payload'],ticker,day,timeframe),str(path.relative_to(root))
    # Previously verified raw responses can be reused without another SDK call.
    for key in ([ticker,day,'sparse_v1'],[ticker,day]):
        path=root/'minute_source_contracts'/(digest(key)+'.json')
        if not path.exists():continue
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('payload_hash')!=digest(value['payloads']):raise MinuteDataError('source_hash_mismatch')
        for payload in value['payloads']:
            if str(payload.get('timeframe'))==timeframe:
                return check_payload(payload,ticker,day,timeframe),str(path.relative_to(root))
    return None


async def fetch(ingestion,ticker,day,timeframe,*,now=None,refresh=False):
    """Caller holds ingestion.lock. One new request per ticker/day/frame per date.

    Register BEFORE dispatch; an unknown interrupted request is never repeated.
    Retained response can be saved again after a storage error without refetching.
    """
    now=now or datetime.now(TZ)
    if not refresh:
        old=await asyncio.to_thread(cached,ingestion,ticker,day,timeframe)
        if old:return old[0],{'requests':0,'evidence_ref':old[1],'reused':True}
    key=digest([ticker,day,timeframe]);folder=ingestion.folder/'minute_source_requests'
    receipt=folder/str(now.date())/(key+'.json')
    if receipt.exists():
        record=json.loads(receipt.read_text(encoding='utf-8'))
        if record.get('state')!='received':raise MinuteDataError('request_already_attempted_today')
        if record.get('payload_hash')!=digest(record['payload']):raise MinuteDataError('source_hash_mismatch')
        return check_payload(record['payload'],ticker,day,timeframe),{'requests':0,'reused':True,'evidence_ref':str(receipt.relative_to(ingestion.folder))}
    budget=ingestion.budget
    if budget:
        if budget.factor!=1 or budget.cooldown_seconds>0:raise MinuteDataError('quota_guard')
        if hasattr(budget,'activity') and any(budget.activity().get(k,0) for k in ('queued_requests','inflight_requests')):raise MinuteDataError('existing_downloads_active')
    if not (await ingestion.storage_status())['allowed']:raise MinuteDataError('capacity_reached')
    record={'ticker':ticker,'date':day,'timeframe':timeframe,'requested_at':now.isoformat(),'state':'requested'}
    await asyncio.to_thread(save_json,receipt,record)
    try:
        payload=await ingestion.provider.fetch_stock_historical_candles(ticker.split('.')[0],from_date=day,to_date=day,timeframe=timeframe,adjusted=False,sort='asc')
        check_payload(payload,ticker,day,timeframe)
        record.update(state='received',payload=payload,payload_hash=digest(payload),received_at=datetime.now(TZ).isoformat())
        await asyncio.to_thread(save_json,receipt,record)
        await asyncio.to_thread(save_json,folder/(key+'.json'),record)
    except Exception as exc:
        # Do not replace a received response if only its second durable copy failed.
        if record['state']!='received':
            record.update(state='failed',failure=minute_failure(exc))
            await asyncio.to_thread(save_json,receipt,record)
        raise
    return payload,{'requests':1,'reused':False,'evidence_ref':str(receipt.relative_to(ingestion.folder))}
