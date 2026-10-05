"""Read-only export of stored futures aliases. Never requests brokerage history."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from paper_trading.replay_data import CONTRACT_ROWS_SQL, annotate_contracts


def main():
    import pymysql
    from database import core
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True, type=date.fromisoformat)
    parser.add_argument('--end', required=True, type=date.fromisoformat)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.end < args.start:
        parser.error('end precedes start')
    connection = pymysql.connect(host=core.MYSQL_HOST, port=core.MYSQL_PORT, user=core.MYSQL_USER,
        password=core.MYSQL_PASSWORD, database=core.MYSQL_DATABASE, cursorclass=pymysql.cursors.DictCursor)
    data = {'source': 'stored_continuous_aliases', 'start': str(args.start), 'end': str(args.end),
            'warning': 'Continuous aliases can contain roll gaps; no roll-adjustment or imputation applied.'}
    try:
        with connection.cursor() as cursor:
            cursor.execute('START TRANSACTION READ ONLY')
            for symbol, key in [('TXF', 'tx_bars'), ('TMF', 'product_bars')]:
                cursor.execute('SELECT date,open,high,low,close,volume FROM ohlcv WHERE ticker=%s AND `interval`=%s AND date>=%s AND date<=%s ORDER BY date',
                    (symbol, '1m', str(args.start), str(args.end) + 'T23:59:59.999+08:00'))
                data[key] = [{'time': str(row['date']), **{k: float(row[k]) for k in ('open','high','low','close','volume')}} for row in cursor.fetchall()]
                cursor.execute(CONTRACT_ROWS_SQL, (symbol + '%', str(args.start), str(args.end) + 'T23:59:59.999+08:00'))
                data[key] = annotate_contracts(data[key], cursor.fetchall())
    finally:
        connection.rollback()
        connection.close()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=True, allow_nan=False)
    print(json.dumps({'path': str(args.out), 'tx_bars': len(data['tx_bars']), 'product_bars': len(data['product_bars'])}))


if __name__ == '__main__':
    main()
