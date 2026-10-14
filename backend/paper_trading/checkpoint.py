"""Versioned JSON checkpoints. No pickle, dynamic imports, or code from files."""
from collections import Counter, deque
from datetime import date, datetime, timedelta
from enum import Enum
import hashlib
import importlib
import inspect
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

DEFAULT_DIR = Path(__file__).resolve().parents[2] / '.runtime' / 'paper-checkpoints'
MODULES = ('cost_model','paper_account','simulation_broker','risk_engine','strategy_engine',
           'strategy_v2','indicator_combo_strategy','tmf_kd_macd_ma_strategy','regime_pullback_strategy')
REGISTRY = {'types.SimpleNamespace':SimpleNamespace}
for name in MODULES:
    module = importlib.import_module('paper_trading.'+name)
    REGISTRY.update({c.__module__+'.'+c.__name__:c for c in vars(module).values()
                     if inspect.isclass(c) and c.__module__ == module.__name__})

FIELDS = ('account','broker','risk','strategy','_current_date','_current_session_key','_bar_count',
          '_warmup_bar_count','_warmup_completed_at','_last_processed_minute','_last_processed_tx_minute',
          '_latest_realtime_bar','_latest_realtime_bar_is_partial')


def encode(value, memo=None):
    memo = {} if memo is None else memo
    if isinstance(value, Enum):return {'enum':value.__class__.__module__+'.'+value.__class__.__name__,'value':value.value}
    if isinstance(value,float) and not math.isfinite(value):return {'float':repr(value)}
    if value is None or isinstance(value,(str,bool,int,float)):return value
    if isinstance(value,(datetime,date)):return {'date_type':type(value).__name__,'value':value.isoformat()}
    if isinstance(value,timedelta):return {'seconds':value.total_seconds()}
    if isinstance(value,tuple):return {'tuple':[encode(v,memo) for v in value]}
    key=id(value)
    if key in memo:return {'ref':memo[key]}
    identifier=memo.setdefault(key,len(memo))
    if isinstance(value,(list,deque)):
        return {'id':identifier,'type':'deque' if isinstance(value,deque) else 'list','maxlen':getattr(value,'maxlen',None),'items':[encode(v,memo) for v in value]}
    if isinstance(value,dict):
        return {'id':identifier,'type':'counter' if isinstance(value,Counter) else 'dict','items':[[encode(k,memo),encode(v,memo)] for k,v in value.items()]}
    kind=value.__class__.__module__+'.'+value.__class__.__name__
    if kind not in REGISTRY:raise ValueError('Unsupported checkpoint type: '+kind)
    return {'id':identifier,'type':kind,'items':[[k,encode(v,memo)] for k,v in vars(value).items()]}


def decode(value, memo=None):
    memo={} if memo is None else memo
    if not isinstance(value,dict):return value
    if 'ref' in value:return memo[value['ref']]
    if 'float' in value:return float(value['float'])
    if 'enum' in value:return REGISTRY[value['enum']](value['value'])
    if 'date_type' in value:return {'date':date,'datetime':datetime}[value['date_type']].fromisoformat(value['value'])
    if 'seconds' in value:return timedelta(seconds=value['seconds'])
    if 'tuple' in value:return tuple(decode(v,memo) for v in value['tuple'])
    kind=value['type']
    if kind in ('list','deque'):obj=[] if kind=='list' else deque(maxlen=value.get('maxlen'))
    elif kind in ('dict','counter'):obj={} if kind=='dict' else Counter()
    else:obj=object.__new__(REGISTRY[kind])
    memo[value['id']]=obj
    if kind in ('list','deque'):obj.extend(decode(v,memo) for v in value['items'])
    elif kind in ('dict','counter'):obj.update((decode(k,memo),decode(v,memo)) for k,v in value['items'])
    else:
        for k,v in value['items']:object.__setattr__(obj,k,decode(v,memo))
    return obj


def fingerprint(bot):
    value=encode([bot.risk_config,bot.strategy_config,bot.cost_model,bot.product,bot.tx_symbol,bot.tmf_symbol])
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False).encode('utf-8')


def save(bot):
    path=bot._checkpoint_path
    if path is None:return
    data={'version':1,'fingerprint':bot._checkpoint_fingerprint,'state':encode({k:getattr(bot,k) for k in FIELDS})}
    raw=canonical(data)
    envelope=canonical({'sha256':hashlib.sha256(raw).hexdigest(),'data':data})
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp')
    with temp.open('wb') as stream:
        stream.write(envelope);stream.flush();os.fsync(stream.fileno())
    temp.replace(path)


def enable(bot, folder=None):
    path=Path(folder or DEFAULT_DIR)/f'{int(bot.bot_id)}.json'
    expected=fingerprint(bot)
    if path.exists():
        envelope=json.loads(path.read_text(encoding='utf-8'));data=envelope['data']
        if data['version'] != 1 or data['fingerprint'] != expected or envelope['sha256'] != hashlib.sha256(canonical(data)).hexdigest():
            raise ValueError('模擬續接檔損毀或設定／契約不符；保留原檔，停止啟動')
        state=decode(data['state'])
        if set(state)!=set(FIELDS):raise ValueError('模擬續接欄位不完整')
        for k,v in state.items():setattr(bot,k,v)
        bot._checkpoint_restored=True
        bot._resume_needs_check=bool(bot.account.position or bot.broker.pending_orders)
    bot._checkpoint_path=path
    bot._checkpoint_fingerprint=expected
    return bot._checkpoint_restored
