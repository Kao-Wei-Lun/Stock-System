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
