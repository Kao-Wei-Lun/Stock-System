import json

from operations_evidence import snapshot
from service_supervisor import LocalServiceSupervisor
from test_service_supervisor import settings, FakeClock, ProcessFactory


def test_clean_unrequested_exit_retries_with_bounded_breaker(tmp_path):
    clock = FakeClock()
    supervisor = LocalServiceSupervisor(settings(tmp_path, restart_clean_exit=True),
        runtime_dir=tmp_path / '.runtime', port_probe=lambda _: None,
        popen_factory=ProcessFactory([0, 0, 0]), clock=clock, sleep=clock.sleep)
    assert supervisor.run() == 70
    evidence = snapshot(tmp_path)
    assert evidence['breaker']['status'] == 'restart_breaker_open'
    assert len([e for e in evidence['events'] if e['event'] == 'started']) == 3
    assert all(not e['planned'] for e in evidence['events'] if e['event'] == 'exited')


def test_journal_bounded_and_previous_unknown_is_not_claimed_crash(tmp_path):
    runtime = tmp_path / '.runtime'
    runtime.mkdir()
    (runtime / 'backend-service.json').write_text(json.dumps({'status': 'running', 'started_at': 'old'}))
    supervisor = LocalServiceSupervisor(settings(tmp_path), runtime_dir=runtime,
        port_probe=lambda _: None, popen_factory=ProcessFactory([0]))
    assert supervisor.run() == 0
    assert snapshot(tmp_path)['events'][0]['reason'] == 'unknown_process_or_host_exit'
    for i in range(205):
        supervisor._record_event('example', count=i)
    assert len(json.loads((runtime / 'backend-service-events.json').read_text())['events']) == 200
    assert len(snapshot(tmp_path)['events']) == 20
