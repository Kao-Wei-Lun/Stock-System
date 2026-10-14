"""Bounded scheduled minute-data refresh for frozen stock watch plans."""
import asyncio
import json
from datetime import datetime, time, timedelta
from pathlib import Path

from opportunity_tracking import TZ, timestamp, evaluate_intraday_plan, load_frozen_plans, persist_snapshot, read_opportunity_snapshot
from opportunity_context import build_intraday_context
from market_breadth import build_market_breadth
from portfolio_budget import read_profile
from tw_trading_calendar import calendar


class OpportunityService:
    def __init__(self, db, fetcher, log_dir, *, snapshot_provider=None):
        self.db, self.fetcher, self.log_dir = db, fetcher, Path(log_dir)
        self.snapshot_provider = snapshot_provider
        self.lock = asyncio.Lock()
        self._history_attempts = {}
        self._discovery = None

    async def collect_market_breadth(self, now=None):
        # Each input has a bounded wait. One failed market must not discard the
        # other, and a prior successful result is never reused as fresh evidence.
        results, errors = [None, None, None], []
        if self.snapshot_provider is not None:
            results = await asyncio.gather(
                asyncio.wait_for(self.db.list_tw_equity_universe(active_only=True, include_etf=True, markets=['TSE', 'OTC']), 8),
                *(asyncio.wait_for(self.snapshot_provider.fetch_snapshot(market), 8) for market in ('TSE', 'OTC')),
                return_exceptions=True,
            )
            for index, result in enumerate(results):
                if isinstance(result, BaseException):
                    errors.append({'component': ('universe', 'TSE', 'OTC')[index], 'error_type': type(result).__name__})
                    results[index] = None
        else:
            errors.append({'component': 'provider', 'error_type': 'NotConfigured'})
        result = build_market_breadth(results[0], dict(zip(('TSE', 'OTC'), results[1:])), now or datetime.now(TZ))
        result['source_errors'] = errors
        from market_discovery import discover, save_discovery
        self._discovery = save_discovery(self.log_dir, discover(results[0],dict(zip(('TSE','OTC'),results[1:])),now or datetime.now(TZ)))
        return result

    async def evaluate(self, now=None):
        explicit_now = now
        now = now or datetime.now(TZ)
        if calendar.session(now.date())['status'] != 'open' or not time(9) <= now.time().replace(tzinfo=None) <= time(13, 35):
            return 0
        if self.lock.locked():
            return 0
        async with self.lock:
            plans = load_frozen_plans(self.log_dir, now)
            active_ids = {i.get('plan_id') for i in self.snapshot(now.date().isoformat()).get('items', [])
                          if i.get('execution_status') == 'triggered'}
            plans.sort(key=lambda p: p['plan_id'] not in active_ids)
            items, cache = [], {}
            for plan in plans[:20]:
                ticker = plan['ticker']
                try:
                    if ticker not in cache:
                        backfill = getattr(self.fetcher, 'backfill_stock_minutes', None)
                        attempt_key = (ticker, now.date().isoformat())
                        if callable(backfill) and attempt_key not in self._history_attempts:
                            self._history_attempts = {k:v for k,v in self._history_attempts.items() if k[1] == attempt_key[1]}
                            self._history_attempts[attempt_key] = True
                            try:
                                history = await asyncio.wait_for(backfill(ticker, str(now.date()-timedelta(days=14)), str(now.date()-timedelta(days=1))), 15)
                            except Exception as exc:
                                history = {'ticker':ticker,'status':'unavailable','error_type':type(exc).__name__}
                            audit = self.log_dir / 'minute_backfill' / attempt_key[1]
                            audit.mkdir(parents=True, exist_ok=True)
                            (audit / (ticker+'.json')).write_text(json.dumps(history,ensure_ascii=False),encoding='utf-8')
                        # Existing hybrid provider prefers the configured Taiwan
                        # feed. No external notification or order is dispatched.
                        try:
                            await asyncio.wait_for(self.fetcher.fetch_and_store(ticker, period='5d', interval='1m', include_info=False), timeout=8)
                        except Exception:
                            pass  # Stored bars are still evaluated with freshness checks.
                        start = min((now.date() - timedelta(days=30)).isoformat(),
                                    min(p['signal_date'] for p in plans[:20] if p['ticker'] == ticker))
                        minute = await self.db.get_ohlcv_range(ticker, start, now.isoformat(), interval='1m')
                        daily = await self.db.get_ohlcv_range(ticker, start, now.date().isoformat(), interval='1d')
                        row_days = {timestamp(r.get('time') or r['date']).date().isoformat() for r in minute + daily}
                        open_days = {d for d in row_days if calendar.session(d)['status'] == 'open'}
                        minute = [r for r in minute if timestamp(r.get('time') or r['date']).date().isoformat() in open_days]
                        daily = [r for r in daily if str(r['date'])[:10] in open_days]
                        cache[ticker] = (minute, [str(r['date'])[:10] for r in daily], build_intraday_context(minute, daily, now))
                    minute, dates, context = cache[ticker]
                    # Include expected sessions even when both daily and minute
                    # sources miss an entire trading day. Holidays add no age.
                    dates = calendar.sessions_after(plan['signal_date'], now.date())
                    item = evaluate_intraday_plan(plan, minute, now, dates)
                    item.update(context)
                    item['same_time_volume_ratio'] = context['same_time_volume']['ratio']
                    items.append(item)
                except Exception as exc:
                    items.append({**plan, 'execution_status': 'data_unavailable', 'status_label': '資料不足',
                                  'quality': 'unavailable', 'reasons': [f'資料讀取失敗：{type(exc).__name__}'],
                                  'events': [], 'watchlist_only': True, 'actionable_observation': False})
            breadth = await self.collect_market_breadth(explicit_now)
            snapshot = persist_snapshot(self.log_dir, items, explicit_now or datetime.now(TZ), omitted=max(0, len(plans) - 20),
                                        market_breadth=breadth, risk_profile=read_profile(self.log_dir), discovery=self._discovery)
            return snapshot['new_events']

    def snapshot(self, day=None):
        day = day or datetime.now(TZ).date().isoformat()
        snapshot = read_opportunity_snapshot(self.log_dir, day)
        session = calendar.session(day)
        snapshot['market_session'] = session
        if session['status'] != 'open':
            snapshot['status'] = 'market_closed' if session['status'] == 'closed' else 'calendar_unavailable'
            snapshot['notice'] = ('股票市場休市；舊紀錄僅供查閱。' if session['status'] == 'closed' else '日曆不可用，停止新觀察。') + session['reason']
            for item in snapshot.get('items', []):
                item['actionable_observation'] = False
        return snapshot
