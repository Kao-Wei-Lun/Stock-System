"""Dated corporate actions and session limits; never inferred from silent prices."""
import asyncio
from datetime import datetime,timedelta
import json
from pathlib import Path
from stock_bar_time import TZ
from stock_minute_dataset import aware,digest
from opportunity_queue import save_json


class StockReferenceEvidence:
    def __init__(self,folder,provider):
        self.folder=Path(folder)/'stock_reference';self.provider=provider;self.lock=asyncio.Lock();self.attempts={}

    async def corporate(self,now):
        path=self.folder/'corporate'/f'{now.date()}.json'
        if path.exists():return
        if self.lock.locked() or self.attempts.get(str(now.date())):return
        async with self.lock:
            self.attempts[str(now.date())]=True
            start=str((now-timedelta(days=75)).date());end=str((now+timedelta(days=10)).date())
            try:
                values={}
                for kind in ('dividends','capital_changes'):
                    payload=await self.provider.fetch_stock_research_reference(kind,start_date=start,end_date=end)
                    if not isinstance(payload,dict) or not isinstance(payload.get('data'),list):raise ValueError('reference_response_invalid')
                    if any(not row.get('symbol') or (not row.get('date') if kind=='dividends' else not row.get('haltDate') or not row.get('resumeDate')) for row in payload['data']):raise ValueError('reference_rows_incomplete')
                    values[kind]=payload
                record={'schema_version':'stock-reference-v1','from':start,'through':end,'source':'fubon_neo','available_at':datetime.now(TZ).isoformat(),'payloads':values}
                record['evidence_id']=digest(record)
                await asyncio.to_thread(save_json,path,record)
            except Exception as exc:
                from stock_minute_history import minute_failure
                await asyncio.to_thread(save_json,self.folder/'status.json',{'at':now.isoformat(),'status':'unavailable',**minute_failure(exc)})

    def corporate_status(self,ticker,start,end,cutoff):
        day=aware(cutoff)
        paths = sorted((self.folder/'corporate').glob('????-??-??.json'), reverse=True)
        for path in paths:
            if path.stem > day.date().isoformat():
                continue
            # The reference has a declared coverage range. Weekends and market
            # holidays do not by themselves invalidate a known, matching file.
            try:
                value=json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if aware(value['available_at'])>day or value['from']>start or value['through']<end:continue
            records=value['payloads'];symbol=ticker.split('.')[0];events=[]
            for row in records['dividends']['data']:
                if row.get('symbol')!=symbol:continue
                if not row.get('date'):return {}
                if start<=row['date']<=end:events.append(row)
            for row in records['capital_changes']['data']:
                if row.get('symbol')!=symbol:continue
                if not row.get('haltDate') or not row.get('resumeDate'):return {}
                if row['haltDate']<=end and row['resumeDate']>=start:events.append(row)
            return {'from':start,'through':end,'has_adjustment':bool(events),'evidence_ref':value['evidence_id'],'available_at':value['available_at'],'event_count':len(events)}
        return {}

    async def session(self,ticker,now):
        # One metadata request per admitted stock/day, before its candle request.
        path=self.folder/'sessions'/str(now.date())/(ticker+'.json')
        budget=getattr(self.provider,'budget',None)
        if budget and (budget.factor!=1 or budget.cooldown_seconds>0):return
        if path.exists() or (ticker,str(now.date())) in self.attempts:return
        self.attempts[ticker,str(now.date())]=True
        try:
            payload=await self.provider.fetch_stock_research_reference('ticker',symbol=ticker.split('.')[0])
            if payload.get('symbol')!=ticker.split('.')[0] or payload.get('date')!=str(now.date()):raise ValueError('session_reference_date_mismatch')
            value={'source':'fubon_neo','ticker':ticker,'date':str(now.date()),'available_at':datetime.now(TZ).isoformat(),'payload':payload};value['evidence_id']=digest(value)
            await asyncio.to_thread(save_json,path,value)
        except Exception as exc:
            from stock_minute_history import minute_failure
            await asyncio.to_thread(save_json,self.folder/'sessions'/str(now.date())/(ticker+'.error.json'),minute_failure(exc))

    def limits(self,ticker,day,cutoff):
        path=self.folder/'sessions'/day/(ticker+'.json')
        if not path.exists():return {}
        value=json.loads(path.read_text(encoding='utf-8'));row=value['payload']
        if aware(value['available_at'])>aware(cutoff):return {}
        # Only ordinary TWD round-lot stocks with continuous matching are in the
        # first execution model; disposition/unknown states are not tradable.
        valid=(row.get('securityType')=='01' and row.get('securityStatus')=='NORMAL' and row.get('boardLot')==1000 and row.get('tradingCurrency')=='TWD' and row.get('isDisposition') is False and row.get('matchingInterval')==0 and (row.get('canDayTrade') is True or row.get('canBuyDayTrade') is True))
        return {'verified':valid,'upper':row.get('limitUpPrice'),'lower':row.get('limitDownPrice'),'evidence_ref':value['evidence_id'],'available_at':value['available_at']}
