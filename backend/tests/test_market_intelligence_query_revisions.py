from market_intelligence_store import MarketIntelligenceStore


def test_kind_filter_applies_to_latest_known_revision(tmp_path):
    store = MarketIntelligenceStore(tmp_path / 'news.sqlite')
    item = {'source_id': 'same-item', 'title': 'Original', 'kind': 'news',
            'url': 'https://example.com/item', 'published_at': '2026-11-16T00:00:00+00:00'}
    store.ingest('test', [item], now='2026-11-16T01:00:00+00:00')
    store.ingest('test', [{**item, 'title': 'Reclassified', 'kind': 'announcement'}],
                 now='2026-11-16T02:00:00+00:00')
    before = '2026-11-16T01:30:00+00:00'
    after = '2026-11-16T02:30:00+00:00'
    assert store.query(kind='news', cutoff=before)['total'] == 1
    assert store.query(kind='announcement', cutoff=before)['total'] == 0
    assert store.query(kind='news', cutoff=after)['total'] == 0
    assert store.query(kind='announcement', cutoff=after)['items'][0]['title'] == 'Reclassified'
    assert len(store.records(cutoff=after)) == 1


def test_kind_filter_preserves_latest_revision_tie_breaker(tmp_path):
    store = MarketIntelligenceStore(tmp_path / 'news.sqlite')
    item = {'title': 'First', 'kind': 'news', 'url': 'https://example.com/tie'}
    stamp = '2026-11-16T01:00:00+00:00'
    store.ingest('test', [item], now=stamp)
    store.ingest('test', [{**item, 'title': 'Second'}], now=stamp)
    assert store.query(kind='news', cutoff=stamp)['items'][0]['title'] == 'Second'
