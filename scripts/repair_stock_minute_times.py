"""Preview by default. Back up locked rows before canonicalizing identical stock bars."""
import argparse
import asyncio
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from database import db
from stock_bar_time import canonical, normalized, query_bounds, instant


def repair_plan(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[canonical(row['date'])].append(row)
    changes, conflicts = [], []
    for key, group in groups.items():
        try:
            normalized(group)
        except ValueError:
            conflicts.append(key)
            continue
        if len(group) == 1 and group[0]['date'] == key:
            continue
        keep = next((r for r in group if r['date'] == key), group[0])
        changes.append({'keep_id': keep['id'], 'date': key, 'remove_ids': [r['id'] for r in group if r['id'] != keep['id']]})
    return changes, conflicts


async def run(args):
    low_sql, high_sql, low, high = query_bounds(args.start, args.end)
    if (high-low).days > 62:
        raise ValueError('每次稽核最多63天')
    dest = Path(args.output)
    dest.mkdir(parents=True, exist_ok=True)
    await db.connect()
    summary = []
    try:
        for ticker in args.tickers:
            if not ticker.endswith(('.TW', '.TWO')):
                raise ValueError('僅限台股明確市場代號')
            async with db.transaction():
                rows = await db._fetchall('SELECT * FROM ohlcv WHERE ticker=%s AND `interval`=%s AND date>=%s AND date<=%s FOR UPDATE', (ticker, '1m', low_sql, high_sql))
                rows = [r for r in rows if low <= instant(r['date']) <= high]
                changes, conflicts = repair_plan(rows)
                # Exclusive backup creation prevents accidental overwrite of a prior audit.
                path = dest / f'{ticker}-{datetime.now().strftime("%Y%m%d%H%M%S%f")}.json'
                with path.open('x', encoding='utf-8') as handle:
                    json.dump({'ticker': ticker, 'rows': rows, 'changes': changes, 'conflicts': conflicts}, handle, ensure_ascii=False, default=str)
                if args.apply:
                    for change in changes:
                        for row_id in change['remove_ids']:
                            await db._execute('DELETE FROM ohlcv WHERE id=%s AND ticker=%s AND `interval`=%s', (row_id, ticker, '1m'))
                        await db._execute('UPDATE ohlcv SET date=%s WHERE id=%s AND ticker=%s', (change['date'], change['keep_id'], ticker))
                summary.append({'ticker': ticker, 'rows': len(rows), 'changes': len(changes), 'conflicts': len(conflicts), 'applied': args.apply, 'backup': str(path)})
        print(json.dumps(summary, ensure_ascii=False))
    finally:
        await db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--tickers', nargs='+', required=True)
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--apply', action='store_true')
    asyncio.run(run(parser.parse_args()))
