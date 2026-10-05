import importlib.util
from pathlib import Path

import pytest


def module():
    spec = importlib.util.spec_from_file_location('reconcile', Path(__file__).resolve().parents[2] / 'scripts/reconcile_futures_snapshot.py')
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


def test_unique_contract_correction_preserves_original():
    bar = dict(time='2026-06-01T09:00:00+08:00', open=100, high=102, low=99, close=101, volume=20, contract_metadata_status='unmatched')
    actual = {**bar, 'volume': 21, 'contract_symbol': 'TMFF6', 'expiry_date': '2026-06-17'}
    data = {'tx_bars': [], 'product_bars': [bar]}
    proof = [{'series': 'product_bars', 'bar': bar, 'actual_rows': [actual]}]
    result = module().reconcile(data, proof)
    assert data['product_bars'][0]['volume'] == 20
    assert result['product_bars'][0]['volume'] == 21
    assert result['reconciliation']['changed_bars'] == 1
    proof[0]['actual_rows'].append({**actual, 'contract_symbol': 'TMFG6'})
    with pytest.raises(ValueError, match='unique'):
        module().reconcile(data, proof)
