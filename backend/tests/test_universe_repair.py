from scripts.repair_stock_universe import proposed_repairs


def test_repair_requires_unique_dated_matching_evidence_and_preserves_history():
    old = dict(ticker='1563.TWO', symbol='1563', market='TSE', name='巧新', source='fubon_neo',
               is_active=1, latest_snapshot_date='2026-10-08')
    quote = {**old, 'ticker': '1563.TW'}
    snapshot = dict(market='TSE', date='2026-10-08', data=[quote])
    repairs = proposed_repairs([old], {'TSE': snapshot})
    assert repairs[0]['ticker'] == '1563.TW' and old['ticker'] == '1563.TWO'
    for payload in [{**snapshot, 'date': None}, {**snapshot, 'date': '2026-10-07'},
                    {**snapshot, 'data': [quote, quote]}, {**snapshot, 'data': [{**quote, 'name': '不同'}]}]:
        assert proposed_repairs([old], {'TSE': payload}) == []
    assert proposed_repairs([old, {**quote, 'market': 'OTC'}], {'TSE': snapshot}) == []


def test_existing_canonical_before_image_is_preserved_for_recovery():
    old = dict(ticker='1563.TWO', symbol='1563', market='TSE', name='巧新', source='fubon_neo',
               is_active=1, latest_snapshot_date='2026-10-08')
    target = {**old, 'ticker': '1563.TW', 'is_active': 0, 'latest_snapshot_date': '2026-06-18'}
    snapshot = dict(market='TSE', date='2026-10-08', data=[{**old, 'ticker': '1563.TW'}])
    repair = proposed_repairs([old, target], {'TSE': snapshot})[0]
    assert repair['target_before'] == target
    assert repair['target_before']['is_active'] == 0
    assert repair['before']['latest_snapshot_date'] == '2026-10-08'
    assert proposed_repairs([old], {'TSE': snapshot})[0]['target_before'] is None
