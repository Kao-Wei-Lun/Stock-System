"""Versioned, observation-only plans and deterministic setup state machines."""
from datetime import datetime, time, timedelta
from pathlib import Path
import json
import math
import sqlite3
import uuid
from stock_minute_dataset import digest, encoded, aware
from stock_strategy_registry import strategy, VERSION
from stock_bar_time import TZ


def number(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)


def setup_conditions(identity, f):
    """Predeclared conditions, missing evidence is never a failed trade."""
    strategy(identity)
    required=['atr14','liquidity_median_twd','relative_5d','close','high','low']
    required+= {'heat_breakout_retest':['h20','activity_days','sector_up_pct','sector_count'],
                 'trend_pullback_recovery':['ma5','ma20','ma20_prior3','volume_shares','volume_median20'],
                 'sector_broadening':['ma20','sector_up_pct','sector_count'],
                 'baseline_opening_retest':[]}[identity]
    missing=[k for k in required if not number(f.get(k))]
    if missing:return {'status':'unavailable','reasons':['missing_'+k for k in missing]}
    if f['atr14']<=0 or f['liquidity_median_twd']<20000000 or f['relative_5d']<=0:
        return {'status':'not_selected','reasons':['liquidity_or_relative_strength']}
    passed=False
    if identity=='heat_breakout_retest':
        passed=f['close']>f['h20'] and f['activity_days']>=5 and f.get('persistent_activity') is True and f['sector_up_pct']>=60 and f['sector_count']>=5
    elif identity=='trend_pullback_recovery':
        passed=f['ma5']>f['ma20']>f['ma20_prior3'] and f['close']>=f['ma20'] and f['low']<=f['ma5'] and f['volume_shares']<f['volume_median20']
    elif identity=='sector_broadening':
        shares=f.get('sector_shares',[]);concentration=f.get('sector_top1',[])
        if len(shares)!=3 or len(concentration)<2 or not all(number(v) for v in shares+concentration) or f.get('matched_sector_cohort') is not True:
            return {'status':'unavailable','reasons':['sector_history_unverified']}
        passed=shares[0]<shares[1]<shares[2] and concentration[-1]<=concentration[-2] and f['sector_up_pct']>=60 and f['sector_count']>=5 and 0<f['close']-f['ma20']<=1.5*f['atr14']
    else:
        # The S0 cohort also requires the original relative-sector-strength gate.
        passed=f.get('baseline_relative_sector_confirmed') is True
    reference=f.get('h20') if identity=='heat_breakout_retest' else f['high'] if identity=='trend_pullback_recovery' else None
    return {'status':'watch_only' if passed else 'not_selected','reasons':[],
            'reference_price':reference,'invalidation_price':f['low'] if reference is not None else None,
            'max_entry_price':reference+0.5*f['atr14'] if reference is not None else None,
            'opening_range_required':reference is None}


def evaluate_plan(plan, rows, now):
    """Evaluate only complete evidence after admission; no intrabar path guesses."""
    now=aware(now);available=aware(plan['available_at']);day=plan['target_session']
    out={'quality':'current','lifecycle_status':'watching','signal_status':'watch_only','reason_code':'waiting_condition'}
    if str(now.date())!=day:
        return {**out,'lifecycle_status':'expired' if str(now.date())>day else 'frozen'}
    selected=sorted([r for r in rows if r['bar_start'][:10]==day and aware(r['bar_end'])<=now
                     and r.get('available_at') and aware(r['available_at'])<=now],key=lambda r:r['bar_start'])
    if not selected:return {**out,'quality':'unavailable','reason_code':'missing_minutes'}
    result=plan['conditions'];reference=result['reference_price'];stop=result['invalidation_price'];atr=plan['features']['atr14']
    if result['opening_range_required']:
        opening=[r for r in selected if '09:00'<=r['bar_start'][11:16]<'09:15']
        expected={(datetime.fromisoformat(day+'T09:00:00').replace(tzinfo=TZ)+timedelta(minutes=i)).isoformat() for i in range(15)}
        if {r['bar_start'] for r in opening}!=expected or any(r.get('quality')!='valid_bar' or not r.get('volume_shares') for r in opening):
            return {**out,'quality':'unavailable','reason_code':'opening_range_incomplete'}
        reference=max(r['high'] for r in opening);stop=min(r['low'] for r in opening)
        available=max(available,max(aware(r['available_at']) for r in opening))
    max_entry=reference+0.5*atr
    start=max(available,datetime.fromisoformat(day+'T09:15:00').replace(tzinfo=TZ))
    expected=start.replace(second=0,microsecond=0)+(timedelta(minutes=1) if start.second or start.microsecond else timedelta())
    broken=None;triggered=None;held=0
    for row in selected:
        stamp=aware(row['bar_start'])
        if stamp<start:continue
        if stamp.time().replace(tzinfo=None)>time(13,20):break
        if stamp!=expected or row.get('quality')!='valid_bar' or not row.get('volume_shares'):
            return {**out,'quality':'unavailable','reason_code':'missing_or_unavailable_minutes'}
        expected=stamp+timedelta(minutes=1)
        if row['low']<=stop:return {**out,'signal_status':'failed_breakout' if triggered else 'invalidated','lifecycle_status':'cancelled','reason_code':'invalidation','bar_end':row['bar_end']}
        if triggered:
            held=held+1 if row['close']>=reference else 0
            if held>=3:triggered['signal_status']='confirmed_uptrend'
            continue
        trigger=(row['close']>reference) if plan['strategy_id']=='trend_pullback_recovery' else (broken is not None and row['low']<=reference*1.002 and row['close']>=reference)
        if trigger and row['close']<=max_entry and 0<row['close']-stop<=2*atr:
            triggered={**out,'signal_status':'new_breakout','lifecycle_status':'triggered','reason_code':'confirmed_observation',
                    'bar_end':row['bar_end'],'available_at':max(aware(row['available_at']),aware(row['bar_end']),available).isoformat(),
                    'reference_price':reference,'stop_price':stop,'max_entry_price':max_entry,'price':row['close']}
        if row['close']>reference and broken is None:broken=row['bar_end']
    due=min(now.replace(second=0,microsecond=0),now.replace(hour=13,minute=21,second=0,microsecond=0))
    if expected<due:return {**out,'quality':'unavailable','reason_code':'missing_tail'}
    if triggered:return triggered
    if now.time().replace(tzinfo=None)>=time(13,21):out.update(lifecycle_status='expired',reason_code='confirmation_window_ended')
    return out


class PlanStore:
    """SQLite WAL provides one durable local writer and indexed immutable revisions."""
    def __init__(self,path):self.path=Path(path)

    def connect(self,write=False):
        if not write and not self.path.exists():return None
        if write:self.path.parent.mkdir(parents=True,exist_ok=True)
        c=sqlite3.connect(str(self.path) if write else self.path.resolve().as_uri()+'?mode=ro',uri=not write,timeout=5)
        c.row_factory=sqlite3.Row
        if write:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript('''CREATE TABLE IF NOT EXISTS plan_revisions(plan_id TEXT,revision INTEGER,payload TEXT,PRIMARY KEY(plan_id,revision));
                CREATE TABLE IF NOT EXISTS plan_heads(plan_id TEXT PRIMARY KEY,current_revision INTEGER,active_revision INTEGER);
                CREATE TABLE IF NOT EXISTS plan_events(event_id TEXT PRIMARY KEY,plan_id TEXT,revision INTEGER,created_at TEXT,payload TEXT);
                CREATE INDEX IF NOT EXISTS plan_event_order ON plan_events(plan_id,revision,created_at);''')
        return c

    def list(self,*,limit=50,offset=0,active=False,identity=None,report_date=None,target_session=None):
        c=self.connect()
        if c is None:return []
        try:
            field='active_revision' if active else 'current_revision'
            clauses=[];args=[]
            for key,val in [('plan_id',identity),('report_date',report_date),('target_session',target_session)]:
                if val:clauses.append(f"json_extract(r.payload,'$.{key}')=?");args.append(val)
            where=' WHERE '+' AND '.join(clauses) if clauses else ''
            rows=c.execute(f'SELECT r.payload,h.active_revision FROM plan_heads h JOIN plan_revisions r ON r.plan_id=h.plan_id AND r.revision=h.{field}'+where+' ORDER BY h.rowid DESC LIMIT ? OFFSET ?',(*args,min(limit,200),offset)).fetchall()
            result=[]
            for row in rows:
                value=json.loads(row['payload'])
                event=c.execute('SELECT payload FROM plan_events WHERE plan_id=? AND revision=? ORDER BY rowid DESC LIMIT 1',(value['plan_id'],value['revision'])).fetchone()
                if event:value['latest_event']=json.loads(event['payload'])
                frozen=c.execute('SELECT payload FROM plan_events WHERE event_id=?',(digest([value['plan_id'],value['revision'],'frozen']),)).fetchone()
                if frozen:
                    value['freeze_event']=json.loads(frozen['payload'])
                    value['available_at']=value['freeze_event']['available_at']
                value['active_revision']=row['active_revision']
                result.append(value)
            return result
        finally:c.close()

    def write_plan(self,payload,*,plan_id=None,expected_revision=None,now=None):
        now=now or datetime.now(TZ);identity=plan_id or uuid.uuid4().hex
        c=self.connect(True)
        try:
            c.execute('BEGIN IMMEDIATE');head=c.execute('SELECT * FROM plan_heads WHERE plan_id=?',(identity,)).fetchone()
            if plan_id and (not head or head['current_revision']!=expected_revision):raise ValueError('revision_conflict')
            revision=head['current_revision']+1 if head else 1
            value={**payload,'schema_version':'stock-observation-plan-v2','plan_id':identity,'revision':revision,
                   'created_at':now.isoformat(),'available_at':now.isoformat(),'lifecycle_status':'draft','signal_status':'watch_only','research_only':True,
                   'strategy_version':VERSION,'conditions':setup_conditions(payload['strategy_id'],payload['features'])}
            c.execute('INSERT INTO plan_revisions VALUES (?,?,?)',(identity,revision,encoded(value)))
            c.execute('INSERT INTO plan_heads VALUES (?,?,NULL) ON CONFLICT(plan_id) DO UPDATE SET current_revision=excluded.current_revision',(identity,revision))
            c.commit();return value
        except BaseException:c.rollback();raise
        finally:c.close()

    def freeze(self,identity,expected_revision,*,now=None):
        now=now or datetime.now(TZ);self.expire_before(now);c=self.connect(True)
        try:
            c.execute('BEGIN IMMEDIATE');head=c.execute('SELECT * FROM plan_heads WHERE plan_id=?',(identity,)).fetchone()
            if not head or head['current_revision']!=expected_revision:raise ValueError('revision_conflict')
            row=c.execute('SELECT payload FROM plan_revisions WHERE plan_id=? AND revision=?',(identity,expected_revision)).fetchone();value=json.loads(row['payload'])
            if value['conditions']['status']!='watch_only' or not value.get('dataset_ids') or value.get('evidence_status')!='verified':raise ValueError('incomplete_evidence')
            if value['target_session']<str(now.date()):raise ValueError('expired_target_session')
            # A repeated freeze must not move the original admission time.
            key=digest([identity,expected_revision,'frozen'])
            old=c.execute('SELECT payload FROM plan_events WHERE event_id=?',(key,)).fetchone()
            if old:c.rollback();return json.loads(old['payload'])
            if c.execute('SELECT count(*) FROM plan_heads WHERE active_revision IS NOT NULL').fetchone()[0]>=200 and head['active_revision'] is None:raise ValueError('active_plan_limit')
            event={'event_id':key,'plan_id':identity,'revision':expected_revision,'lifecycle_status':'frozen','available_at':now.isoformat(),
                   'late_plan':value['target_session']==str(now.date()) and now.time().replace(tzinfo=None)>=time(8,45),'signal_status':'watch_only'}
            c.execute('INSERT INTO plan_events VALUES (?,?,?,?,?)',(key,identity,expected_revision,now.isoformat(),encoded(event)))
            c.execute('UPDATE plan_heads SET active_revision=? WHERE plan_id=?',(expected_revision,identity));c.commit();return event
        except BaseException:c.rollback();raise
        finally:c.close()

    def event(self,plan,result,*,now=None):
        now=now or datetime.now(TZ)
        key=digest([plan['plan_id'],plan['revision'],result['lifecycle_status'],result.get('signal_status'),result.get('reason_code'),result.get('bar_end')])
        event={**result,'event_id':key,'plan_id':plan['plan_id'],'revision':plan['revision'],'ticker':plan['ticker'],
               'strategy_id':plan['strategy_id'],'strategy_version':plan['strategy_version'],'research_only':True,'observed_at':now.isoformat()}
        if result.get('available_at'):
            event['source_available_at']=result['available_at']
            event['available_at']=max(now,aware(result['available_at'])).isoformat()
        c=self.connect(True)
        try:
            c.execute('INSERT OR IGNORE INTO plan_events VALUES (?,?,?,?,?)',(key,plan['plan_id'],plan['revision'],now.isoformat(),encoded(event)));c.commit()
            return json.loads(c.execute('SELECT payload FROM plan_events WHERE event_id=?',(key,)).fetchone()[0])
        finally:c.close()

    def expire_before(self,now):
        """Release past-session admission slots while preserving every revision."""
        if not self.path.exists():return 0
        c=self.connect(True)
        try:
            c.execute('BEGIN IMMEDIATE')
            rows=c.execute("SELECT r.payload FROM plan_heads h JOIN plan_revisions r ON r.plan_id=h.plan_id AND r.revision=h.active_revision WHERE json_extract(r.payload,'$.target_session')<?",(str(now.date()),)).fetchall()
            for row in rows:
                plan=json.loads(row[0]);key=digest([plan['plan_id'],plan['revision'],'session_expired'])
                event={'event_id':key,'plan_id':plan['plan_id'],'revision':plan['revision'],'ticker':plan['ticker'],'lifecycle_status':'expired','signal_status':'watch_only','reason_code':'session_expired','available_at':now.isoformat()}
                c.execute('INSERT OR IGNORE INTO plan_events VALUES (?,?,?,?,?)',(key,plan['plan_id'],plan['revision'],now.isoformat(),encoded(event)))
                c.execute('UPDATE plan_heads SET active_revision=NULL WHERE plan_id=?',(plan['plan_id'],))
            c.commit();return len(rows)
        except BaseException:c.rollback();raise
        finally:c.close()

    def cancel(self,identity,*,now=None):
        c=self.connect(True)
        try:
            c.execute('BEGIN IMMEDIATE');head=c.execute('SELECT active_revision FROM plan_heads WHERE plan_id=?',(identity,)).fetchone()
            if not head:raise ValueError('plan_not_found')
            stamp=(now or datetime.now(TZ)).isoformat();key=digest([identity,head['active_revision'],'cancelled'])
            event={'event_id':key,'plan_id':identity,'revision':head['active_revision'],'lifecycle_status':'cancelled','available_at':stamp,'reason_code':'user_cancelled'}
            c.execute('INSERT OR IGNORE INTO plan_events VALUES (?,?,?,?,?)',(key,identity,head['active_revision'],stamp,encoded(event)))
            c.execute('UPDATE plan_heads SET active_revision=NULL WHERE plan_id=?',(identity,));c.commit();return event
        except BaseException:c.rollback();raise
        finally:c.close()

    def history(self,identity):
        c=self.connect()
        if c is None:return {'revisions':[],'events':[]}
        try:return {key:[json.loads(r[0]) for r in c.execute(sql,(identity,))] for key,sql in {
            'revisions':'SELECT payload FROM plan_revisions WHERE plan_id=? ORDER BY revision',
            'events':'SELECT payload FROM plan_events WHERE plan_id=? ORDER BY rowid'}.items()}
        finally:c.close()

    def identities_at(self,cutoff,*,limit=200):
        """Select plans created by the cutoff before applying the report cap."""
        c = self.connect()
        if c is None:
            return []
        try:
            rows = c.execute("""SELECT h.plan_id FROM plan_heads h JOIN plan_revisions r
                ON r.plan_id=h.plan_id AND r.revision=1
                WHERE julianday(json_extract(r.payload,'$.created_at')) <= julianday(?)
                ORDER BY h.rowid DESC LIMIT ?""",(cutoff.isoformat(),limit))
            return [row[0] for row in rows]
        finally:
            c.close()

    def export_signals(self,folder,day):
        from opportunity_queue import save_json
        c=self.connect()
        if c is None:return
        try:
            events=[json.loads(r[0]) for r in c.execute('SELECT payload FROM plan_events WHERE created_at>=? AND created_at<? ORDER BY rowid',
                (day+'T00:00:00',str(datetime.fromisoformat(day).date()+timedelta(days=1))+'T00:00:00'))]
            # Separate namespace preserves existing daily signals and report parsing.
            save_json(Path(folder)/'stock_observation_plans'/f'signals_{day}.json',{'schema_version':VERSION,'date':day,'signals':events})
        finally:c.close()
