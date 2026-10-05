"""Create a new research snapshot from explicit, unique stored-contract evidence."""
import argparse
from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from paper_trading.replay_data import bar_fingerprint
from paper_trading.replay_engine import ReplayEngine


def reconcile(snapshot, evidence):
    data = deepcopy(snapshot)
    changes = []
    evidence_by_key = {}
    for item in evidence:
        key = (item['series'], bar_fingerprint(item['bar']))
        if key in evidence_by_key:
            raise ValueError('Duplicate reconciliation evidence')
        evidence_by_key[key] = item
    for series, prefix in [('tx_bars', 'TXF'), ('product_bars', 'TMF')]:
        for i, bar in enumerate(data[series]):
            if bar.get('contract_metadata_status') == 'verified':
                continue
            item = evidence_by_key.pop((series, bar_fingerprint(bar)), None)
            if not item or len(item['actual_rows']) != 1:
                raise ValueError('A unique actual-contract row is required')
            actual = item['actual_rows'][0]
            if not actual['contract_symbol'].startswith(prefix) or bar_fingerprint(actual)[0] != bar_fingerprint(bar)[0]:
                raise ValueError('Evidence timestamp/product mismatch')
            date.fromisoformat(str(actual['expiry_date'])[:10])
            corrected = {**bar, **{k: float(actual[k]) for k in ('open', 'high', 'low', 'close', 'volume')},
                         'contract_symbol': actual['contract_symbol'], 'expiry_date': str(actual['expiry_date'])[:10],
                         'contract_metadata_status': 'verified', 'reconciled_from_stored_contract': True}
            if ReplayEngine._parse_bar(corrected) is None:
                raise ValueError('Invalid actual-contract OHLC')
            changes.append({'series': series, 'before': bar, 'after': corrected})
            data[series][i] = corrected
    if evidence_by_key:
        raise ValueError('Unused reconciliation evidence')
    data['source'] = 'stored_actual_contract_reconciliation_v1'
    data['warning'] = 'New snapshot: explicit stored-contract corrections; original snapshot unchanged. Missing minutes are not filled.'
    data['reconciliation'] = {'version': 1, 'changed_bars': len(changes), 'changes': changes,
                              'selection_basis': 'unique stored contract at identical timestamp, never strategy PnL'}
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('evidence', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    raw, proof = args.snapshot.read_bytes(), args.evidence.read_bytes()
    data = reconcile(json.loads(raw), json.loads(proof))
    data['reconciliation'].update(parent_sha256=hashlib.sha256(raw).hexdigest(), evidence_sha256=hashlib.sha256(proof).hexdigest())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
    print(json.dumps({'changed_bars': data['reconciliation']['changed_bars'], 'output': str(args.out),
                      'sha256': hashlib.sha256(args.out.read_bytes()).hexdigest()}))


if __name__ == '__main__':
    main()
