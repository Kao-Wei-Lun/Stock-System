"""Opt-in new paper experiments after evidenced price gaps, never real orders."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

TABLES=('paper_trading_positions','paper_trading_orders','paper_trading_fills',
        'paper_trading_equity_snapshots','paper_trading_risk_events','paper_trading_replay_runs')


class WarmupPending(ValueError):
    def __init__(self, available, required=30):
        self.available, self.required = available, required
        super().__init__(f'預熱資料累積中：{available}/{required} 根完整契約分鐘棒')


def policy():
    value=os.getenv('PAPER_BOT_GAP_POLICY','pause').strip()
    if value not in ('pause','restart_experiment'):raise ValueError('invalid_paper_gap_policy')
    return value


def path(bot_id):
    from paper_trading import checkpoint
    if int(bot_id)<=0:raise ValueError('invalid_bot_id')
    return checkpoint.DEFAULT_DIR.parent/'paper-recovery'/f'{int(bot_id)}.json'


def read(bot_id):
    target=path(bot_id)
    if not target.exists():return {}
    value=json.loads(target.read_text(encoding='utf-8'))
    if value.get('bot_id')!=bot_id or value.get('reason')!='exposure_price_gap':
        raise ValueError('invalid_paper_recovery_record')
    return value


def write(bot_id, value):
    target=path(bot_id);target.parent.mkdir(parents=True,exist_ok=True);temporary=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=target.parent,
                prefix=f'.{bot_id}.',suffix='.tmp',delete=False) as stream:
            temporary=Path(stream.name);json.dump(value,stream,ensure_ascii=False,allow_nan=False)
            stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,target)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)


def status(bot_id):
    try:
        value=read(bot_id)
        if value.get('phase') in ('pending','ready'):
            recent=[t for t in value.get('attempts',[]) if time.time()-t<3600]
            next_at=max(value.get('retry_after',0), min(recent)+3600 if len(recent)>=3 else 0)
            value={**value,'next_check_at':datetime.fromtimestamp(next_at,timezone.utc).isoformat() if next_at else None}
        return value
    except (OSError,ValueError,TypeError):
        return {'phase':'invalid','last_error':'模擬恢復紀錄無法讀取，已停止自動重設，需檢查檔案'}


def eligible(meta, now=None):
    now=time.time() if now is None else now
    recent=[t for t in meta.get('attempts',[]) if now-t<3600]
    return len(recent)<3 and now>=meta.get('retry_after',0)


def config_hash(record):
    keys=('id','owner_id','account_id','mode','product_symbol','direction_symbol','strategy_config','session_mode','holding_policy')
    value={k:record.get(k) for k in keys}
    value['strategy_config']=record.get('strategy_config') or json.loads(record.get('strategy_config_json') or '{}')
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()


def begin(bot_id, record, gap):
    old=read(bot_id);now=time.time()
    value={**old,'bot_id':bot_id,'phase':'pending','reason':'exposure_price_gap',
        'generation_id':uuid.uuid4().hex,'generation':old.get('generation',0)+1,
        'config_sha256':config_hash(record),'gap':gap,'reset_at':datetime.now(timezone.utc).isoformat(),
        'performance_continuity':'new_experiment','last_error':None,
        'attempts':[t for t in old.get('attempts',[]) if now-t<3600],
        'notice':'行情缺口後已重新開始模擬；資金、交易與績效重新起算，未模擬缺口內成交。'}
    write(bot_id,value)
    return value


async def prepare(db, record, meta, owner_id):
    """Caller holds bot lifecycle lock and has detached its old handler.

    Durable pending intent precedes DB/file changes. Repeating after a crash is
    safe; ready never re-deletes a newly started experiment's checkpoint.
    """
    bot_id=record['id']
    if record.get('mode')!='realtime' or config_hash(record)!=meta['config_sha256']:
        raise ValueError('模擬設定已改變，停止自動重設')
    if meta['phase']=='pending':
        from paper_trading import checkpoint
        root=checkpoint.DEFAULT_DIR.resolve();target=root/f'{bot_id}.json'
        if target.is_symlink() or target.resolve().parent!=root:raise ValueError('unsafe_paper_checkpoint_path')
        async with db.transaction():
            # Ownership/identity remains checked inside the transaction.
            rows=await db._fetchall('SELECT * FROM paper_trading_bots WHERE id=%s AND owner_id=%s FOR UPDATE',(bot_id,owner_id))
            if len(rows)!=1 or config_hash(rows[0])!=meta['config_sha256']:
                raise ValueError('模擬Bot身分已改變')
            for table in TABLES:
                await db._execute(f'DELETE FROM `{table}` WHERE owner_id=%s AND bot_id=%s',(owner_id,bot_id))
            await db.update_paper_trading_bot(bot_id,{'status':'stopped','bar_count':0,'error_message':None},owner_id=owner_id)
        target.unlink(missing_ok=True)
        meta={**meta,'phase':'ready'};write(bot_id,meta)
    return meta


def attempted(bot_id,meta):
    now=time.time()
    value={**meta,'attempts':[t for t in meta.get('attempts',[]) if now-t<3600]+[now],
           'retry_after':now+60,'last_error':None,'waiting_reason':None}
    write(bot_id,value)
    return value


def waiting_for_warmup(bot_id, error):
    """Undo only this attempt's fault charge; retain pacing and old failures."""
    meta=read(bot_id)
    attempts=list(meta.get('attempts',[]))
    if attempts:attempts.pop()
    write(bot_id,{**meta,'attempts':attempts,'retry_after':time.time()+60,
                  'waiting_reason':'warmup_pending','warmup_complete_bars':error.available,
                  'warmup_required_bars':error.required,'last_error':str(error)})


def failed(bot_id,error):
    meta=read(bot_id)
    if meta:
        meta={**meta,'last_error':str(error)[:200]}
        write(bot_id,meta)


def cancel(bot_id):
    meta=read(bot_id)
    if meta:write(bot_id,{**meta,'phase':'cancelled','last_error':None})
