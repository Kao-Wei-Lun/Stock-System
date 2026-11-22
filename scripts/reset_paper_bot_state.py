"""Explicit offline reset of selected simulated bots; strategy/account settings survive.

Default is preview. Stop the supervised service before --apply. No broker API,
orders, automatic reset on error, or backups of the discarded simulation state.
"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
TABLES = ('paper_trading_positions', 'paper_trading_orders', 'paper_trading_fills',
          'paper_trading_equity_snapshots', 'paper_trading_risk_events', 'paper_trading_replay_runs')
CONFIG_FIELDS = ('id', 'owner_id', 'account_id', 'name', 'mode', 'product_symbol',
                 'direction_symbol', 'session_mode', 'holding_policy', 'strategy_config_json')


def normalize_ids(values):
    ids = sorted(set(int(v) for v in values))
    if not ids or any(v <= 0 for v in ids):
        raise ValueError('必須明確指定正整數 Bot ID')
    return ids


def assert_service_stopped():
    from service_supervisor import LocalServiceSupervisor, SupervisorSettings
    supervisor = LocalServiceSupervisor(SupervisorSettings(
        python_path=ROOT / 'venv/Scripts/python.exe', working_directory=ROOT / 'backend'),
        runtime_dir=ROOT / '.runtime')
    status = supervisor.status()
    if status['status'] != 'free':
        raise RuntimeError('後端仍在執行或歸屬未確認；請先使用 start.bat stop')
    # The supervisor removes its running state after its child has exited.
    # A free port alone is insufficient during shutdown or a restart backoff.
    if (status.get('state') or {}).get('status') == 'running':
        raise RuntimeError('監管程序尚未完全結束，拒絕清除仍可能被寫入的續接資料')


def checkpoint_files(folder, ids):
    folder = Path(folder).resolve()
    files = []
    for bot_id in ids:
        candidates = [folder / f'{bot_id}.json', folder / f'{bot_id}.tmp',
                      *folder.glob(f'.{bot_id}.*.tmp'),
                      *folder.glob(f'{bot_id}.rollover-*.json')]
        for path in candidates:
            # Resolve every target before deletion; never follow an external link.
            if path.is_symlink() or path.resolve().parent != folder:
                raise ValueError('續接檔路徑超出指定目錄')
            if path.exists():
                if not path.is_file():
                    raise ValueError('續接檔不是一般檔案')
                files.append(path)
    return sorted(set(files))


def config_hash(rows):
    data = [{key: row.get(key) for key in CONFIG_FIELDS} for row in rows]
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def recovery_files(folder, ids):
    if folder is None:
        return []
    root = Path(folder).resolve()
    files = []
    for bot_id in ids:
        path = root / f'{bot_id}.json'
        if path.is_symlink() or path.resolve().parent != root:
            raise ValueError('恢復紀錄路徑超出指定目錄')
        if path.exists():
            if not path.is_file():
                raise ValueError('恢復紀錄不是一般檔案')
            files.append(path)
    return files


async def reset_selected(db, ids, folder, *, apply=False, guard=assert_service_stopped, recovery_folder=None):
    ids = normalize_ids(ids)
    guard()
    placeholders = ','.join(['%s'] * len(ids))
    where = f'`owner_id`=%s AND `bot_id` IN ({placeholders})'
    params = (1, *ids)
    query = f'SELECT * FROM `paper_trading_bots` WHERE `owner_id`=%s AND `id` IN ({placeholders}) ORDER BY `id`'
    rows = await db._fetchall(query, params)
    if [row['id'] for row in rows] != ids or any(row['mode'] != 'realtime' for row in rows):
        raise ValueError('找不到指定的本機即時模擬 Bot；未修改資料')
    files = checkpoint_files(folder, ids)
    recovery = recovery_files(recovery_folder, ids)
    counts = {}
    for table in TABLES:
        result = await db._fetchall(f'SELECT COUNT(*) AS n FROM `{table}` WHERE {where}', params)
        counts[table] = int(result[0]['n'])
    result = {'mode': 'apply' if apply else 'preview', 'bot_ids': ids,
              'rows': counts, 'checkpoint_files': [p.name for p in files],
              'recovery_files': [p.name for p in recovery],
              'config_sha256': config_hash(rows)}
    if not apply:
        return result
    guard()
    async with db.transaction():
        locked = await db._fetchall(query + ' FOR UPDATE', params)
        if config_hash(locked) != result['config_sha256']:
            raise RuntimeError('Bot 設定已變更，停止重設')
        for table in TABLES:
            await db._execute(f'DELETE FROM `{table}` WHERE {where}', params)
        await db._execute(
            'UPDATE `paper_trading_bots` SET `status`=%s, `bar_count`=0, `error_message`=NULL, '
            '`started_at`=NULL, `stopped_at`=NULL, `last_signal_at`=NULL '
            f'WHERE `owner_id`=%s AND `id` IN ({placeholders})', ('idle', *params))
    # Service remains stopped throughout. A filesystem failure is explicit;
    # the command can be rerun, and must not start a bot with leftover state.
    for path in files + recovery:
        path.unlink()
    if checkpoint_files(folder, ids) or recovery_files(recovery_folder, ids):
        raise RuntimeError('仍有續接檔；保持停機並重新執行清理')
    after = await db._fetchall(query, params)
    if config_hash(after) != result['config_sha256']:
        raise RuntimeError('重設後設定核對失敗')
    result['verified'] = True
    return result


async def run(args):
    from database import Database
    db = Database()
    assert_service_stopped()
    await db.connect()
    try:
        return await reset_selected(db, args.bot, ROOT / '.runtime/paper-checkpoints', apply=args.apply,
                                    recovery_folder=ROOT / '.runtime/paper-recovery')
    finally:
        await db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bot', type=int, nargs='+', required=True)
    parser.add_argument('--apply', action='store_true')
    print(json.dumps(asyncio.run(run(parser.parse_args())), ensure_ascii=False, indent=2))
