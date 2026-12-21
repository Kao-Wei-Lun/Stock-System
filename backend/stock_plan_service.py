"""Local evidence admission for next-session plans; never calls a market provider."""
import asyncio
from datetime import datetime, date, timedelta
from statistics import median, mean
from pathlib import Path
from stock_bar_time import TZ
from stock_minute_dataset import aware, digest, select_observations
from stock_observation_plans import PlanStore, evaluate_plan, number
from stock_strategy_registry import strategy
from tw_trading_calendar import calendar


def daily_features(rows, index, expected_dates):
    rows=sorted(rows,key=lambda r:str(r['date']))
    by_date={str(r['date'])[:10]:r for r in rows}
    if any(d not in by_date for d in expected_dates):return {},['daily_history_incomplete']
    rows=[by_date[d] for d in expected_dates]
    if len(rows)<23 or any(any(not number(r.get(k)) or r[k]<=0 for k in ('open','high','low','close')) for r in rows):return {},['daily_prices_invalid']
    if any(not number(r.get('volume')) or r['volume']<0 for r in rows):return {},['daily_volume_unknown']
    benchmark={str(r['date'])[:10]:r for r in index}
    if any(d not in benchmark or not number(benchmark[d].get('close')) or benchmark[d]['close']<=0 for d in (expected_dates[-1],expected_dates[-6])):return {},['benchmark_missing']
    closes=[r['close'] for r in rows];last=rows[-1]
    true_ranges=[max(r['high']-r['low'],abs(r['high']-p['close']),abs(r['low']-p['close'])) for p,r in zip(rows,rows[1:])]
    benchmark_closes=[benchmark[d]['close'] for d in expected_dates[-20:] if d in benchmark and number(benchmark[d].get('close')) and benchmark[d]['close']>0]
    regime='unknown'
    if len(benchmark_closes)==20:
        change=benchmark_closes[-1]/benchmark_closes[-6]-1;average=mean(benchmark_closes)
        regime='strong' if benchmark_closes[-1]>average and change>0 else 'weak' if benchmark_closes[-1]<average and change<0 else 'mixed'
    return {'close':last['close'],'high':last['high'],'low':last['low'],'h20':max(r['high'] for r in rows[-21:-1]),
            'ma5':mean(closes[-5:]),'ma20':mean(closes[-20:]),'ma20_prior3':mean(closes[-23:-3]),'atr14':mean(true_ranges[-14:]),
            'volume_shares':last['volume'],'volume_median20':median(r['volume'] for r in rows[-21:-1]),
            'liquidity_median_twd':median(r.get('turnover') if number(r.get('turnover')) else r['close']*r['volume'] for r in rows[-20:]),
            'liquidity_method':'turnover_or_close_times_shares_proxy','market_regime':regime,
            'relative_5d':closes[-1]/closes[-6]-benchmark[expected_dates[-1]]['close']/benchmark[expected_dates[-6]]['close']},[]


def daily_plan_sessions(source_day):
    dates=[]
    day=source_day
    while len(dates)<23 and (source_day-day).days<70:
        status=calendar.session(day)['status']
        if status=='unknown':break
        if status=='open':dates.append(str(day))
        day-=timedelta(days=1)
    return list(reversed(dates))


def verified_price_basis(rows):
    return bool(rows) and all(r.get('price_basis')=='unadjusted' and r.get('source')=='fubon_neo' for r in rows)


def benchmark_ticker(ticker):
    return '^TWOII' if ticker.endswith('.TWO') else '^TWII'


def verified_daily_series(rows,dates):
    return verified_price_basis(rows) and [str(row['date'])[:10] for row in rows]==dates


class StockPlanService:
    def __init__(self,db,folder,ingestion):
        self.db,self.folder,self.ingestion=db,Path(folder),ingestion
        self.store=PlanStore(self.folder/'stock_observation_plans'/'plans.sqlite3')

    async def draft(self,ticker,identity,report_date,target_session,dataset_ids,*,now=None,plan_id=None,expected_revision=None,origin='manual'):
        from stock_research_settings import enabled
        if not enabled('observation_plans'):raise ValueError('feature_disabled')
        now=now or datetime.now(TZ);strategy(identity)
        source_day=date.fromisoformat(str(report_date));target=date.fromisoformat(str(target_session))
        if source_day>=target or target<now.date() or source_day>now.date():raise ValueError('invalid_plan_dates')
        if source_day==now.date() and now.hour<14:raise ValueError('daily_session_not_finished')
        if calendar.session(source_day)['status']!='open' or calendar.session(target)['status']!='open':raise ValueError('calendar_not_open')
        if calendar.sessions_after(source_day,target)!=[str(target)]:raise ValueError('target_must_be_next_session')
        reasons=[];datasets=[];universe=None;universe_id=None
        for key in dataset_ids:
            data=await self.db.get_minute_manifest('minute_dataset_manifests',key)
            if not data:raise ValueError('dataset_not_found')
            if not data.get('selected') or any(r['ticker']!=ticker for r in data['selected']):raise ValueError('dataset_ticker_mismatch')
            if aware(data['cutoff'])>now or any(r['bar_start'][:10]>str(source_day) for r in data['selected']):raise ValueError('future_dataset')
            if not data.get('quality') or any(q['status']!='complete' for q in data['quality']):reasons.append('minute_dataset_incomplete')
            if data.get('mode')!='as_observed':reasons.append('reconstructed_dataset')
            candidate=await self.db.get_minute_manifest('minute_universe_manifests',data['universe_id'])
            if not candidate:reasons.append('universe_missing')
            elif universe and universe_id!=data['universe_id']:raise ValueError('mixed_universe')
            else:universe=candidate;universe_id=data['universe_id']
            datasets.append(data)
        member=next((m for m in (universe or {}).get('members',[]) if m['ticker']==ticker),{})
        if member.get('instrument_type')!='stock':raise ValueError('stock_only_plan')
        if not any(r['bar_start'][:10]==str(source_day) for data in datasets for r in data['selected']):
            reasons.append('source_session_dataset_missing')
        dates=daily_plan_sessions(source_day)
        daily_query={'limit':23,'end_date':str(source_day),'known_before':now.timestamp()}
        benchmark=benchmark_ticker(ticker)
        rows,index=await asyncio.gather(self.db.get_recent_ohlcv_rows(ticker,**daily_query),
                                      self.db.get_recent_ohlcv_rows(benchmark,**daily_query))
        reference=getattr(self.ingestion,'reference',None)
        if reference and len(dates)==23:
            # Charts can refresh a benchmark from another vendor. Keep the
            # dated, unadjusted research evidence independent of that cache.
            if not verified_daily_series(rows,dates):
                rows=await asyncio.to_thread(reference.daily_rows,ticker,dates,now) or rows
            if not verified_daily_series(index,dates):
                index=await asyncio.to_thread(reference.daily_rows,benchmark,dates,now) or index
        from fastapi.encoders import jsonable_encoder
        rows,index=jsonable_encoder(rows),jsonable_encoder(index)
        features={}
        if verified_price_basis(rows) and verified_price_basis(index):
            features,failures=daily_features(rows,index,dates);reasons+=failures
        else:
            reasons.append('daily_price_basis_unverified')
        contract=self.ingestion.contract_for(ticker)
        if contract.get('daily_volume_unit')!='shares' or contract.get('daily_price_basis')!='unadjusted' or not contract.get('daily_evidence_ref'):reasons.append('daily_source_contract_unverified')
        if any(r.get('source')!='fubon_neo' for r in rows+index):reasons.append('daily_source_unverified')
        # Daily corporate actions must be reviewed before comparing unadjusted
        # prices; a missing events feed is not evidence of no split/dividend.
        actions=contract.get('corporate_action_checks',{})
        if reference and dates:actions=await asyncio.to_thread(reference.corporate_status,ticker,dates[0],str(target),now)
        if not dates or actions.get('from','9999')>dates[0] or actions.get('through','')<str(target) or not actions.get('evidence_ref') or actions.get('has_adjustment') is not False:reasons.append('corporate_action_basis_unverified')
        from afterhours_review import daily_review
        # A next-morning retry reviews the completed source session, not 08:00 of
        # that source day. Never extend a same-day cutoff beyond what is known.
        review_cutoff=min(now,datetime.combine(source_day,datetime.max.time(),TZ))
        review_key=(str(source_day),review_cutoff.isoformat())
        if getattr(self,'_review_key',None)==review_key:review=self._review_value
        else:
            review=await asyncio.to_thread(daily_review,self.folder,str(source_day),review_cutoff,basis='as_observed')
            self._review_key,self._review_value=review_key,review
        sample=next((r for r in review['comparison'] if r['ticker']==ticker),{})
        samples=sample.get('samples',[])
        features['activity_days']=len([r for r in samples if r['quality']=='available'])
        features['persistent_activity']=len(samples)>=5 and all(r['quality']=='available' for r in samples) and any(r.get('confirmed') for r in samples)
        if identity in ('baseline_opening_retest','heat_breakout_retest','sector_broadening'):
            from stock_sector_evidence import load_sector_features
            sector,missing=await asyncio.to_thread(load_sector_features,self.folder,dates,now,member.get('sector'))
            features.update(sector);reasons+=missing
        if identity=='baseline_opening_retest':
            # Reuse the frozen original feature calculation and relative-sector
            # gate. Missing dated feature files cannot become a positive gate.
            import json
            path=self.folder/'opportunity_features'/f'features_{target}.json'
            original=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            old=original.get('features',{}).get(ticker,{})
            valid=original.get('source_date')==str(source_day) and original.get('generated_at') and aware(original['generated_at'])<=now
            if not valid:reasons.append('baseline_features_unavailable')
            features['baseline_relative_sector_confirmed']=bool(valid and all(number(old.get(k)) and old[k]>0 for k in ('relative_5d_pp','relative_20d_pp','sector_relative_5d_pp')) and features.get('sector_up_pct',0)>=60 and features.get('sector_count',0)>=5)
        payload={'ticker':ticker,'instrument_type':'stock','sector':member.get('sector'),'strategy_id':identity,
                 'origin':origin,
                 'report_date':str(source_day),'target_session':str(target),'signal_date':str(source_day),'expiry_trading_bars':1,
                 'dataset_ids':dataset_ids,'features':features,'evidence_status':'verified' if not reasons else 'unavailable',
                 'evidence_reasons':sorted(set(reasons)),'evidence_available_at':now.isoformat(),
                 'evidence_hash':digest([rows,index,review['data_revision'],dataset_ids,contract]),
                 'source_evidence':{'daily_rows':rows,'benchmark_rows':index,'review_revision':review['data_revision'],'corporate_actions':actions},
                 'watchlist_only':True,'actionable_observation':False}
        # Normalize DB Decimal/date values without modifying the durable source.
        from fastapi.encoders import jsonable_encoder
        payload=jsonable_encoder(payload)
        return await asyncio.to_thread(self.store.write_plan,payload,plan_id=plan_id,expected_revision=expected_revision,now=now)

    def active(self,now):
        from stock_research_settings import enabled
        if not enabled('observation_plans'):return []
        self.store.expire_before(now)
        values=self.store.list(limit=200,active=True,target_session=str(now.date()))
        return [{**p,'execution_status':p.get('latest_event',{}).get('lifecycle_status','frozen'),
                 'last_evaluated_at':p.get('latest_event',{}).get('observed_at')} for p in values
                if p.get('latest_event',{}).get('lifecycle_status') not in ('cancelled','expired')]

    async def evaluate(self,plan,now):
        rows=await self.db.read_minute_observations(plan['ticker'],plan['target_session']+'T09:00:00+08:00',now.isoformat(),limit=10000)
        if len(rows)>=10000:result={'quality':'unavailable','lifecycle_status':'watching','signal_status':'watch_only','reason_code':'revision_limit'}
        else:result=evaluate_plan(plan,select_observations(rows,cutoff=now,mode='as_observed'),now)
        event=await asyncio.to_thread(self.store.event,plan,result,now=now)
        await asyncio.to_thread(self.store.export_signals,self.folder,str(now.date()))
        return {**plan,**result,'execution_status':{'watching':'watching','cancelled':'invalidated'}.get(result['lifecycle_status'],result['lifecycle_status']),
                'last_evaluated_at':now.isoformat(),'events':[],'observation_event_id':event['event_id'],
                'status_label':{'triggered':'條件已確認','watching':'待觀察','cancelled':'已失效','expired':'已到期'}.get(result['lifecycle_status'],'待觀察')}
