from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
import flow_storage
from flow_storage import check_storage


def test_capacity_stops_capture_without_deleting_evidence(tmp_path):
    folder=tmp_path/'flow_stream_events';folder.mkdir()
    path=folder/'evidence.json';path.write_text('1234567890')
    with pytest.raises(OSError,match='capacity'):
        check_storage(tmp_path,budget_bytes=5,minimum_free_bytes=0)
    assert path.read_text()=='1234567890'


def test_concurrent_reads_share_one_inventory_and_noop_maintenance_preserves_it(tmp_path, monkeypatch):
    from flow_archive_maintenance import maintain

    started, release = Event(), Event()
    calls = []

    def scan(folder, scope):
        calls.append(scope)
        started.set()
        assert release.wait(5)
        return {'capital_flow': 10}, {}

    monkeypatch.setattr(flow_storage, '_scan_inventory', scan)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(flow_storage.storage_status, tmp_path)
        assert started.wait(5)
        second = pool.submit(flow_storage.storage_status, tmp_path)
        release.set()
        assert first.result()['used_bytes'] == second.result()['used_bytes'] == 10
    assert maintain(tmp_path, apply=True)['attempted'] == 0
    assert flow_storage.storage_status(tmp_path)['used_bytes'] == 10
    assert calls == ['flow']


def test_live_and_historical_reads_use_separate_lanes_and_busy_is_retryable(client, monkeypatch):
    from routers import alerts
    from isolated_io import IOAdmissionTimeout

    async def run_io(lane, *args, **kwargs):
        if lane == 'flow-history':
            raise IOAdmissionTimeout()
        return {'status': 'available', 'lane': lane}

    monkeypatch.setattr(alerts, 'run_io', run_io)
    assert client.get('/api/capital-flow/storage').json()['lane'] == 'flow-storage'
    assert client.get('/api/market-coverage').json()['lane'] == 'flow-read'
    busy = client.get('/api/capital-flow/timeline?report_date=2026-11-27')
    assert busy.status_code == 503
    assert busy.headers['Retry-After'] == '2'
