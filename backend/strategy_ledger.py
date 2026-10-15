"""Append-only manual multi-strategy books; never routes orders to a broker."""
from datetime import datetime, timezone
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

LEDGER_PATH=Path(__file__).resolve().parents[1]/'.runtime'/'strategy-ledger.sqlite3'


class PoolInput(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    name:str=Field(min_length=1,max_length=80)
    mode:Literal['manual_actual','manual_simulation']
    currency:Literal['TWD']='TWD'
    starting_cash:float=Field(ge=0)


class LedgerEvent(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    request_id:str=Field(pattern=r'^[a-zA-Z0-9_-]{1,100}$')
    at:datetime
    kind:Literal['deposit','withdrawal','income','expense','trade','mark']
    strategy:str=Field(default='',max_length=80)
    symbol:str=Field(default='',max_length=30)
    instrument:Literal['stock','future']='stock'
    sector:str=Field(default='',max_length=80)
    quantity:int=0
    price:float=Field(default=0,ge=0)
    multiplier:float=Field(default=1,gt=0)
    margin:float=Field(default=0,ge=0)
    fee:float=Field(default=0,ge=0)
    tax:float=Field(default=0,ge=0)
    amount:float=Field(default=0,ge=0)

    @model_validator(mode='after')
    def valid(self):
        if self.at.tzinfo is None or self.at > datetime.now(timezone.utc):raise ValueError('日期需含時區且不得在未來')
        if self.kind in ('trade','mark') and (not self.symbol.strip() or self.price<=0):raise ValueError('需標的及正價格')
        if self.kind=='trade':
            if not self.strategy.strip() or not self.sector.strip() or not self.quantity:raise ValueError('交易需策略、產業與非零股數／口數')
            if self.instrument=='stock' and self.multiplier!=1:raise ValueError('股票乘數必須為1')
            if self.instrument=='future' and self.margin<=0:raise ValueError('期貨需每口保證金')
        if self.kind in ('deposit','withdrawal') and self.amount<=0:raise ValueError('入出金需正金額')
        if self.kind in ('income','expense') and (self.amount<=0 or not self.strategy.strip()):raise ValueError('股息／費用需正金額與策略歸屬')
        return self


@contextmanager
def connect(path=None):
    path=Path(path or LEDGER_PATH);path.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path,timeout=10);c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('CREATE TABLE IF NOT EXISTS pools(id INTEGER PRIMARY KEY,name TEXT,mode TEXT,currency TEXT,starting_cash REAL,created_at TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,pool_id INTEGER REFERENCES pools(id),request_id TEXT,payload TEXT,UNIQUE(pool_id,request_id))')
    c.commit()
    try:
        with c:yield c
    finally:c.close()


def calculate(pool, events):
    cash=float(pool['starting_cash']);flows=cash;positions={};marks={};contributions={};metadata={}
    last=None
    for e in events:
        stamp=datetime.fromisoformat(e['at'])
        if last and stamp<last:raise ValueError('帳本事件不得倒序，請以新資金池匯入完整歷史')
        last=stamp
        if e['kind'] in ('deposit','withdrawal'):
            amount=e['amount']*(1 if e['kind']=='deposit' else -1)
            if cash+amount<0:raise ValueError('可用現金不足')
            cash+=amount;flows+=amount
        elif e['kind'] in ('income','expense'):
            row=contributions.setdefault(e['strategy'],{'realized':0.,'fees':0.,'taxes':0.})
            if e['kind']=='income':cash+=e['amount'];row['realized']+=e['amount']
            else:cash-=e['amount'];row['fees']+=e['amount']
        elif e['kind']=='mark':
            marks[e['symbol']]=(e['price'],e['at'])
        else:
            symbol,strategy=e['symbol'],e['strategy'];key=(strategy,symbol)
            meta=(e['instrument'],e['multiplier'],e['margin'],e['sector'])
            if symbol in metadata and metadata[symbol]!=meta:raise ValueError('同標的商品規格／產業不一致')
            metadata[symbol]=meta
            p=positions.setdefault(key,dict(strategy=strategy,symbol=symbol,instrument=e['instrument'],sector=e['sector'],quantity=0,average=0,multiplier=e['multiplier'],margin=e['margin']))
            contribution=contributions.setdefault(strategy,{'realized':0.,'fees':0.,'taxes':0.})
            old,delta=p['quantity'],e['quantity'];new=old+delta
            if p['instrument']=='stock' and new<0:raise ValueError('股票帳本不支援借券放空')
            closing=min(abs(old),abs(delta)) if old*delta<0 else 0
            realized=closing*(e['price']-p['average'])*(1 if old>0 else -1)*p['multiplier']
            costs=e['fee']+e['tax']
            next_cash=cash-costs+(-delta*e['price'] if p['instrument']=='stock' else realized)
            # New risk must fit this ONE pool; losses on closing remain recordable.
            other_margin=sum(abs(v['quantity'])*v['margin'] for k,v in positions.items() if k!=key and v['instrument']=='future')
            margin=other_margin+(abs(new)*p['margin'] if p['instrument']=='future' else 0)
            opening=abs(delta)>closing
            if opening and next_cash<margin:raise ValueError('共用資金池現金／保證金不足')
            cash=next_cash
            contribution['realized']+=realized;contribution['fees']+=e['fee'];contribution['taxes']+=e['tax']
            if not old or old*delta>0:p['average']=(abs(old)*p['average']+abs(delta)*e['price'])/abs(new)
            elif old*new<0:p['average']=e['price']
            elif new==0:p['average']=0
            p['quantity']=new;marks[symbol]=(e['price'],e['at'])
        held_margin=sum(abs(v['quantity'])*v['margin'] for v in positions.values() if v['instrument']=='future')
        if e['kind']=='withdrawal' and cash<held_margin:raise ValueError('出金不得占用持倉保證金')
    equity=cash;gross=net=margin=0.;sectors={};active=[]
    for p in positions.values():
        if not p['quantity']:continue
        price,at=marks[p['symbol']];qty=p['quantity'];exposure=qty*price*p['multiplier']
        unrealized=qty*(price-p['average'])*p['multiplier']
        equity+=exposure if p['instrument']=='stock' else unrealized
        gross+=abs(exposure);net+=exposure
        margin+=abs(qty)*p['margin'] if p['instrument']=='future' else 0
        bucket=sectors.setdefault(p['sector'],{'gross':0.,'net':0.});bucket['gross']+=abs(exposure);bucket['net']+=exposure
        contributions[p['strategy']]['unrealized']=contributions[p['strategy']].get('unrealized',0)+unrealized
        active.append({**p,'mark':price,'mark_at':at,'notional':exposure,'unrealized':unrealized})
    for row in contributions.values():row['net_pnl']=row['realized']+row.get('unrealized',0)-row['fees']-row['taxes']
    return {'cash':cash,'equity':equity,'net_contributions':flows,'investment_pnl':equity-flows,
            'margin_used':margin,'free_cash':cash-margin,'gross_notional':gross,'net_notional':net,
            'positions':active,'sectors':sectors,'strategies':contributions,'last_event_at':last.isoformat() if last else None,
            'notice':'人工獨立帳本，價格時間逐筆顯示；非即時券商對帳，不與既有資產或獨立Bot重複加總，不送出委託。名目曝險不代表停損上限。'}


def list_pools(path=None):
    with connect(path) as c:return [dict(r) for r in c.execute('SELECT * FROM pools ORDER BY id')]


def create_pool(payload,path=None):
    with connect(path) as c:
        cur=c.execute('INSERT INTO pools(name,mode,currency,starting_cash,created_at) VALUES(?,?,?,?,?)',
                      (payload.name,payload.mode,payload.currency,payload.starting_cash,datetime.now(timezone.utc).isoformat()))
        return cur.lastrowid


def read_pool(pool_id,path=None):
    with connect(path) as c:
        pool=c.execute('SELECT * FROM pools WHERE id=?',(pool_id,)).fetchone()
        if pool is None:raise ValueError('資金池不存在')
        events=[json.loads(r[0]) for r in c.execute('SELECT payload FROM events WHERE pool_id=? ORDER BY id',(pool_id,))]
        return {'pool':dict(pool),'events':events,'summary':calculate(pool,events)}


def append_event(pool_id,event,path=None):
    payload=event.model_dump(mode='json');raw=json.dumps(payload,sort_keys=True,ensure_ascii=False)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE')
        pool=c.execute('SELECT * FROM pools WHERE id=?',(pool_id,)).fetchone()
        if pool is None:raise ValueError('資金池不存在')
        old=c.execute('SELECT payload FROM events WHERE pool_id=? AND request_id=?',(pool_id,event.request_id)).fetchone()
        if old:
            if old[0]!=raw:raise ValueError('相同請求代碼的內容不同')
            return {'saved':False,'duplicate':True}
        events=[json.loads(r[0]) for r in c.execute('SELECT payload FROM events WHERE pool_id=? ORDER BY id',(pool_id,))]
        calculate(pool,events+[payload])
        c.execute('INSERT INTO events(pool_id,request_id,payload) VALUES(?,?,?)',(pool_id,event.request_id,raw))
        return {'saved':True,'duplicate':False}
