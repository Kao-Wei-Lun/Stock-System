"""The correction runner must preserve trial membership, including failures."""
import importlib.util
import json
from pathlib import Path

import pytest


def runner():
    path = Path(__file__).resolve().parents[2] / 'scripts' / 'rerun_futures_contract_fix.py'
    spec = importlib.util.spec_from_file_location('contract_rerun', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_trial_plan_does_not_select_using_performance(tmp_path):
    module = runner()
    candidates = [{'candidate_id': str(i), 'strategy_config': {'strategy_type': 'v2'}} for i in range(2)]
    for i, candidate in enumerate(candidates):
        (tmp_path / f'trial{i}.json').write_text(json.dumps({**candidate, 'segment': 'train',
            'scenario': 'base', 'assessment': {'total_net_pnl': -100 if i else 100}, 'cost': {}}), encoding='utf-8')
    (tmp_path / 'results.json').write_text('[]', encoding='utf-8')
    jobs = module.frozen_trials(tmp_path, {'candidates': candidates})
    assert len(jobs) == 2
    assert jobs[1]['before']['total_net_pnl'] == -100
    assert all(len(j['original_sha256']) == 64 for j in jobs)


def test_trial_plan_rejects_unregistered_parameter_change(tmp_path):
    module = runner()
    candidate = {'candidate_id': 'a', 'strategy_config': {'strategy_type': 'v2'}}
    (tmp_path / 'trial.json').write_text(json.dumps({**candidate, 'strategy_config': {}, 'segment': 'holdout',
        'scenario': 'base', 'assessment': {}, 'cost': {}}), encoding='utf-8')
    with pytest.raises(ValueError, match='preregistered'):
        module.frozen_trials(tmp_path, {'candidates': [candidate]})
