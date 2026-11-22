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


def test_omb_tentative_event_yields_to_known_rescheduled_bls_release(tmp_path):
    store = MarketIntelligenceStore(tmp_path / 'news.sqlite')
    shared = {'kind': 'event', 'event_type': 'macro', 'markets': ['US']}
    store.ingest('omb_pfei', [{**shared, 'title': '美國就業報告（預定）', 'url': 'https://www.whitehouse.gov/test.pdf',
        'release_series': 'employment', 'release_month': '2026-11', 'event_date': '2026-11-06'}],
        now='2026-11-02T00:00:00+00:00')
    store.ingest('bls', [{**shared, 'title': 'Employment Situation for October 2026',
        'url': 'https://www.bls.gov/test', 'event_date': '2026-12-04', 'event_time': '2026-12-04T13:30:00+00:00'}],
        now='2026-11-03T00:00:00+00:00')
    before = store.query(kind='event', cutoff='2026-11-02T12:00:00+00:00')
    after = store.query(kind='event', cutoff='2026-11-03T12:00:00+00:00', future_days=60)
    assert [row['source'] for row in before['items']] == ['omb_pfei']
    assert [row['source'] for row in after['items']] == ['bls']
