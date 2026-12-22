"""Versioned JSON checkpoints. No pickle, dynamic imports, or code from files."""
from collections import Counter, deque
from dataclasses import replace
from datetime import date, datetime, timedelta
from enum import Enum
import hashlib
import importlib
import inspect
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

DEFAULT_DIR = Path(__file__).resolve().parents[2] / '.runtime' / 'paper-checkpoints'
MODULES = ('cost_model','paper_account','simulation_broker','risk_engine','strategy_engine',
           'strategy_v2','indicator_combo_strategy','tmf_kd_macd_ma_strategy','regime_pullback_strategy',
           'day_trend','hourly_pullback_strategy')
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


def _contracts(bot):
    return {'tx': bot.tx_symbol, 'tmf': bot.tmf_symbol}


def _previous_contracts(data, state):
    if data['version'] == 2:
        return data['contracts']
    # Legacy files did not store contracts separately. Infer only an unambiguous
    # pair, then prove it against the original fingerprint (including all config).
    result = {}
    for role, field in [('tx', '_last_processed_tx_minute'), ('tmf', '_last_processed_minute')]:
        symbols = list(state[field])
        if len(symbols) != 1:
            raise ValueError('舊版續接檔無法確認原契約，需人工核對')
        result[role] = symbols[0]
    return result


def _prior_fingerprint(bot, previous, risk_config):
    return fingerprint(SimpleNamespace(risk_config=risk_config, strategy_config=bot.strategy_config,
        cost_model=bot.cost_model, product=bot.product, tx_symbol=previous['tx'], tmf_symbol=previous['tmf']))


def _validate_rollover(bot, previous, stored_fingerprint, risk_config):
    from fubon_symbols import normalize_futopt_symbol_query
    if _prior_fingerprint(bot, previous, risk_config) != stored_fingerprint:
        raise ValueError('模擬續接設定不符，不能僅以換月處理；原紀錄已保留')
    for role, requested in [('tx', bot.tx_requested_symbol), ('tmf', bot.tmf_requested_symbol)]:
        before = re.fullmatch(r'([A-Z]+)([A-L])(\d)', previous[role])
        after = re.fullmatch(r'([A-Z]+)([A-L])(\d)', _contracts(bot)[role])
        if not before or not after or before[1] != after[1]:
            raise ValueError('換月商品不一致或契約格式不明，停止啟動')
        if normalize_futopt_symbol_query(requested) != after[1]:
            raise ValueError('僅近月商品別名可自動換月，固定契約需人工核對')
        # One-digit exchange years wrap at the decade boundary. Limit migration
        # to a forward interval of at most one year; reject backward/ambiguous moves.
        delta = ((int(after[3]) - int(before[3])) % 10) * 12 + ord(after[2]) - ord(before[2])
        if not 0 <= delta <= 12:
            raise ValueError('契約月份未向前或間隔過長，停止自動換月')


def _backup_rollover(path, raw):
    backup = path.with_name(f'{path.stem}.rollover-{hashlib.sha256(raw).hexdigest()[:16]}.json')
    if backup.exists():
        if backup.read_bytes() != raw:
            raise ValueError('換月備份不一致，停止啟動')
    else:
        with backup.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    return backup.name


def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False).encode('utf-8')


def save(bot):
    # Hold the same lock as candle processing through encoding AND publication;
    # a valid checksum on a torn in-memory account graph is not sufficient.
    with bot._state_lock:
        _save_locked(bot)


def _save_locked(bot):
    path=bot._checkpoint_path
    if path is None:return
    # Never commit a new-contract checkpoint until its strategy is warmed up.
    if bot._checkpoint_rollover_pending:
        raise ValueError('新契約尚未完成預熱，保留原續接檔')
    data={'version':2,'fingerprint':bot._checkpoint_fingerprint,
          'contracts':_contracts(bot),'rollover':bot._checkpoint_rollover,
          'state':encode({k:getattr(bot,k) for k in FIELDS})}
    raw=canonical(data)
    envelope=canonical({'sha256':hashlib.sha256(raw).hexdigest(),'data':data})
    path.parent.mkdir(parents=True,exist_ok=True)
    # Every writer owns a different file. A fixed .tmp can be renamed while a
    # second writer still has it open, corrupting the published JSON afterwards.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', dir=path.parent,
                prefix=f'.{path.stem}.', suffix='.tmp', delete=False) as stream:
            temp = Path(stream.name)
            stream.write(envelope);stream.flush();os.fsync(stream.fileno())
        # Windows readers/virus scanners can briefly deny replacement. Retry
        # only sharing/permission failures, bounded; never truncate the target.
        for attempt in range(4):
            try:
                temp.replace(path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.01 * (2 ** attempt))
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def enable(bot, folder=None, *, settlement_lookup=None, allow_margin_update=False):
    path=Path(folder or DEFAULT_DIR)/f'{int(bot.bot_id)}.json'
    expected=fingerprint(bot)
    if path.exists():
        raw = path.read_bytes()
        envelope=json.loads(raw);data=envelope['data']
        if data['version'] not in (1, 2) or envelope['sha256'] != hashlib.sha256(canonical(data)).hexdigest():
            raise ValueError('模擬續接檔損毀或版本不支援；保留原檔，停止啟動')
        state=decode(data['state'])
        if set(state)!=set(FIELDS):raise ValueError('模擬續接欄位不完整')
        stored = data['fingerprint']
        rollover = stored != expected
        margin_changed = False
        if rollover:
            previous = _previous_contracts(data, state)
            prior_risk = bot.risk_config
            if allow_margin_update:
                old_margin = state['risk'].config.initial_margin_per_contract
                new_margin = bot.risk_config.initial_margin_per_contract
                if (old_margin == state['account'].margin_per_contract and old_margin != new_margin
                        and all(math.isfinite(value) and value > 0 for value in (old_margin, new_margin))):
                    candidate = replace(bot.risk_config, initial_margin_per_contract=old_margin)
                    if _prior_fingerprint(bot, previous, candidate) == stored:
                        # Only the synced initial margin may differ. Preserve
                        # the protection against strategy, cost or risk edits.
                        margin_changed = True
                        prior_risk = candidate
                        rollover = previous != _contracts(bot)
        if rollover:
            _validate_rollover(bot, previous, stored, prior_risk)
            settlement = None
            if state['account'].position or state['broker'].pending_orders:
                if settlement_lookup is None or previous['tmf'] == bot.tmf_symbol:
                    raise ValueError('換月前仍有持倉或待成交委託，需人工核對；原紀錄已保留')
                from paper_trading.expiry import reconcile_expiry
                # Only the decoded copy changes. Warmup and a successful atomic
                # checkpoint publication commit the rollover and settlement together.
                settlement = reconcile_expiry(state, previous['tmf'], settlement_lookup)
            backup = _backup_rollover(path, raw)
            # Preserve financial/risk history and cumulative bar count. Only
            # contract-dependent strategy/market state is replaced by fresh state.
            for key in ('strategy', '_warmup_bar_count', '_warmup_completed_at',
                        '_last_processed_minute', '_last_processed_tx_minute',
                        '_latest_realtime_bar', '_latest_realtime_bar_is_partial',
                        '_current_session_key'):
                state[key] = getattr(bot, key)
            bot._checkpoint_rollover_pending = True
            bot._checkpoint_rollover = {'from':previous, 'to':_contracts(bot),
                'restored_at':datetime.now().astimezone().isoformat(), 'backup':backup}
            if settlement:
                bot._checkpoint_rollover['expiry_settlement'] = settlement
        else:
            bot._checkpoint_rollover = data.get('rollover')
        for k,v in state.items():setattr(bot,k,v)
        if margin_changed:
            bot._pending_initial_margin = bot.risk_config.initial_margin_per_contract
            bot.risk_config = state['risk'].config
            bot._apply_pending_initial_margin()
            expected = fingerprint(bot)
        bot._checkpoint_restored=True
        bot._resume_needs_check=bool(bot.account.position or bot.broker.pending_orders)
    bot._checkpoint_path=path
    bot._checkpoint_fingerprint=expected
    return bot._checkpoint_restored
