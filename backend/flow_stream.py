"""Bounded stock-only stream consumer with separate immutable trade evidence."""
import asyncio
from collections import Counter, deque
from datetime import datetime, timedelta, time
import gzip
import json
from pathlib import Path
from queue import Queue, Empty, Full
from time import monotonic
from uuid import uuid4
from capital_flow import finite, NOTICE, instrument
from flow_subscription import EXTRA_TYPES, FlowSourceContracts
from flow_pressure_windows import pressure_window
from fubon_quote_provider import fubon_timestamp_to_iso
from stock_bar_time import instant
from opportunity_queue import save_json
from isolated_io import run_io

VERSION='stock-flow-stream-v1'


def unit_evidence(raw):
    total=raw.get('total') or {}
    amount,volume,average=total.get('tradeValue'),total.get('tradeVolume'),raw.get('avgPrice')
    if not all(finite(v,.000001) for v in (amount,volume,average)):return None
    ratio=float(amount)/float(volume)/float(average)
    factor=min((1,1000),key=lambda v:abs(v-ratio))
    if abs(ratio/factor-1)>.005:return None
    return {'factor':factor,'volume_unit':'share' if factor==1 else 'lot_1000',
            'method':'cumulative_amount_volume_average_reconciliation','relative_error':abs(ratio/factor-1),
            'trade_value':amount,'trade_volume':volume,'average_price':average}


def trade_side(raw):
    if raw.get('isTrial') or not raw.get('isContinuous') or raw.get('isOpen') or raw.get('isClose'):return 'unknown'
    bid,ask,price=raw.get('bid'),raw.get('ask'),raw.get('price')
    if not all(finite(v,.000001) for v in (bid,ask,price)) or float(bid)>=float(ask):return 'unknown'
    if float(price)>=float(ask):return 'buy_estimate'
    if float(price)<=float(bid):return 'sell_estimate'
    return 'unknown'


class StockFlowStream:
    def __init__(self, folder, pool=None, manager=None, capacity=10000):
        self.folder=Path(folder);self.pool=pool;self.manager=manager
        self.queue=Queue(maxsize=capacity);self.desired=frozenset();self.states={};self.counters=Counter()
        self.run_id=uuid4().hex;self.pending=[];self.latest={};self._health={}
        self._held={};self._last_unit_attempt={};self._drop_generation=0;self._last_flush=0;self._last_publish=0
        self._pressure_minute=None
        self._candidate_tickers=[]
        self._normal_priority=[]
        self._instrument_types={}
        self._normal_held={}
        self._probe_tickers={}
        self._last_probe_seen={}
        self.contracts=FlowSourceContracts(self.folder/'flow_stream'/'source_contracts.json')
        self._audit_date=None
        self._handler=self.enqueue

    def set_candidates(self, items, *, watchlist=(), liquid=(), catalog=()):
        def ticker_rows(rows):
            return {r['ticker']:r.get('instrument_type') or instrument(r)
                    for r in rows if r.get('ticker','').endswith(('.TW','.TWO'))}

        watched, plans, active, market = map(ticker_rows,(watchlist,items,liquid,catalog))
        types = {**watched,**plans,**active,**market}  # Explicit market classifications take precedence.
        supported = lambda ticker: self.contracts.supports(ticker,types[ticker])
        priority = list(dict.fromkeys([*[t for t in watched if supported(t)][:8],
                                       *[t for t in plans if supported(t)][:8],
                                       *[t for t in active if supported(t)],
                                       *[t for t in plans if supported(t)]]))
        ordinary=[ticker for ticker in priority if types[ticker]=='stock']
        extra=[ticker for ticker in dict.fromkeys([*priority,*market]) if types[ticker] in EXTRA_TYPES and supported(ticker)][:1]
        self._candidate_tickers=[*ordinary[:20-len(extra)],*extra]
        self._normal_priority=list(dict.fromkeys([*[t for t in watched if t in ordinary][:2],
            *[t for t in plans if t in ordinary and t not in watched][:1],
            *[t for t in active if t in ordinary and t not in watched and t not in plans][:1],*ordinary]))
        self._instrument_types={t:types.get(t,self._instrument_types.get(t,'stock'))
                                for t in {*self._candidate_tickers,*self._held}}
        self._probe_tickers={}
        for kind in EXTRA_TYPES:
            ticker=next((t for t in dict.fromkeys([*watched,*active,*market])
                         if (market.get(t) or active.get(t))==kind and not supported(t)),None)
            if ticker:
                self._probe_tickers[ticker]=kind
        self.contracts.samples={t:sample for t,sample in self.contracts.samples.items() if t in self._probe_tickers}
        self._last_probe_seen={t:seen for t,seen in self._last_probe_seen.items() if t in self._probe_tickers}

    def select_subscriptions(self, now, tick):
        from tw_trading_calendar import calendar
        if calendar.session(now.date())['status']!='open' or not time(9)<=now.time().replace(tzinfo=None)<=time(13,35):
            self._held.clear()
            self._normal_held.clear()
            return [], []
        self._held={t:v for t,v in self._held.items() if tick-v<600 and
                    self.contracts.supports(t,self._instrument_types.get(t,'stock'))}
        available=list(dict.fromkeys([*self._held,*self._candidate_tickers]))
        extra=[t for t in available if self._instrument_types.get(t,'stock') in EXTRA_TYPES][:1]
        selected=[t for t in available if self._instrument_types.get(t,'stock')=='stock'][:30-len(extra)]+extra
        for ticker in selected:
            self._held.setdefault(ticker,tick)
        self._normal_held={t:v for t,v in self._normal_held.items() if t in selected and tick-v<600}
        current=[t for t in self._normal_priority if t in selected]
        normal=list(dict.fromkeys([*self._normal_held,*current[:3],*extra,*current,*selected]))[:4]
        for ticker in normal:
            self._normal_held.setdefault(ticker,tick)
        return selected,normal

    async def maintain(self):
        now=instant(datetime.now().astimezone())
        selected,normal=self.select_subscriptions(now,monotonic())
        self.desired=frozenset(selected)
        if self.pool:
            await self.pool.set_source_tickers('stock-capital-flow-normal',normal,wait_for_assignments=False)
            await self.pool.set_source_tickers('stock-capital-flow',self.desired,wait_for_assignments=False)
            self._health['subscriptions']=self.pool.get_source_assignment_status('stock-capital-flow')
        self.states={t:s for t,s in self.states.items() if t in self.desired}
        if self.contracts.dirty:
            self.contracts.dirty=False
            try:
                await asyncio.to_thread(save_json,self.contracts.path,dict(self.contracts.verified))
            except OSError:
                self.contracts.dirty=True
                raise
        self._health['normal_priority_count']=len(normal)
        # Normal aggregates self-calibrate. Speed has no average/amount fields;
        # at most two read-only quote requests per maintenance cycle establish units.
        if self.manager:
            missing=[t for t in sorted(self.desired) if t in self.states and not self.states[t].get('unit') and monotonic()-self._last_unit_attempt.get(t,-9999)>600][:2]
            for ticker in missing:
                self._last_unit_attempt[ticker]=monotonic()
                try:
                    raw=await asyncio.wait_for(self.manager.fetch_stock_quote(ticker.split('.')[0]),5)
                    proof=unit_evidence(raw or {})
                    if proof and (raw or {}).get('symbol')==ticker.split('.')[0]:
                        state=self.states.get(ticker)
                        if state:
                            proof['available_at']=now.isoformat();state['unit']=proof
                except Exception as exc:self._health['unit_error']=type(exc).__name__
        self._health['as_of']=now.isoformat()
        if now.hour>=14 and self._audit_date!=str(now.date()):
            from flow_validation import audit,pressure_research_summary
            price_path=self.folder/'flow_price_evidence.json'
            prices=json.loads(price_path.read_text(encoding='utf-8')) if price_path.exists() else None
            result=await asyncio.to_thread(audit,self.folder,now,prices,(10,30,50),'2026-11-16')
            await asyncio.to_thread(save_json,self.folder/'flow_research'/f'audit_{now.date()}.json',result)
            activity_result=await asyncio.to_thread(audit,self.folder,now,prices,(10,30,50),'2026-11-16','flow_activity')
            await asyncio.to_thread(save_json,self.folder/'flow_activity'/f'audit_{now.date()}.json',activity_result)
            self._health['activity_research_gate']=activity_result['gate']
            from tw_trading_calendar import calendar
            if calendar.session(now.date())['status']=='open':
                pressure_result=await asyncio.to_thread(audit,self.folder,now,prices,(10,30,50),
                                                        experiment='pressure_confirmation')
                await asyncio.to_thread(save_json,self.folder/'flow_research'/f'pressure_audit_{now.date()}.json',pressure_result)
                await asyncio.to_thread(save_json,self.folder/'flow_research'/'pressure_latest.json',
                                        pressure_research_summary(pressure_result))
            self._health['research_gate']=result['gate'];self._audit_date=str(now.date())
        return 0

    def enqueue(self, message):
        if message.get('market_type')!='stock' or message.get('event')!='data':return
        raw=message.get('data') or {};market=raw.get('market')
        ticker=str(raw.get('symbol',''))+('.TW' if market=='TSE' or raw.get('exchange')=='TWSE' else '.TWO')
        channel=message.get('channel')
        if ticker not in self.desired and not (ticker in self._probe_tickers and channel=='aggregates'):return
        if channel not in ('aggregates','trades','books'):return
        if self._instrument_types.get(ticker,'stock') in EXTRA_TYPES and channel!='aggregates':return
        # Other features may receive the same symbol on a different connection.
        # Mixing those sessions resets both pressure windows on every switch.
        matches = getattr(self.pool, 'matches_stock_assignment', None)
        if ticker in self.desired and matches and not matches(ticker, message.get('account_id'), channel):
            self.counters['other_assignment'] += 1
            return
        if ticker not in self.desired:
            tick=monotonic()
            if self.queue.qsize()>=self.queue.maxsize//2 or tick-self._last_probe_seen.get(ticker,-9999)<1:
                return
            self._last_probe_seen[ticker]=tick
        try:self.queue.put_nowait((message,datetime.now().astimezone().isoformat(),self._drop_generation))
        except Full:
            self.counters['dropped']+=1;self._drop_generation+=1

    def process(self, message, received_at, generation=0):
        raw=message.get('data') or {};market=raw.get('market') or ('TSE' if raw.get('exchange')=='TWSE' else 'OTC')
        ticker=str(raw.get('symbol',''))+('.TW' if market=='TSE' else '.TWO')
        received=instant(received_at)
        stamp_text=fubon_timestamp_to_iso(raw.get('lastUpdated') or raw.get('time'))
        if not stamp_text:
            self.counters['invalid_time'] += 1
            self.counters['invalid_timestamp'] += 1
            return
        stamp=instant(stamp_text)
        if stamp.date() != received.date():
            reason = 'wrong_session_date'
        elif not time(9) <= stamp.time().replace(tzinfo=None) <= time(13,30):
            reason = 'outside_session'
        elif stamp > received + timedelta(seconds=1):
            reason = 'future_event'
            self._health['last_future_event'] = {
                'received_at': received.isoformat(),
                'ahead_seconds': round((stamp - received).total_seconds(), 3),
            }
        else:
            reason = None
        if reason:
            self.counters['invalid_time'] += 1
            self.counters[reason] += 1
            return
        session=f"{self.run_id}:{message.get('account_id')}:{message.get('stream_session','unknown')}:{stamp.date()}:{generation}"
        if ticker not in self.desired:
            kind=self._probe_tickers.get(ticker)
            if kind and message['channel']=='aggregates' and not raw.get('isTrial') and not self.contracts.supports(ticker,kind):
                self.contracts.observe(ticker,kind,session,stamp,received,raw,unit_evidence(raw))
            return
        if self._instrument_types.get(ticker,'stock') in EXTRA_TYPES and message['channel']!='aggregates':return
        state=self.states.get(ticker)
        if not state or state['session']!=session:
            state={'session':session,'ticker':ticker,'market':market,'started_at':received.isoformat(),
                   'aggregates':deque(maxlen=2000),'trades':deque(maxlen=20000),'seen':{},'seen_order':deque(),
                   'unit':None,'books':None,'no_trade':deque(maxlen=300),'last':{},'gaps':0,'generation':generation,'zero_anchor':None}
            self.states[ticker]=state
        channel=message['channel'];last=state['last'].get(channel)
        if last and stamp<instant(last):self.counters['out_of_order']+=1;return
        state['last'][channel]=stamp.isoformat();state['received_at']=received.isoformat()
        if raw.get('isTrial'):
            self.counters['trial_excluded']+=1;return
        event={'version':VERSION,'source':'fubon_neo','market':market,'ticker':ticker,'channel':channel,
               'event_time':stamp.isoformat(),'received_at':received.isoformat(),'segment':session,
               'instrument_type':self._instrument_types.get(ticker,'stock'),
               'is_trial':False,'scope':'regular_lot_excludes_block','amount_currency':'TWD',
               'volume_unit':(state.get('unit') or {}).get('volume_unit','source_unit_unverified')}
        if channel=='aggregates':
            total=raw.get('total') or {}
            if not all(finite(total.get(k)) for k in ('tradeVolume','tradeValue')):return
            proof=unit_evidence(raw)
            if proof:state['unit']={**proof,'available_at':received.isoformat()}
            event['volume_unit']=(state.get('unit') or {}).get('volume_unit','source_unit_unverified')
            event.update(volume=total['tradeVolume'],amount=total['tradeValue'],at_bid=total.get('tradeVolumeAtBid'),
                         at_ask=total.get('tradeVolumeAtAsk'),average_price=raw.get('avgPrice'),price=raw.get('closePrice'))
            history=state['aggregates']
            if history and (event['volume']<history[-1]['volume'] or event['amount']<history[-1]['amount']):
                history.clear();state['no_trade'].clear();state['zero_anchor']=None;state['gaps']+=1
            if history and event['volume']==history[-1]['volume'] and event['amount']==history[-1]['amount']:
                # Two explicit cumulative observations can prove the intervening
                # no-trade interval; a heartbeat alone cannot prove zero volume.
                state['zero_anchor']=state['zero_anchor'] or history[-1]['event_time']
                start=instant(state['zero_anchor']);whole=start.replace(second=0,microsecond=0)+timedelta(minutes=1)
                if stamp>=whole+timedelta(minutes=1):
                    state['no_trade'].append({'start':whole.isoformat(),'end':stamp.replace(second=0,microsecond=0).isoformat(),
                        'status':'verified_no_trade','continuous':True,'source':'fubon_aggregate_cumulative',
                        'volume_start':event['volume'],'volume_end':event['volume'],'observed_at':received.isoformat()})
            else:state['zero_anchor']=None
            # Cumulative observations can be sampled; trades cannot be coalesced.
            if history and (stamp-instant(history[-1]['event_time'])).total_seconds()<1:return
            history.append(event);self.pending.append(event)
        elif channel=='trades':
            if raw.get('serial') is None or not finite(raw.get('price'),.000001) or not finite(raw.get('size'),.000001) or not finite(raw.get('volume')):
                state['gaps']+=1;self.counters['invalid_trade']+=1
                self.pending.append({**event,'channel':'trade_gap','reason_code':'invalid_trade'})
                return
            key=(str(stamp.date()),str(raw['serial']))
            signature=(raw['price'],raw['size'],raw['volume'],raw.get('bid'),raw.get('ask'))
            if key in state['seen']:
                if state['seen'][key]!=signature:
                    state['trades'].clear();state['gaps']+=1;self.counters['duplicate_conflict']+=1
                    self.pending.append({**event,'channel':'trade_gap','reason_code':'duplicate_conflict'})
                else:self.counters['duplicates']+=1
                return
            state['seen'][key]=signature;state['seen_order'].append(key)
            if len(state['seen_order'])>20000:state['seen'].pop(state['seen_order'].popleft(),None)
            event.update(serial=raw['serial'],price=raw['price'],size=raw['size'],volume=raw['volume'],bid=raw.get('bid'),ask=raw.get('ask'),
                         is_continuous=bool(raw.get('isContinuous')),side=trade_side(raw))
            history=state['trades']
            if history and event['volume']<history[-1]['volume']:history.clear();state['gaps']+=1
            if len(history)==history.maxlen:state['gaps']+=1
            history.append(event);self.pending.append(event)
        elif channel=='books':
            if not raw.get('isContinuous'):return
            bids,asks=raw.get('bids') or [],raw.get('asks') or []
            if not bids or not asks or not all(finite(r.get('size')) and finite(r.get('price'),.000001) for r in bids+asks):return
            if bids[0]['price']>=asks[0]['price']:return
            buy=sum(float(r['size']) for r in bids[:5]);sell=sum(float(r['size']) for r in asks[:5])
            event.update(bids=bids[:5],asks=asks[:5],imbalance=(buy-sell)/(buy+sell) if buy+sell>0 else None,
                         spread=float(asks[0]['price'])-float(bids[0]['price']))
            state['books']=event
            archived=state.get('book_archived_at')
            if not archived or (stamp-instant(archived)).total_seconds()>=1:
                self.pending.append(event);state['book_archived_at']=stamp.isoformat()
        self.counters['processed']+=1

    def no_trade(self, ticker, now):
        state=self.states.get(ticker,{})
        if state.get('generation')!=self._drop_generation:return []
        return [r for r in state.get('no_trade',[]) if instant(r['observed_at'])<=instant(now)]

    def view(self, now=None):
        now=instant(now or datetime.now().astimezone());rows=[]
        if self.pool:self._health['subscriptions']=self.pool.get_source_assignment_status('stock-capital-flow')
        for ticker in sorted(self.desired):
            state=self.states.get(ticker)
            if not state:
                rows.append({'ticker':ticker,'instrument_type':self._instrument_types.get(ticker,'stock'),
                             'status':'awaiting_subscription','windows':{}});continue
            aggregates=list(state['aggregates'])
            history=aggregates or list(state['trades'])
            gap=state['generation']!=self._drop_generation or bool(self._health.get('archive_error'))
            windows={str(minutes):pressure_window(history,now,minutes,aggregates=bool(aggregates),
                                                    unit=state['unit'],gap=gap) for minutes in (1,5)}
            books=state['books']
            if books and (now-instant(books['event_time'])).total_seconds()>10:books={**books,'stale':True,'imbalance':None}
            rows.append({'ticker':ticker,'instrument_type':self._instrument_types.get(ticker,'stock'),
                         'status':'observing','segment':state['session'],'started_at':state['started_at'],
                         'received_at':state.get('received_at'),'last_market_observation_at':history[-1]['event_time'] if history else None,
                         'windows':windows,'books':books,'unit_evidence':state['unit'],
                         'gap_count':state['gaps'],'source_mode':'Normal' if state['aggregates'] else 'Speed' if state['trades'] else '尚無成交資料',
                         'price':history[-1].get('price') if history and (now-instant(history[-1]['event_time'])).total_seconds()<=10 else None,
                         'average_price':state['aggregates'][-1].get('average_price') if state['aggregates'] and state['unit'] and (now-instant(state['aggregates'][-1]['event_time'])).total_seconds()<=10 else None})
        windows_health={}
        for period in ('1','5'):
            counts=Counter()
            for row in rows:
                window=row['windows'].get(period,{})
                if window.get('pressure',{}).get('status')=='available':
                    counts[window['method']]+=1
                else:
                    counts[window.get('reason_code') or window.get('status') or 'awaiting_subscription']+=1
            windows_health[period]=dict(counts)
        return {'version':VERSION,'as_of':now.isoformat(),'items':rows,'counters':dict(self.counters),'windows_health':windows_health,
                'source_contracts':{kind:{'verified':sum(r['instrument_type']==kind for r in self.contracts.verified.values()),
                                          'passive_candidates':sum(t==kind for t in self._probe_tickers.values())} for kind in EXTRA_TYPES},
                'queue_depth':self.queue.qsize(),'health':self._health,'notice':NOTICE}

    def _archive(self, batch):
        from flow_storage import check_storage
        self._health['storage']=check_storage(self.folder)
        grouped={}
        for row in batch:grouped.setdefault(row['event_time'][:13].replace(':',''),[]).append(row)
        for key,rows in grouped.items():
            path=self.folder/'flow_stream_events'/key[:10]/(key+'.jsonl.gz');path.parent.mkdir(parents=True,exist_ok=True)
            with gzip.open(path,'at',encoding='utf-8',compresslevel=1) as f:
                for row in rows:f.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n')

    def _record_pressure_health(self, snapshot):
        at = instant(snapshot['as_of'])
        previous = self._health.get('pressure', {})
        previous_at = previous.get('as_of')
        continuous = previous_at and 0 <= (at - instant(previous_at)).total_seconds() <= 90
        rows = snapshot['items']
        usable = {}
        empty_since = {}
        for period in ('1', '5'):
            usable[period] = sum(row.get('windows', {}).get(period, {}).get('pressure', {}).get('status')
                                 == 'available' for row in rows)
            if rows and not usable[period]:
                start = previous.get('empty_since', {}).get(period) if continuous else None
                empty_since[period] = start or at.isoformat()
        self._health['pressure'] = {
            'as_of': at.isoformat(), 'desired': len(rows), 'available': usable, 'empty_since': empty_since,
            'dropped': self.counters['dropped'], 'archive_lost': self.counters['archive_lost'],
            'future_events': self.counters['future_event'],
        }

    async def _flush_events(self, pending):
        try:
            await run_io('flow-stream', self._archive, pending)
            self._health['archive_error'] = None
            self._health['archive_success_at'] = datetime.now().astimezone().isoformat()
        except Exception as exc:
            self._health['archive_error'] = type(exc).__name__
            self.counters['archive_lost'] += len(pending)
            self._drop_generation += 1

    async def run(self):
        if self.pool:self.pool.register_message_handler(self._handler)
        writer = None
        try:
            while True:
                batch=[]
                for _ in range(1000):
                    try:batch.append(self.queue.get_nowait())
                    except Empty:break
                for message,received,generation in batch:
                    try:self.process(message,received,generation)
                    except (ValueError,TypeError,KeyError):self.counters['invalid_message']+=1
                if self.pending and (monotonic()-self._last_flush>=1 or len(self.pending)>=5000):
                    # Exactly one append in flight, plus one bounded pending batch.
                    # Keep consuming messages during normal disk latency.
                    if writer and len(self.pending) >= 5000:
                        await asyncio.shield(writer)
                    if not writer or writer.done():
                        writer = asyncio.create_task(self._flush_events(self.pending))
                        self.pending = []
                        self._last_flush = monotonic()
                if monotonic()-self._last_publish>=2:
                    self.latest=self.view()
                    self._record_pressure_health(self.latest)
                    try:
                        await run_io('flow-stream', save_json, self.folder/'flow_stream'/'latest.json', self.latest)
                        self._health.pop('publication_error', None)
                    except (OSError, TimeoutError) as exc:
                        self._health['publication_error'] = type(exc).__name__
                    minute=self.latest['as_of'][:16]
                    if self.latest['items'] and minute!=self._pressure_minute:
                        from flow_pressure_review import record_pressure
                        try:
                            await run_io('flow-stream', record_pressure, self.folder, self.latest)
                            self._pressure_minute=minute
                            self._health.pop('pressure_archive_error',None)
                        except Exception as exc:
                            self._health['pressure_archive_error']=type(exc).__name__
                    self._last_publish=monotonic()
                await asyncio.sleep(.02 if batch else .2)
        finally:
            if self.pool:self.pool.unregister_message_handler(self._handler)
            if writer:
                await asyncio.shield(writer)
            while not self.queue.empty():
                try:
                    message,received,generation=self.queue.get_nowait();self.process(message,received,generation)
                except (Empty,ValueError,TypeError,KeyError):self.counters['shutdown_invalid']+=1
            if self.pending:await run_io('flow-stream', self._archive, self.pending)
