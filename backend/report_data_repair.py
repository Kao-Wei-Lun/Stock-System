"""Prioritized, bounded retries for report inputs, outside the live market session."""
import asyncio
from datetime import datetime, time, timedelta
import json
from pathlib import Path
from stock_bar_time import TZ
from tw_trading_calendar import calendar
from opportunity_tracking import load_frozen_plans, read_opportunity_snapshot
from opportunity_queue import save_json


class ReportDataRepair:
    def __init__(self, db, fetcher, chips, folder):
        self.db,self.fetcher,self.chips,self.folder=db,fetcher,chips,Path(folder)
        self.lock=asyncio.Lock()

    async def refresh(self, now=None):
        now=now or datetime.now(TZ)
        if self.lock.locked() or time(9)<=now.time().replace(tzinfo=None)<=time(13,35):return 0
        async with self.lock:
            target=calendar.previous_or_same(now.date() if now.hour>=17 else now.date()-timedelta(days=1))
            path=self.folder/'report_repairs'/f'jobs_{target}.json'
            prior=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'jobs':{}}
            plans=load_frozen_plans(self.folder,now)
            tracked=read_opportunity_snapshot(self.folder,target).get('items',[])
            tickers=list(dict.fromkeys(p['ticker'] for p in tracked+plans))[:20]
            # Remaining universe/history gaps remain handled by the existing full-market
            # history worker; this small priority lane cannot monopolize the provider.
            for ticker in tickers:
                for source in ('daily','chips'):
                    key=f'{ticker}:{source}';job=prior['jobs'].get(key,{})
                    if job.get('status')=='complete' or job.get('attempts',0)>=3:continue
                    attempts=job.get('attempts',0)+1
                    try:
                        if source=='daily':
                            rows=await self.db.get_recent_ohlcv_rows(ticker,limit=30,end_date=target)
                            if len(rows)<21 or str(rows[-1]['date'])[:10]!=target:
                                await asyncio.wait_for(self.fetcher.fetch_and_store(ticker,period='3mo',interval='1d',include_info=False),30)
                                rows=await self.db.get_recent_ohlcv_rows(ticker,limit=30,end_date=target)
                            complete=len(rows)>=21 and str(rows[-1]['date'])[:10]==target
                        else:
                            row=await asyncio.wait_for(self.chips.sync_ticker_snapshot(ticker,target_date=target),30)
                            complete=bool(row and str(row.get('snapshot_date'))==target)
                        job={'ticker':ticker,'source':source,'target_date':target,'status':'complete' if complete else 'unresolved','attempts':attempts}
                    except Exception as exc:
                        job={'ticker':ticker,'source':source,'target_date':target,'status':'unresolved','attempts':attempts,'error_type':type(exc).__name__}
                    job['checked_at']=datetime.now(TZ).isoformat();prior['jobs'][key]=job
                    save_json(path,prior)
                    await asyncio.sleep(.3)
            return sum(j['status']=='complete' for j in prior['jobs'].values())
