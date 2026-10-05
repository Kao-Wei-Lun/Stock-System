"""Rerun every frozen trial after execution fixes; never reselect or optimize."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from paper_trading.cost_model import CostModel, TMF_SPEC
from paper_trading.replay_engine import ReplayEngine
from paper_trading.research_audit import audit_day_only_trades
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import StrategyConfig

_SEGMENTS = {}
_RISK = None


def save(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)


def frozen_trials(directory, manifest):
    candidates = {c['candidate_id']: c for c in manifest['candidates']}
    jobs = []
    seen = set()
    for path in sorted(directory.glob('*.json')):
        row = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(row, dict) or not all(k in row for k in ('segment', 'scenario', 'candidate_id', 'strategy_config', 'assessment', 'cost')):
            continue
        if row['strategy_config'] != candidates[row['candidate_id']]['strategy_config']:
            raise ValueError('Trial differs from the preregistered candidate')
        key = (row['segment'], row['scenario'], row['candidate_id'])
        if key in seen:
            raise ValueError('Duplicate frozen trial')
        seen.add(key)
        jobs.append({k: row[k] for k in ('segment', 'scenario', 'candidate_id', 'strategy_config', 'cost')} | {
            'before': row['assessment'], 'original_file': path.name,
            'original_sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    if not jobs:
        raise ValueError('No frozen trials')
    return jobs


def initialize(snapshot, expected_hash, partitions, risk):
    global _RISK
    raw = Path(snapshot).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ValueError('Snapshot changed during replay')
    data = json.loads(raw)
    for segment in ('train', 'validation', 'holdout'):
        days = set(partitions[segment])
        _SEGMENTS[segment] = tuple([b for b in data[key] if b['time'][:10] in days]
                                   for key in ('tx_bars', 'product_bars'))
    _RISK = RiskConfig.from_dict(risk)


def evaluate(job):
    replay = ReplayEngine(_RISK, StrategyConfig.from_dict(job['strategy_config']),
                          CostModel.from_dict(job['cost']), TMF_SPEC).run(*_SEGMENTS[job['segment']])
    return {**job, 'error': replay.error, 'assessment': replay.summary.get('research_assessment'),
            'execution_quality': replay.execution_quality, 'summary': replay.summary,
            'trades': replay.trades, 'fills': replay.fills, 'risk_events': replay.risk_events,
            'account_final': replay.account_final, 'bar_count': replay.bar_count,
            'session_audit': audit_day_only_trades(replay.trades)}


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--original', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    old = json.loads((args.original / 'manifest.json').read_text(encoding='utf-8'))
    raw = args.snapshot.read_bytes()
    data = json.loads(raw)
    if data['contract_evidence']['original_sha256'] != old['dataset_sha256']:
        raise ValueError('Not an enrichment of the frozen baseline')
    jobs = frozen_trials(args.original, old)
    dataset_hash = hashlib.sha256(raw).hexdigest()
    manifest = {'method': 'fixed_trials_contract_correction_v1', 'dataset_sha256': dataset_hash,
                'original_manifest_sha256': hashlib.sha256((args.original / 'manifest.json').read_bytes()).hexdigest(),
                'original_dataset_sha256': old['dataset_sha256'], 'partitions': old['partitions'],
                'risk': old['risk'], 'contract_evidence': data['contract_evidence'], 'trials': jobs,
                'original_selection': json.loads((args.original / 'selection.json').read_text(encoding='utf-8')),
                'reselection': False, 'auto_activation': False, 'historical_test_previously_seen': True,
                'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                 for p in [*sorted((ROOT / 'backend' / 'paper_trading').glob('*.py')), Path(__file__).resolve()]}}
    args.out_dir.mkdir(parents=True, exist_ok=False)
    save(args.out_dir / 'manifest.json', manifest)
    del data, raw
    results = []
    with ProcessPoolExecutor(max_workers=args.workers, initializer=initialize,
            initargs=(str(args.snapshot.resolve()), dataset_hash, old['partitions'], old['risk'])) as pool:
        futures = {pool.submit(evaluate, job): job for job in jobs}
        for future in as_completed(futures):
            job = futures[future]
            try:
                row = future.result()
            except Exception as exc:
                # Preserve failed trials; never substitute them with a new candidate.
                row = {**job, 'error': str(exc), 'execution_quality': {'complete': False, 'valid_for_research': False}}
            save(args.out_dir / job['original_file'], row)
            compact = {k: v for k, v in row.items() if k not in ('trades', 'fills', 'risk_events', 'strategy_config', 'account_final')}
            results.append(compact)
            a = row.get('assessment') or {}
            print(json.dumps({'completed': len(results), 'total': len(jobs), 'id': job['candidate_id'],
                  'segment': job['segment'], 'scenario': job['scenario'], 'error': row.get('error'),
                  'trades': a.get('sample_size'), 'net_pnl': a.get('total_net_pnl'),
                  'execution_quality': row['execution_quality']}, ensure_ascii=True), flush=True)
    save(args.out_dir / 'results.json', sorted(results, key=lambda r: r['original_file']))


if __name__ == '__main__':
    main()
