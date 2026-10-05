"""Enrich a frozen price snapshot with stored exact-contract evidence, read-only."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from paper_trading.replay_data import CONTRACT_ROWS_SQL, annotate_contracts, bar_fingerprint


def main():
    import pymysql
    from database import core
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError('Refusing to replace an existing snapshot')
    raw = args.input.read_bytes()
    data = json.loads(raw)
    evidence = {'method': 'exact_timestamp_ohlcv_unique_contract_with_stored_expiry',
                'original_sha256': hashlib.sha256(raw).hexdigest(), 'series': {}}
    connection = pymysql.connect(host=core.MYSQL_HOST, port=core.MYSQL_PORT, user=core.MYSQL_USER,
        password=core.MYSQL_PASSWORD, database=core.MYSQL_DATABASE, cursorclass=pymysql.cursors.DictCursor)
    try:
        with connection.cursor() as cursor:
            cursor.execute('START TRANSACTION READ ONLY')
            for key, prefix in [('tx_bars', 'TXF'), ('product_bars', 'TMF')]:
                original = data[key]
                cursor.execute(CONTRACT_ROWS_SQL, (prefix + '%', original[0]['time'][:10],
                                                   original[-1]['time'][:10] + 'T23:59:59.999+08:00'))
                rows = cursor.fetchall()
                enriched = annotate_contracts(original, rows)
                if [bar_fingerprint(b) for b in original] != [bar_fingerprint(b) for b in enriched]:
                    raise ValueError('Enrichment changed price data')
                evidence['series'][key] = {
                    'status_counts': dict(Counter(b['contract_metadata_status'] for b in enriched)),
                    'matched_contracts': sorted({(b['contract_symbol'], b['expiry_date']) for b in enriched if b.get('contract_symbol')}),
                    'contract_evidence_sha256': hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest(),
                    'price_data_unchanged': True,
                }
                data[key] = enriched
    finally:
        connection.rollback()
        connection.close()
    data['contract_evidence'] = evidence
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
    print(json.dumps({'path': str(args.out), 'evidence': evidence}, ensure_ascii=True))


if __name__ == '__main__':
    main()
