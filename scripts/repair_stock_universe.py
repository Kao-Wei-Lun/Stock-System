"""Preview/repair proven exchange suffix mismatches, preserving all history."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from fubon_symbols import fubon_market_to_ticker


def proposed_repairs(rows, snapshots):
    repairs = []
    for old in rows:
        market, symbol = old.get('market'), old.get('symbol')
        if market not in ('TSE', 'OTC') or not symbol or old.get('source') != 'fubon_neo' or not old.get('is_active'):
            continue
        canonical = fubon_market_to_ticker(symbol, market)
        if old['ticker'] == canonical:
            continue
        payload = snapshots.get(market) or {}
        try:
            snapshot_day = date.fromisoformat(str(payload.get('date')))
        except ValueError:
            continue
        if payload.get('market') != market or str(snapshot_day) != str(old.get('latest_snapshot_date')):
            continue
        matches = [r for r in payload.get('data', []) if r.get('symbol') == symbol and r.get('market') == market]
        if len(matches) != 1 or matches[0].get('ticker') != canonical or matches[0].get('name') != old.get('name'):
            continue
        targets = [r for r in rows if r['ticker'] == canonical]
        if targets and any(r.get('symbol') != symbol or r.get('market') != market for r in targets):
            continue
        repairs.append({'before': old, 'target_before': targets[0] if targets else None,
                        'ticker': canonical, 'source_date': str(snapshot_day)})
    return repairs


def main():
    import pymysql
    import requests
    from database import core
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.out.exists(): raise ValueError('Preserve earlier audit; choose a new output file')
    snapshots = {}
    for market in ('TSE', 'OTC'):
        response = requests.get(f'http://127.0.0.1:8001/api/fubon/snapshot/{market}', timeout=20)
        response.raise_for_status(); snapshots[market] = response.json()
    connection = pymysql.connect(host=core.MYSQL_HOST, port=core.MYSQL_PORT, user=core.MYSQL_USER,
        password=core.MYSQL_PASSWORD, database=core.MYSQL_DATABASE, cursorclass=pymysql.cursors.DictCursor)
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT * FROM tw_equity_universe FOR UPDATE')
            rows = cursor.fetchall()
            repairs = proposed_repairs(rows, snapshots)
            for item in repairs:
                cursor.execute('SELECT ticker,`interval`,COUNT(*) AS bar_count FROM ohlcv WHERE ticker IN (%s,%s) GROUP BY ticker,`interval`', (item['before']['ticker'], item['ticker']))
                item['history_untouched'] = cursor.fetchall()
            # Write recoverable before-images and evidence before committing DB changes.
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open('x', encoding='utf-8') as stream:
                json.dump({'mode': 'apply_requested' if args.apply else 'preview', 'repairs': repairs,
                           'snapshots': snapshots}, stream, ensure_ascii=False, default=str, indent=2)
            if args.apply:
                for item in repairs:
                    old = item['before']
                    cursor.execute('''INSERT INTO tw_equity_universe
                        (ticker,symbol,market,name,sector,security_type,is_etf,is_active,source,latest_snapshot_date,last_seen_at)
                        SELECT %s,symbol,market,name,sector,security_type,is_etf,1,source,latest_snapshot_date,last_seen_at
                        FROM tw_equity_universe WHERE ticker=%s
                        ON DUPLICATE KEY UPDATE name=VALUES(name),sector=VALUES(sector),
                        security_type=VALUES(security_type),is_etf=VALUES(is_etf),is_active=1,
                        source=VALUES(source),latest_snapshot_date=VALUES(latest_snapshot_date),
                        last_seen_at=VALUES(last_seen_at)''', (item['ticker'], old['ticker']))
                    cursor.execute('UPDATE tw_equity_universe SET is_active=0 WHERE ticker=%s', (old['ticker'],))
                connection.commit()
                args.out.with_suffix('.committed.json').write_text(json.dumps({'committed': len(repairs)}), encoding='utf-8')
            else:
                connection.rollback()
            print(json.dumps({'repairs': len(repairs), 'applied': args.apply, 'audit': str(args.out)}))
    finally:
        connection.rollback(); connection.close()


if __name__ == '__main__': main()
