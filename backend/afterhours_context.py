"""Immutable report/UI context, with an allowlist excluding execution research."""
import asyncio
from collections import Counter
from datetime import datetime, time
import json
from pathlib import Path
import re
import sqlite3
from stock_bar_time import TZ
from stock_minute_dataset import aware,digest,encoded
from afterhours_review import daily_review
from isolated_io import run_io
from report_validation import valid_long_thresholds

VERSION='afterhours_research_context_v1'
KINDS=('stock','etf','etn','fund','reit')
PREPARE_TIME=time(18,45)
RISK='候選僅供觀察，不保證獲利；缺漏、成本、跳空與流動性會改變實際結果。成交額不是淨流入。'
PLAN_LABELS = {'heat_breakout_retest': '熱區突破回測', 'trend_pullback_recovery': '趨勢拉回恢復',
               'sector_broadening': '族群廣度擴散', 'baseline_opening_retest': '開盤區間回測'}
PLAN_PRICE_KEYS = ('invalidation_price', 'reference_price', 'max_entry_price')


def pick(row,keys):return {k:row[k] for k in keys if k in row}


def public_plan(p,cutoff):
    if p.get('instrument_type')!='stock' or not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',p.get('ticker','')):return None
    if not p.get('available_at') or aware(p['available_at'])>aware(cutoff):return None
    conditions = pick(p.get('conditions', {}), ('status', *PLAN_PRICE_KEYS, 'opening_range_required', 'reasons'))
    prices = tuple(conditions.get(key) for key in PLAN_PRICE_KEYS)
    awaiting_opening_range = conditions.get('opening_range_required') and all(price is None for price in prices)
    if conditions and not awaiting_opening_range and not valid_long_thresholds(*prices):
        reasons = list(conditions.get('reasons') or [])
        conditions.update(dict.fromkeys(PLAN_PRICE_KEYS))
        conditions.update(status='unavailable', opening_range_required=False,
                          reasons=[*reasons, 'price_thresholds_unverified'])
    return {**pick(p,('plan_id','revision','ticker','instrument_type','strategy_id','target_session','report_date','created_at','available_at','evidence_status','evidence_reasons')),
            'admission':'frozen' if p.get('freeze_event') else 'draft',
            'conditions':conditions,
            'state':pick(p.get('latest_event',{}),('lifecycle_status','signal_status','quality','reason_code','observed_at','bar_end'))}


def plan_at_cutoff(history,cutoff):
    """One actionable revision per plan; a later draft cannot replace a freeze."""
    at=aware(cutoff);candidates=[]
    for p in history['revisions']:
        if aware(p['created_at'])>at:continue
        events=[e for e in history['events'] if e.get('revision')==p['revision'] and
                all(aware(e[k])<=at for k in ('observed_at','available_at') if e.get(k))]
        freeze=next((e for e in events if e['lifecycle_status']=='frozen'),None)
        if freeze:p={**p,'available_at':freeze['available_at'],'freeze_event':freeze}
        if events:p={**p,'latest_event':events[-1]}
        candidates.append((bool(freeze),p['revision'],p))
    return max(candidates,key=lambda c:(c[0],c[1]))[2] if candidates else None


def build_context(day,cutoff,reviews,plans,quality,source_quality,validation,*,market_cutoff=None,prepared=False):
    types={}
    for kind in KINDS:
        review=reviews.get(kind,{})
        types[kind]={'status':review.get('status','unavailable'),'data_revision':review.get('data_revision'),
                     'session_summary':pick(review.get('session_summary',{}),('status','coverage_pct','observed_minutes','expected_minutes','sectors')),
                     'comparison':review.get('comparison',[]),'events':[pick(e,('event_id','ticker','confirmed_at','available_at','price','observed_hot_minutes','followup_status')) for e in review.get('events',[])]}
    visible=[v for p in plans if (v:=public_plan(p,cutoff))]
    # Numbers from the original price validation are observations, never trade P&L.
    signals=[]
    for r in validation:
        if not re.fullmatch(r'[0-9]{4,6}[A-Z]?\.TW(?:O)?',r.get('ticker','')):continue
        clean=pick(r,('ticker','signal_date','signal_status','return_1d','return_3d','return_5d','return_10d'))
        if clean.get('signal_date','9999')>day:continue
        clean['basis']='observed_price_change';clean['horizons']={str(h):'mature' if clean.get(f'return_{h}d') is not None else 'pending_or_missing' for h in (1,3,5,10)}
        signals.append(clean)
    result={'schema_version':VERSION,'report_date':day,'cutoff':aware(cutoff).isoformat(),'basis':'as_observed',
            'quality_summary':quality,'source_times':[pick(s,('name','target_date','valid','expected','status','reason','cutoff')) for s in source_quality if s.get('name') in ('日K','籌碼','新聞／事件','官方營收／公告','現貨／宏觀')],
            'market_sector_review':types,'watch_plans':[p for p in visible if p['report_date']==day],
            'prior_plan_feedback':[p for p in visible if p['report_date']<day],'signal_validation':signals,'risk_notice':RISK}
    if market_cutoff is not None:
        result['market_review_cutoff']=aware(market_cutoff).isoformat()
    if prepared:
        result['prepared_market_review']=True
    # Observation counts are not strategy trades or win-rate estimates.
    result['observation_progress']={'drafts':sum(p['admission']=='draft' for p in result['watch_plans']),
        'frozen':sum(p['admission']=='frozen' for p in result['watch_plans']),
        'blocked_reasons':dict(Counter(r for p in result['watch_plans'] for r in p.get('evidence_reasons',[]))),
        'price_horizons':{str(h):{'mature':sum(r.get(f'return_{h}d') is not None for r in signals),
                                'pending_or_missing':sum(r.get(f'return_{h}d') is None for r in signals)} for h in (1,3,5,10)},
        'notice':'價格觀察成熟度與策略交易樣本不同；草稿不代表已有可執行機會。'}
    facts=[]
    def fact(text,refs):facts.append({'evidence_id':digest([text,refs])[:24],'text':text,'references':refs})
    fact(f"資料截止 {result['cutoff']}；日報可產生不等於分鐘研究完整。",['quality_summary'])
    if market_cutoff is not None and result['market_review_cutoff'] != result['cutoff']:
        fact(f"市場研究使用 {result['market_review_cutoff']} 已知的封存。",['market_sector_review'])
    counts=quality.get('counts',{})
    fact(f"分鐘母體 {quality.get('universe_count','未知')} 檔；完整 {counts.get('complete','未知')} 檔；未知 {counts.get('unknown','未知')} 檔。",['quality_summary'])
    progress=result['observation_progress']
    fact(f"次日計畫：草稿 {progress['drafts']} 份、已凍結 {progress['frozen']} 份；沒有凍結計畫時，應先確認資料與條件，不推定市場沒有機會。",['observation_progress'])
    labels={'stock':'股票','etf':'ETF','etn':'ETN','fund':'基金','reit':'REIT'}
    for kind,value in types.items():
        summary=value['session_summary']
        if value['status']=='available':
            fact(f"{labels[kind]}：有連續採樣 {summary.get('observed_minutes','未知')} 分鐘，不能推定全時段完整。",[value['data_revision']])
        else:fact(f"{labels[kind]}：缺少可用封存，無法判定當日活躍機會。",[value.get('data_revision')])
    for plan in result['watch_plans'][:5]:
        conditions = plan['conditions']
        stop, trigger, cap = (conditions.get(key) for key in PLAN_PRICE_KEYS)
        if valid_long_thresholds(stop, trigger, cap):
            thresholds = f'確認價 {trigger:.2f}，失效價 {stop:.2f}，不追價上限 {cap:.2f}'
        elif conditions.get('opening_range_required'):
            thresholds = '等待完整開盤區間後確認價格'
        else:
            thresholds = '待核對，缺少順序有效的價格條件'
        strategy = PLAN_LABELS.get(plan.get('strategy_id'), '觀察計畫')
        admission = '已凍結' if plan['admission'] == 'frozen' else '草稿'
        quality = '可核對' if plan['evidence_status'] == 'verified' else '資料不足'
        fact(f"{plan['ticker']} {strategy}第 {plan['revision']} 版（{admission}），目標 {plan['target_session']}；"
             f"{thresholds}；來源證據 {quality}。", [plan['plan_id'], plan['revision']])
    fact(RISK,['risk_notice']);result['facts']=facts
    result['data_revision']=digest(result)
    return result


class ContextStore:
    def __init__(self,path):self.path=Path(path)
    def connect(self,write=False):
        if not write and not self.path.exists():return None
        if write:self.path.parent.mkdir(parents=True,exist_ok=True)
        c=sqlite3.connect(str(self.path) if write else self.path.resolve().as_uri()+'?mode=ro',uri=not write,timeout=5)
        if write:
            c.execute('PRAGMA journal_mode=WAL');c.execute('CREATE TABLE IF NOT EXISTS contexts(revision TEXT PRIMARY KEY,day TEXT,cutoff TEXT,created_at TEXT,payload TEXT)')
            c.execute('CREATE INDEX IF NOT EXISTS context_days ON contexts(day,cutoff)')
        return c
    def save(self,value):
        c=self.connect(True)
        try:c.execute('INSERT OR IGNORE INTO contexts VALUES (?,?,?,?,?)',(value['data_revision'],value['report_date'],value['cutoff'],datetime.now(TZ).isoformat(),encoded(value)));c.commit()
        finally:c.close()
        return value
    def get(self,day,revision=None,*,cutoff=None):
        c=self.connect()
        if c is None:return None
        try:
            predicate='day=?'; params=[day]
            if revision:
                predicate+=' AND revision=?'; params.append(revision)
            if cutoff:
                predicate+=' AND cutoff=?'; params.append(aware(cutoff).isoformat())
            row=c.execute(f'SELECT payload FROM contexts WHERE {predicate} ORDER BY cutoff DESC,rowid DESC LIMIT 1',params).fetchone()
            return json.loads(row[0]) if row else None
        finally:c.close()


class AfterhoursContextService:
    def __init__(self,db,plans,folder):
        self.db,self.plans,self.folder=db,plans,Path(folder)
        self.store=ContextStore(self.folder/'afterhours_contexts'/'contexts.sqlite3')
        self._jobs={}

    @staticmethod
    def validate_cutoff(day,cutoff):
        at=aware(cutoff)
        if str(at.date())!=day or at>datetime.now(TZ):raise ValueError('invalid_context_cutoff')
        return at

    async def prepare(self,now=None):
        from tw_trading_calendar import calendar
        at=aware(now or datetime.now(TZ))
        day=at.date().isoformat()
        if at.time()<PREPARE_TIME or calendar.session(day)['status']!='open':
            return {'status':'waiting'}
        cutoff=datetime.combine(at.date(),PREPARE_TIME,TZ)
        previous=await run_io('report-research',self.store.get,day,cutoff=cutoff)
        if previous and previous.get('prepared_market_review'):
            return {'status':'ready','date':day,'revision':previous['data_revision']}
        value=await self.create(day,cutoff,prepared=True)
        return {'status':'ready','date':day,'revision':value['data_revision']}

    def submit(self,day,cutoff,source_quality,validation):
        at=self.validate_cutoff(day,cutoff)
        key=digest([day,at.isoformat(),source_quality,validation])
        if key not in self._jobs:
            if any(not task.done() for task in self._jobs.values()):
                return {'status':'busy'}
            while len(self._jobs)>=8:
                self._jobs.pop(next(iter(self._jobs)))
            task=asyncio.create_task(self.create(day,at,source_quality,validation),name='afterhours-report-context')
            task.add_done_callback(lambda task:task.exception() if not task.cancelled() else None)
            self._jobs[key]=task
        return {'status':'queued','job_id':key}

    def job(self,key):
        task=self._jobs.get(key)
        if task is None:return None
        if not task.done():return {'status':'running'}
        if task.cancelled():return {'status':'failed','reason_code':'cancelled'}
        if error:=task.exception():return {'status':'failed','reason_code':type(error).__name__}
        return {'status':'ready','context':task.result()}

    async def create(self,day,cutoff,source_quality=(),validation=(),*,prepared=False):
        at=self.validate_cutoff(day,cutoff)
        universes=await self.db.list_minute_manifests('minute_universe_manifests',day,limit=1,cutoff=at)
        quality=await self.db.minute_quality_summary(day,cutoff=at)
        quality=[q for q in quality if q.get('checked_at') and aware(q['checked_at'])<=at]
        members=universes[0]['members'] if universes and aware(universes[0]['available_at'])<=at else []
        by_ticker={q['ticker']:q for q in quality};counts=Counter(by_ticker.get(m['ticker'],{}).get('status','unknown') for m in members)
        q={'universe_count':len(members) if members else None,'counts':dict(counts),'status':'available' if members else 'universe_unavailable',
           'notice':'日報就緒與分鐘完整分開；09:00–13:25，排除收盤集合競價。'}
        def load():
            market_cutoff=datetime.combine(at.date(),PREPARE_TIME,TZ)
            warm=self.store.get(day,cutoff=market_cutoff) if at>market_cutoff and not prepared else None
            if warm and warm.get('prepared_market_review'):
                reviews=warm['market_sector_review']
            else:
                market_cutoff=at
                shared={}
                reviews={kind:daily_review(self.folder,day,at,instrument_type=kind,shared=shared) for kind in KINDS}
            # Read immutable revisions/events as of cutoff, never today's overlay.
            plans=[]
            heads=self.plans.store.identities_at(at,limit=200)
            for identity in heads:
                history=self.plans.store.history(identity)
                p=plan_at_cutoff(history,at)
                if p:plans.append(p)
            value=build_context(day,at,reviews,plans,{**q,'plan_scope':{'limit':200,'at_limit':len(heads)==200,'notice':'最近200份計畫，每份依截止時間選一個凍結版本；尚未凍結時使用草稿。完整歷史保留於觀察計畫。'}},source_quality,validation,
                                market_cutoff=market_cutoff,prepared=prepared)
            return self.store.save(value)
        return await run_io('report-research',load)
