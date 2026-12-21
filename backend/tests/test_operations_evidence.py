import json

from operations_evidence import snapshot, _startup_revision
from service_supervisor import LocalServiceSupervisor
from test_service_supervisor import settings, FakeClock, ProcessFactory


def test_startup_revision_without_git_access(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise PermissionError()

    monkeypatch.setattr('operations_evidence.subprocess.check_output', unavailable)
    assert _startup_revision(tmp_path) == 'unknown'
    git = tmp_path / '.git'
    refs = git / 'refs/heads/codex'
    refs.mkdir(parents=True)
    (git / 'HEAD').write_text('ref: refs/heads/codex/main\n')
    (git / 'packed-refs').write_text('a' * 40 + ' refs/heads/codex/main\n')
    assert _startup_revision(tmp_path) == 'a' * 40
    (refs / 'main').write_text('b' * 40)
    assert _startup_revision(tmp_path) == 'b' * 40
    (refs / 'main').write_text('invalid revision')
    assert _startup_revision(tmp_path) == 'unknown'
    (git / 'HEAD').write_text('c' * 40)
    assert _startup_revision(tmp_path) == 'c' * 40
    (git / 'HEAD').write_text('ref: refs/heads/../../HEAD')
    assert _startup_revision(tmp_path) == 'unknown'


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
