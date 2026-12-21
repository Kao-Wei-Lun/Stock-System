"""Bounded scheduled minute-data refresh for frozen stock watch plans."""
import asyncio
from isolated_io import run_io
import json
from datetime import datetime, time, timedelta
from pathlib import Path
from time import monotonic
from opportunity_queue import admit, select_plans, save_json

from opportunity_tracking import TZ, timestamp, evaluate_intraday_plan, load_frozen_plans, persist_snapshot, read_opportunity_snapshot
from opportunity_context import build_intraday_context
from market_breadth import build_market_breadth
from portfolio_budget import read_profile
from tw_trading_calendar import CalendarUnavailable, calendar
from opportunity_research import daily_features, opening_retest
from history_diagnostics import history_context


class OpportunityService:
    def __init__(self, db, fetcher, log_dir, *, snapshot_provider=None, pipeline_mode=False, capital_flow=None):
        self.db, self.fetcher, self.log_dir = db, fetcher, Path(log_dir)
        self.snapshot_provider = snapshot_provider
        self.lock = asyncio.Lock()
        self._history_lock = asyncio.Lock()
        self._discovery = None
        self.pipeline_mode = pipeline_mode
        self._breadth = None
        self._collection_lock = asyncio.Lock()
        self._minute_collection_cursor = 0
        self._market_lock = asyncio.Lock()
        self._health = {}
        self._eligibility_cache = None
        self._market_roster_cache = None
        self.capital_flow = capital_flow
        self.flow_stream = None
        self.stock_plans = None
        self._flow_task = None
        self._flow_pending = None
        self._flow_coalesced = 0

    def _open(self, now):
        return calendar.session(now.date())['status'] == 'open' and time(9) <= now.time().replace(tzinfo=None) <= time(13, 35)

    def _select(self, now):
        plans = load_frozen_plans(self.log_dir, now)
        candidates = admit(self.log_dir, self._discovery, now) if self.pipeline_mode else []
        snapshot = self.snapshot(str(now.date()))
        states = [{'plan_id': key, 'execution_status': value} for key, value in (snapshot.get('plan_states') or {}).items()]
        if self.stock_plans:
            revised=self.stock_plans.active(now)
            candidates+=revised
            states+=revised
        return select_plans(plans, candidates, states + snapshot.get('items', []) + list((snapshot.get('plan_observations') or {}).values()), now, calendar.sessions_after, discovery=self._discovery)

    async def refresh_market(self, now=None):
        explicit_now = now
        now = now or datetime.now(TZ)
        if not self._open(now) or self._market_lock.locked(): return 0
        async with self._market_lock:
            started = monotonic()
            self._breadth = await self.collect_market_breadth(explicit_now)
            now = explicit_now or datetime.now(TZ)
            admit(self.log_dir, self._discovery, now)
            if self.flow_stream:
                selected,_=self._select(now)
                watchlist=[]
                try:
                    groups=await asyncio.wait_for(self.db.get_watchlist_groups(),2)
                    watchlist=[row for group in groups if group.get('name')!='全球大盤' for row in group['items']]
                except Exception as exc:
                    self._health['pressure_watchlist_error']=type(exc).__name__
                else:
                    self._health.pop('pressure_watchlist_error',None)
                flow=self.capital_flow.latest if self.capital_flow else {}
                liquid=[];catalog=[]
                if flow.get('as_of') and 0<=(now-timestamp(flow['as_of'])).total_seconds()<=180:
                    from capital_flow import finite
                    catalog=sorted((row for row in flow.get('windows',{}).get('5',{}).get('items',[])
                                    if finite(row.get('amount'))),key=lambda row:float(row['amount']),reverse=True)
                    liquid=[row for row in catalog if float(row['amount'])>=1_000_000]
                self.flow_stream.set_candidates(selected,watchlist=watchlist,liquid=liquid,catalog=catalog)
            self._health['market'] = {'as_of': now.isoformat(), 'duration_seconds': round(monotonic()-started, 3), 'status': self._breadth['status'], 'source_errors': self._breadth.get('source_errors', [])}
            return 0

    async def collect_minutes(self, now=None):
        now = now or datetime.now(TZ)
        if not self._open(now) or self._collection_lock.locked(): return 0
        async with self._collection_lock:
            started = monotonic()
            plans, _ = self._select(now)
            failures = []
            tickers = {}
            for plan in plans:
                ticker = plan['ticker']
                tickers[ticker] = tickers.get(ticker, False) or plan.get('schema_version', '').startswith('stock-observation-plan')
            pending = list(tickers)
            # Rotate through a bounded cycle when a provider connection stalls.
            # Several plans for one ticker share one candle request.
            cursor = self._minute_collection_cursor % max(1, len(pending))
            ordered = pending[cursor:] + pending[:cursor]
            attempted = 0
            # At most 20 admitted stocks per cycle; new research plans add one
            # dated metadata read per stock/day, then reuse it. This complements the
            # provider's shared quota limiter; evaluation never awaits downloads.
            for ticker in ordered:
                if monotonic() - started > 44:
                    break
                attempted += 1
                try:
                    with history_context(caller='intraday_observation', timeout_seconds=8):
                        count = await asyncio.wait_for(self.fetcher.fetch_and_store(ticker, period='1d', interval='1m', include_info=False), 8)
                    if count == 0: failures.append({'ticker': ticker, 'reason': 'empty_response', 'operation': 'candles'})
                except Exception as exc:
                    failures.append({'ticker': ticker, 'reason': type(exc).__name__, 'operation': 'candles'})
                if self.stock_plans and tickers[ticker]:
                    try:
                        await asyncio.wait_for(self.stock_plans.ingestion.reference.session(ticker, now), 6)
                    except Exception as exc:
                        failures.append({'ticker': ticker, 'reason': type(exc).__name__, 'operation': 'reference'})
                await asyncio.sleep(.3)
            self._minute_collection_cursor = cursor + attempted
            self._health['minutes'] = {'as_of': now.isoformat(), 'completed_at': datetime.now(TZ).isoformat(),
                'duration_seconds': round(monotonic()-started, 3), 'requested': attempted,
                'scheduled': len(pending), 'deferred': len(pending) - attempted, 'failures': failures}
            return 0

    async def backfill_plan_history(self, now=None):
        """Separate scheduled work: historical downloads never delay live evaluation."""
        now=now or datetime.now(TZ)
        backfill=getattr(self.fetcher,'backfill_stock_minutes',None)
        if not callable(backfill) or self._history_lock.locked():return 0
        async with self._history_lock:
            if self.pipeline_mode:
                await self.prepare_daily_features(now)
            folder=self.log_dir/'minute_backfill'/str(now.date());folder.mkdir(parents=True,exist_ok=True)
            selected, _ = self._select(now)
            observations=list((self.snapshot(str(now.date())).get('plan_observations') or {}).values())
            damaged=[p for p in observations if (p.get('minute_coverage') or {}).get('missing_minutes',0)>0]
            tickers=list(dict.fromkeys(p['ticker'] for p in damaged + selected + load_frozen_plans(self.log_dir,now)))[:20]
            count=0
            for ticker in tickers:
                path=folder/(ticker+'.json')
                if path.exists():
                    prior=json.loads(path.read_text(encoding='utf-8'))
                    if (prior.get('status') != 'unavailable' and ticker not in {p['ticker'] for p in damaged}) or prior.get('attempts',1) >= 3: continue
                try:result=await asyncio.wait_for(backfill(ticker,str(now.date()-timedelta(days=14)),str(now.date() if ticker in {p['ticker'] for p in damaged} else now.date()-timedelta(days=1))),30)
                except Exception as exc:
                    from stock_minute_history import minute_failure
                    result={'ticker':ticker,'status':'unavailable',**minute_failure(exc)}
                result['attempts']=(prior.get('attempts',1)+1) if path.exists() else 1
                result.update(last_attempt_at=now.isoformat(), next_retry_at=(now+timedelta(minutes=30)).isoformat() if result['attempts']<3 else None,
                              coverage_status='pending_recheck', notice='取得資料不等於缺口已解決，下一輪確認重新檢查')
                path.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8');count+=1
                await asyncio.sleep(.3)
            return count

    async def prepare_daily_features(self, now):
        path = self.log_dir/'opportunity_features'/f'features_{now.date()}.json'
        if path.exists(): return
        prior = calendar.previous_or_same(now.date()-timedelta(days=1))
        manager=getattr(self.fetcher,'_fubon_manager',None)
        if manager is not None:
            from fubon_data_fetcher import _rows_from_fubon_candles
            for ticker,symbol in (('^TWII','IX0001'),('^TWOII','IX0043')):
                rows=await self.db.get_recent_ohlcv_rows(ticker,limit=23,end_date=prior)
                if len(rows)<23 or str(rows[-1]['date'])[:10]!=prior or any(r.get('price_basis')!='unadjusted' for r in rows):
                    try:
                        payload=await asyncio.wait_for(manager.fetch_stock_historical_candles(symbol,
                            from_date=str(now.date()-timedelta(days=80)),to_date=prior,timeframe='D',adjusted=False,sort='asc'),20)
                        if (payload or {}).get('symbol')!=symbol:raise ValueError('指數來源身份不符')
                        await self.db.upsert_ohlcv_batch(
                            ticker, _rows_from_fubon_candles(payload, price_basis='unadjusted'), '1d',
                        )
                    except Exception as exc:
                        self._health.setdefault('features',{})[ticker]=type(exc).__name__
        universe = await self.db.list_tw_equity_universe(active_only=True, include_etf=False, markets=['TSE','OTC'])
        sectors = {r['ticker']:r.get('sector') for r in universe}
        tickers = list(sectors)+['^TWII','^TWOII']
        rows_by_ticker = {}
        for offset in range(0,len(tickers),50):
            batch=tickers[offset:offset+50]
            sql=' UNION ALL '.join('(SELECT ticker,date,close,source FROM ohlcv WHERE ticker=%s AND `interval`=\'1d\' AND date<=%s ORDER BY date DESC LIMIT 21)' for _ in batch)
            rows=await asyncio.wait_for(self.db._fetchall(sql,tuple(v for t in batch for v in (t,prior))),15)
            for r in rows: rows_by_ticker.setdefault(r['ticker'],[]).append(r)
        features=daily_features(rows_by_ticker,sectors,prior)
        save_json(path,{'date':str(now.date()),'source_date':prior,'generated_at':datetime.now(TZ).isoformat(),'features':features})

    def _features(self, now):
        path=self.log_dir/'opportunity_features'/f'features_{now.date()}.json'
        if not path.exists(): return {}
        value=json.loads(path.read_text(encoding='utf-8'))
        if timestamp(value['generated_at']) > now: return {}  # Historical replay cannot borrow later features.
        return value['features']

    async def collect_market_breadth(self, now=None):
        # Each input has a bounded wait. One failed market must not discard the
        # other, and a prior successful result is never reused as fresh evidence.
        requested_at = now or datetime.now(TZ)
        started = monotonic()
        receipts = {}
        async def fetch_market(market):
            try:
                # Keep one scheduled request per market per minute. A 10s cache
                # allowance leaves room for the bounded 8s fetch within the 95s
                # continuity limit, even if the prior sample reused a UI fetch.
                from fubon_market_snapshot_provider import FubonMarketSnapshotProvider
                options = {'max_age_seconds': 10} if isinstance(self.snapshot_provider, FubonMarketSnapshotProvider) else {}
                return await asyncio.wait_for(self.snapshot_provider.fetch_snapshot(market, **options), 8)
            finally:
                receipts[market] = (now or datetime.now(TZ)).isoformat()
        results, errors = [None, None, None], []
        if self.snapshot_provider is not None:
            async def read_universe():
                day = requested_at.date()
                cached = self._market_roster_cache
                if self.pipeline_mode and now is None and cached and cached[0] == day and monotonic() - cached[1] < 300:
                    return cached[2]
                rows = await asyncio.wait_for(
                    self.db.list_tw_equity_universe(active_only=True, include_etf=True, markets=['TSE', 'OTC']), 8)
                if self.pipeline_mode and now is None and rows:
                    self._market_roster_cache = (day, monotonic(), rows)
                return rows

            results = await asyncio.gather(
                read_universe(),
                *(fetch_market(market) for market in ('TSE', 'OTC')),
                return_exceptions=True,
            )
            for index, result in enumerate(results):
                if isinstance(result, BaseException):
                    errors.append({'component': ('universe', 'TSE', 'OTC')[index], 'error_type': type(result).__name__})
                    results[index] = None
        else:
            errors.append({'component': 'provider', 'error_type': 'NotConfigured'})
        eligibility = {}
        as_of = now or datetime.now(TZ)
        # Freeze side evidence before eligibility, disk I/O and baseline analysis.
        # A later live view can contain trades after the market sampling cutoff.
        stream = self.flow_stream.view(as_of) if self.flow_stream and self.capital_flow else {}
        if self.pipeline_mode and results[0] is not None:
            try:
                cache=self._eligibility_cache
                roster = frozenset(r['ticker'] for r in results[0])
                if not cache or cache[0]!=str(as_of.date()) or cache[3]!=roster or monotonic()-cache[1]>600:
                    from market_breadth import _quote_reason
                    valid={q['ticker'] for payload in results[1:] if isinstance(payload,dict) for q in payload.get('data',[]) if q.get('ticker') and not _quote_reason(q,as_of)}
                    eligibility=await asyncio.wait_for(self.db.get_tw_day_exclusions([r['ticker'] for r in results[0]],str(as_of.date()),valid),8)
                    self._eligibility_cache=(str(as_of.date()),monotonic(),eligibility,roster)
                else: eligibility=cache[2]
                excluded={r['ticker'] for r in eligibility.get('exclusions',[])}
                results[0]=[r for r in results[0] if r['ticker'] not in excluded]
                for i in (1,2):
                    if isinstance(results[i],dict):results[i]={**results[i],'data':[q for q in results[i].get('data',[]) if q.get('ticker') not in excluded]}
            except Exception as exc:
                errors.append({'component':'dated_eligibility','error_type':type(exc).__name__})
        captured = None
        if self.capital_flow is not None:
            captured = await run_io('flow-capture', self.capital_flow.capture, dict(zip(('TSE','OTC'),results[1:])), as_of, results[0])
            self._health['snapshot_validation'] = {
                'as_of': as_of.isoformat(), 'rejections': captured.get('rejections', {}),
                'accepted': sorted(captured['frames']),
            }
        result = build_market_breadth(results[0], dict(zip(('TSE', 'OTC'), results[1:])), as_of)
        result['dated_eligibility'] = eligibility
        result['source_errors'] = errors
        result['collection'] = {'requested_at': requested_at.isoformat(), 'received_at': receipts,
                                'duration_seconds': round(monotonic()-started, 3)}
        if self.capital_flow is not None:
            work=(captured, as_of, result, results[0], dict(zip(('TSE','OTC'),results[1:])), stream)
            if self.pipeline_mode and now is None:
                # One active analysis + one latest pending revision, never an
                # unbounded queue. Every raw capture was durably saved above.
                if self._flow_pending is not None:self._flow_coalesced += 1
                self._flow_pending=work
                if self._flow_task is None or self._flow_task.done():
                    self._flow_task=asyncio.create_task(self._drain_flow(), name='flow-analysis')
            else:
                await self._analyse_flow(work)
        if self.capital_flow is None:
            await self._analyse_discovery(results[0],dict(zip(('TSE','OTC'),results[1:])),as_of)
        return result

    async def _analyse_flow(self, work):
        captured, as_of, breadth, universe, snapshots, stream = work
        from market_coverage import build_coverage, save_coverage
        result=await run_io('flow-write', self.capital_flow.ingest, {}, as_of, captured=captured)
        coverage=build_coverage(result,breadth,stream,as_of)
        await run_io('flow-write',save_coverage,self.log_dir,coverage)
        await self._analyse_discovery(universe,snapshots,as_of)
        self._health['flow_analysis'] = {
            'status': 'rejected' if result['source_errors'] else 'available',
            'as_of': as_of.isoformat(), 'coalesced': self._flow_coalesced,
            'valid_by_window': {w: part['valid'] for w, part in result['windows'].items()},
        }

    async def _analyse_discovery(self, universe, snapshots, as_of):
        from market_discovery import discover, save_discovery
        def analyse():
            return save_discovery(self.log_dir,discover(universe,snapshots,as_of,features=self._features(as_of)))
        self._discovery=await run_io('flow-write',analyse)

    async def _drain_flow(self):
        while self._flow_pending is not None:
            work=self._flow_pending;self._flow_pending=None
            try:
                await self._analyse_flow(work)
            except Exception as exc:
                self._health['flow_analysis']={'status':'failed','error_type':type(exc).__name__,
                    'as_of':work[1].isoformat(),'notice':'原始快照已保存；區間分析失敗，不視為完整資料。'}

    async def evaluate(self, now=None):
        explicit_now = now
        now = now or datetime.now(TZ)
        if calendar.session(now.date())['status'] != 'open' or not time(9) <= now.time().replace(tzinfo=None) <= time(13, 35):
            return 0
        if self.lock.locked():
            return 0
        async with self.lock:
            started = monotonic()
            if not self.pipeline_mode:
                await self.refresh_market(now)
            plans, queue = self._select(now)
            active_ids = {i.get('plan_id') for i in self.snapshot(now.date().isoformat()).get('items', [])
                          if i.get('execution_status') == 'triggered'}
            plans.sort(key=lambda p: p['plan_id'] not in active_ids)
            items, cache = [], {}
            for plan in plans[:20]:
                ticker = plan['ticker']
                try:
                    if plan.get('schema_version')=='stock-observation-plan-v2' and self.stock_plans:
                        items.append(await asyncio.wait_for(self.stock_plans.evaluate(plan,now),5))
                        cache.setdefault(ticker,None)
                        continue
                    if ticker not in cache:
                        # Existing hybrid provider prefers the configured Taiwan
                        # feed. No external notification or order is dispatched.
                        if not self.pipeline_mode:
                            try:
                                with history_context(caller='intraday_observation', timeout_seconds=8):
                                    await asyncio.wait_for(self.fetcher.fetch_and_store(ticker, period='5d', interval='1m', include_info=False), timeout=8)
                            except Exception:
                                pass  # Stored bars are still evaluated with freshness checks.
                        start = min((now.date() - timedelta(days=30)).isoformat(),
                                    min(p['signal_date'] for p in plans[:20] if p['ticker'] == ticker))
                        minute = await asyncio.wait_for(self.db.get_ohlcv_range(ticker, start, now.isoformat(), interval='1m'), 3)
                        daily = await asyncio.wait_for(self.db.get_ohlcv_range(ticker, start, now.date().isoformat(), interval='1d'), 3)
                        row_days = {timestamp(r.get('time') or r['date']).date().isoformat() for r in minute + daily}
                        open_days = {d for d in row_days if calendar.session(d)['status'] == 'open'}
                        minute = [r for r in minute if timestamp(r.get('time') or r['date']).date().isoformat() in open_days]
                        daily = [r for r in daily if str(r['date'])[:10] in open_days]
                        cache[ticker] = (minute, [str(r['date'])[:10] for r in daily], build_intraday_context(minute, daily, now))
                    minute, dates, context = cache[ticker]
                    # Include expected sessions even when both daily and minute
                    # sources miss an entire trading day. Holidays add no age.
                    dates = calendar.sessions_after(plan['signal_date'], now.date())
                    no_trade=self.flow_stream.no_trade(ticker,now) if self.flow_stream else ()
                    item = evaluate_intraday_plan(plan, minute, now, dates,no_trade=no_trade)
                    repair_path=self.log_dir/'minute_backfill'/str(now.date())/(ticker+'.json')
                    if repair_path.exists():
                        item['repair']=json.loads(repair_path.read_text(encoding='utf-8'))
                        item['repair']['coverage_status']='resolved' if item.get('minute_coverage',{}).get('missing_minutes')==0 else 'unresolved'
                    item.update(context)
                    item['same_time_volume_ratio'] = context['same_time_volume']['ratio']
                    if plan.get('created_at'):
                        item['opening_retest'] = opening_retest(minute, plan['created_at'], now)
                    items.append(item)
                except Exception as exc:
                    items.append({**plan, 'execution_status': 'data_unavailable', 'status_label': '資料不足',
                                  'quality': 'unavailable', 'reasons': [f'資料讀取失敗：{type(exc).__name__}'],
                                  'events': [], 'watchlist_only': True, 'actionable_observation': False})
            self._health['evaluation'] = {'as_of': now.isoformat(), 'duration_seconds': round(monotonic()-started, 3),
                'tracked_stocks': len(cache), 'current_count': sum(i.get('quality') == 'current' for i in items),
                'status': 'complete' if all(i.get('quality') == 'current' for i in items) else 'partial'}
            if self.capital_flow:
                from flow_research import observe
                observed_now=explicit_now or datetime.now(TZ)
                await asyncio.to_thread(observe,self.log_dir,items,self.capital_flow.latest,
                                        self.flow_stream.view(observed_now) if self.flow_stream else {},observed_now)
            snapshot = persist_snapshot(self.log_dir, items, explicit_now or datetime.now(TZ), omitted=sum(q['status']=='queued' for q in queue),
                                        market_breadth=self._breadth, risk_profile=read_profile(self.log_dir), discovery=self._discovery,
                                        pipeline=self._health, queue=queue)
            return snapshot['new_events']

    def snapshot(self, day=None, *, now=None):
        now = timestamp(now or datetime.now(TZ))
        today = now.date().isoformat()
        day = day or today
        snapshot = read_opportunity_snapshot(self.log_dir, day)
        session = calendar.session(day)
        snapshot['market_session'] = session
        wall_time = now.time()
        as_of = snapshot.get('as_of')
        if as_of:
            try:
                as_of = timestamp(as_of)
                if as_of.date().isoformat() != day or as_of > now:
                    as_of = None
            except (ValueError,TypeError):
                as_of = None
        if session['status'] != 'open':
            snapshot['status'] = 'market_closed' if session['status'] == 'closed' else 'calendar_unavailable'
            snapshot['notice'] = ('股票市場休市；舊紀錄僅供查閱。' if session['status'] == 'closed' else '日曆不可用，停止新觀察。') + session['reason']
            state = snapshot['status']
        elif day != today:
            state = 'historical' if as_of else 'archive_missing'
        elif wall_time < time(9):
            state = 'preopen'
        elif wall_time < time(9,15):
            state = 'warming_up'
        elif wall_time >= time(13,30):
            state = 'after_close'
        elif not as_of:
            state = 'awaiting_data'
        elif now-as_of > timedelta(minutes=3):
            state = 'stale'
        elif not snapshot.get('items'):
            state = 'no_plans'
        else:
            state = 'live'

        snapshot['display_state'] = state
        if state != 'live':
            for item in snapshot.get('items', []):
                item['actionable_observation'] = False
        if day == today and not as_of and state not in ('calendar_unavailable','awaiting_data'):
            try:
                previous_day = calendar.previous_or_same(now.date()-timedelta(days=1))
                previous = read_opportunity_snapshot(self.log_dir,previous_day)
                if previous.get('as_of'):
                    snapshot['previous_session'] = {'date':previous_day,'as_of':previous['as_of'],
                        'plan_count':len(previous.get('items',())),
                        'discovery_count':len((previous.get('market_discovery') or {}).get('items',()))}
            except (CalendarUnavailable,OSError,ValueError):
                pass  # A missing optional archive cannot change current-session status.
        return snapshot
