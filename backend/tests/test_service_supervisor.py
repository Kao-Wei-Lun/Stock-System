from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import service_supervisor as supervisor_module
from service_supervisor import (
    PREFLIGHT_COLLISION,
    PREFLIGHT_EXPECTED,
    LocalServiceSupervisor,
    SupervisorError,
    SupervisorSettings,
    probe_ready_endpoint,
    request_supervised_restart,
)


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.value += seconds


class FakeProcess:
    def __init__(self, pid: int, exit_code: int) -> None:
        self.pid = pid
        self.exit_code = exit_code
        self.killed = False

    def wait(self, timeout=None):
        return self.exit_code

    def poll(self):
        return self.exit_code

    def kill(self):
        self.killed = True

    def terminate(self):
        self.killed = True


class ProcessFactory:
    def __init__(self, exit_codes: list[int]) -> None:
        self.exit_codes = list(exit_codes)
        self.processes: list[FakeProcess] = []
        self.commands: list[list[str]] = []

    def __call__(self, command, **kwargs):
        self.commands.append(list(command))
        process = FakeProcess(1200 + len(self.processes), self.exit_codes.pop(0))
        self.processes.append(process)
        return process


def settings(tmp_path, **overrides) -> SupervisorSettings:
    values = {
        "python_path": tmp_path / "python.exe",
        "working_directory": tmp_path / "backend",
        "port": 8001,
        "max_crashes": 3,
        "initial_backoff_seconds": 1,
        "max_backoff_seconds": 4,
    }
    values.update(overrides)
    return SupervisorSettings(**values)


def test_preflight_reuses_only_confirmed_quantvision_process(tmp_path):
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    (runtime / "backend-service.json").write_text(
        json.dumps({"process_pid": 42, "port": 8001}),
        encoding="utf-8",
    )
    confirmed = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=runtime,
        port_probe=lambda _port: 42,
        command_line_probe=lambda _pid: (
            f'"{settings(tmp_path).python_path}" -m uvicorn main:app --port 8001'
        ),
    )
    collision = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=runtime,
        port_probe=lambda _port: 99,
        command_line_probe=lambda _pid: "other-server --port 8001",
    )

    assert confirmed.preflight()["status"] == PREFLIGHT_EXPECTED
    assert collision.preflight()["status"] == PREFLIGHT_COLLISION
    with pytest.raises(SupervisorError, match="unconfirmed process"):
        collision.run()


def test_preflight_can_reuse_exact_legacy_launcher_signature_without_state(tmp_path):
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=tmp_path / ".runtime",
        port_probe=lambda _port: 55,
        command_line_probe=lambda _pid: (
            f'"{settings(tmp_path).python_path}" -X utf8 -m uvicorn main:app --port 8001'
        ),
    )

    result = supervisor.preflight()

    assert result["status"] == PREFLIGHT_EXPECTED
    assert result["managed"] is False


def test_preflight_recognizes_listener_descended_from_managed_venv_launcher(tmp_path):
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    (runtime / "backend-service.json").write_text(
        json.dumps({"process_pid": 42, "port": 8001}),
        encoding="utf-8",
    )
    parents = {99: 77, 77: 42}
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=runtime,
        port_probe=lambda _port: 99,
        command_line_probe=lambda _pid: (
            f'"{settings(tmp_path).python_path}" -X utf8 -m uvicorn main:app --port 8001'
        ),
        parent_pid_probe=lambda pid: parents.get(pid),
    )

    result = supervisor.preflight()

    assert result["status"] == PREFLIGHT_EXPECTED
    assert result["process_pid"] == 99
    assert result["managed"] is True


@pytest.mark.parametrize(("listener_is_descendant", "expected_pid"), [(True, "99"), (False, "42")])
def test_windows_tree_termination_targets_only_the_owned_child_tree(
    tmp_path,
    monkeypatch,
    listener_is_descendant,
    expected_pid,
):
    commands = []
    process = FakeProcess(42, 0)
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=tmp_path / ".runtime",
        port_probe=lambda _port: 99,
        command_line_probe=lambda _pid: (
            f'"{settings(tmp_path).python_path}" -X utf8 -m uvicorn main:app --port 8001'
        ),
        parent_pid_probe=lambda pid: 42 if pid == 99 and listener_is_descendant else None,
    )
    monkeypatch.setattr(supervisor_module.sys, "platform", "win32")
    monkeypatch.setattr(supervisor_module.os, "kill", lambda *_args: None)
    monkeypatch.setattr(
        supervisor_module.subprocess,
        "run",
        lambda command, **_kwargs: (
            commands.append(command) or SimpleNamespace(returncode=0)
        ),
    )

    supervisor._terminate_started_process(process)

    assert commands == [["taskkill", "/PID", expected_pid, "/T", "/F"]]


def test_windows_stop_waits_for_supervisor_marker_before_direct_kill(
    tmp_path,
    monkeypatch,
):
    clock = FakeClock()
    observations = iter([99, 99, None])
    commands = []
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=tmp_path / ".runtime",
        port_probe=lambda _port: next(observations),
        command_line_probe=lambda _pid: (
            f'"{settings(tmp_path).python_path}" -X utf8 -m uvicorn main:app --port 8001'
        ),
        clock=clock,
        sleep=clock.sleep,
    )
    monkeypatch.setattr(supervisor_module.sys, "platform", "win32")
    monkeypatch.setattr(
        supervisor_module.subprocess,
        "run",
        lambda command, **_kwargs: (
            commands.append(command) or SimpleNamespace(returncode=0)
        ),
    )

    result = supervisor.request_stop()

    assert result["status"] == "stop_requested"
    assert commands == []
    assert clock.sleeps == [0.25]


def test_stop_does_not_publish_marker_for_unconfirmed_port_owner(tmp_path):
    runtime = tmp_path / ".runtime"
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=runtime,
        port_probe=lambda _port: 99,
        command_line_probe=lambda _pid: "other-server --port 8001",
    )

    with pytest.raises(SupervisorError, match="unconfirmed process"):
        supervisor.request_stop()

    assert not supervisor.stop_marker.exists()
    assert not supervisor.pause_path.exists()


def test_operator_pause_survives_auto_start_and_explicit_start_clears_it(tmp_path):
    runtime = tmp_path / ".runtime"
    service = LocalServiceSupervisor(settings(tmp_path), runtime_dir=runtime,
                                     port_probe=lambda _: None, popen_factory=ProcessFactory([0]))
    assert service.request_stop()["status"] == "already_stopped"
    assert service.pause_path.exists()
    auto = LocalServiceSupervisor(settings(tmp_path, automatic_start=True), runtime_dir=runtime,
                                  port_probe=lambda _: None, popen_factory=ProcessFactory([]))
    assert auto.run() == 0
    assert service.pause_path.exists()
    assert service.run() == 0
    assert not service.pause_path.exists()


def test_automatic_start_preserves_restart_breaker_and_exclusive_supervisor(tmp_path):
    from runtime_lock import runtime_lock
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    auto = LocalServiceSupervisor(settings(tmp_path, automatic_start=True), runtime_dir=runtime,
                                  port_probe=lambda _: None, popen_factory=ProcessFactory([]))
    auto.breaker_path.write_text("{}")
    assert auto.run() == 0 and auto.breaker_path.exists()
    auto.breaker_path.unlink()
    with runtime_lock(runtime / supervisor_module.SUPERVISOR_LOCK) as acquired:
        assert acquired and auto.run() == 0


def test_dependency_failures_do_not_recycle_an_otherwise_responsive_child(tmp_path):
    class Child(FakeProcess):
        def poll(self):
            return 0 if clock.value >= 3 else None

    clock = FakeClock()
    auto = LocalServiceSupervisor(
        settings(tmp_path, health_startup_grace_seconds=0, health_check_interval_seconds=0.5,
                 health_failure_threshold=2),
        runtime_dir=tmp_path / ".runtime", port_probe=lambda _: None,
        health_probe=lambda *_: (False, "database_unavailable"), clock=clock, sleep=clock.sleep,
    )
    child = Child(42, 0)
    auto._write_running_state(child.pid, 0)
    assert auto._wait_for_child(child) == (0, "exited", None)
    assert not auto.last_health_recycle_path.exists()


@pytest.mark.parametrize("components,reason", [
    ({"database": {"connected": False}}, "database_unavailable"),
    ({"frontend": {"available": False}}, "frontend_unavailable"),
])
def test_provider_dependency_reason_is_read_from_health_503(monkeypatch, components, reason):
    import io
    from urllib.error import HTTPError

    def unavailable(url, **_kwargs):
        raise HTTPError(url.full_url, 503, "unready", {},
                        io.BytesIO(json.dumps({"ready": False, "components": components}).encode()))

    monkeypatch.setattr(supervisor_module.urllib.request, "urlopen", unavailable)
    assert probe_ready_endpoint("127.0.0.1", 8001, 1) == (False, reason)


def test_crash_restarts_with_backoff_then_planned_exit_does_not_restart(tmp_path):
    clock = FakeClock()
    factory = ProcessFactory([1, 0])
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=tmp_path / ".runtime",
        port_probe=lambda _port: None,
        popen_factory=factory,
        clock=clock,
        sleep=clock.sleep,
    )

    result = supervisor.run()

    assert result == 0
    assert len(factory.processes) == 2
    assert sum(clock.sleeps) == pytest.approx(1)
    assert not supervisor.state_path.exists()
    assert not supervisor.breaker_path.exists()
    assert factory.commands[0][-3:] == ["--port", "8001", "--no-use-colors"]


def test_restart_storm_opens_breaker_and_stops_spawning(tmp_path):
    clock = FakeClock()
    factory = ProcessFactory([1, 2, 3, 0])
    supervisor = LocalServiceSupervisor(
        settings(tmp_path, max_crashes=3),
        runtime_dir=tmp_path / ".runtime",
        port_probe=lambda _port: None,
        popen_factory=factory,
        clock=clock,
        sleep=clock.sleep,
    )

    result = supervisor.run()
    breaker = json.loads(supervisor.breaker_path.read_text(encoding="utf-8"))

    assert result == 70
    assert len(factory.processes) == 3
    assert breaker["status"] == "restart_breaker_open"
    assert breaker["crash_count"] == 3
    assert "command" not in breaker
    assert "python_path" not in breaker


def test_running_state_contains_no_command_arguments_or_secrets(tmp_path):
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=tmp_path / ".runtime",
        port_probe=lambda _port: None,
    )

    supervisor._write_running_state(123, 2)
    serialized = supervisor.state_path.read_text(encoding="utf-8")

    assert '"signature": "uvicorn main:app"' in serialized
    assert "password" not in serialized.lower()
    assert "api_key" not in serialized.lower()
    assert str(settings(tmp_path).python_path) not in serialized


def test_atomic_json_write_retries_a_windows_sharing_violation_with_unique_tempfiles(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    replacements = []
    actual_replace = supervisor_module.os.replace
    sleep = []
    monkeypatch.setattr(supervisor_module.time, "sleep", sleep.append)

    def replace(source, destination):
        replacements.append(Path(source))
        if len(replacements) <= 2:
            error = PermissionError("temporary sharing violation")
            error.winerror = 32
            raise error
        actual_replace(source, destination)

    monkeypatch.setattr(supervisor_module.os, "replace", replace)
    supervisor_module._atomic_json_write(target, {"status": "running"})
    supervisor_module._atomic_json_write(target, {"status": "healthy"})

    assert sleep == [0.025, 0.05]
    assert len(set(replacements[:3])) == 1
    assert replacements[-1] != replacements[0]
    assert json.loads(target.read_text(encoding="utf-8")) == {"status": "healthy"}
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.parametrize(("winerror", "attempts"), [(33, 4), (None, 1)])
def test_atomic_json_write_preserves_previous_value_when_replace_fails(tmp_path, monkeypatch, winerror, attempts):
    target = tmp_path / "state.json"
    target.write_text('{"status":"healthy"}', encoding="utf-8")
    sources = []
    monkeypatch.setattr(supervisor_module.time, "sleep", lambda _delay: None)

    def replace(source, _destination):
        sources.append(source)
        error = PermissionError("cannot replace status")
        if winerror is not None:
            error.winerror = winerror
        raise error

    monkeypatch.setattr(supervisor_module.os, "replace", replace)
    with pytest.raises(PermissionError):
        supervisor_module._atomic_json_write(target, {"status": "unhealthy"})

    assert len(sources) == attempts
    assert json.loads(target.read_text(encoding="utf-8")) == {"status": "healthy"}
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.parametrize("failing_step", ["publish", "wait"])
def test_run_cleans_exact_started_child_when_supervision_unexpectedly_fails(tmp_path, monkeypatch, failing_step):
    child = PollingProcess(2250)
    terminated = []
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=tmp_path / ".runtime",
        port_probe=lambda _port: None,
        popen_factory=lambda *_args, **_kwargs: child,
    )

    def fail(*_args):
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(supervisor, "_terminate_started_process", terminated.append)
    monkeypatch.setattr(
        supervisor,
        "_write_running_state" if failing_step == "publish" else "_wait_for_child",
        fail,
    )
    with pytest.raises(RuntimeError, match="unexpected failure"):
        supervisor.run()

    assert terminated == [child]
    assert not supervisor.state_path.exists()
    lifecycle = json.loads(
        (supervisor.runtime_dir / "backend-service-events.json").read_text(encoding="utf-8")
    )
    assert lifecycle["events"][-1]["event"] == "exited"
    assert lifecycle["events"][-1]["reason"] == "supervisor_error"
    assert lifecycle["events"][-1]["planned"] is False


def test_restart_request_marker_contains_only_safe_versioned_fields(tmp_path):
    runtime = tmp_path / ".runtime"

    payload = request_supervised_restart(
        runtime,
        reason_code="fubon_ws_maintenance",
        source="scheduler",
    )
    serialized = (runtime / "backend-service.restart").read_text(encoding="utf-8")

    assert set(payload) == {"schema_version", "requested_at", "reason_code", "source"}
    assert payload["reason_code"] == "fubon_ws_maintenance"
    assert "password" not in serialized.lower()
    assert "ticker" not in serialized.lower()
    with pytest.raises(ValueError, match="reason_code"):
        request_supervised_restart(runtime, reason_code="contains account 123")


def test_planned_restart_recycles_child_without_crash_backoff(tmp_path, monkeypatch):
    runtime = tmp_path / ".runtime"
    clock = FakeClock()

    class RunningProcess(FakeProcess):
        def __init__(self, pid):
            super().__init__(pid, 0)
            self.running = True

        def poll(self):
            return None if self.running else self.exit_code

    class RestartFactory:
        def __init__(self):
            self.processes = []

        def __call__(self, _command, **_kwargs):
            if not self.processes:
                process = RunningProcess(2201)
                request_supervised_restart(
                    runtime,
                    reason_code="fubon_ws_maintenance",
                    source="scheduler",
                )
            else:
                process = FakeProcess(2202, 0)
            self.processes.append(process)
            return process

    factory = RestartFactory()
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=runtime,
        port_probe=lambda _port: None,
        popen_factory=factory,
        clock=clock,
        sleep=clock.sleep,
    )

    def terminate(process):
        process.running = False
        process.killed = True

    monkeypatch.setattr(supervisor, "_terminate_started_process", terminate)

    assert supervisor.run() == 0
    assert len(factory.processes) == 2
    assert factory.processes[0].killed is True
    assert clock.sleeps == []
    assert not supervisor.breaker_path.exists()
    assert not supervisor.restart_marker.exists()
    last_restart = json.loads(supervisor.last_restart_path.read_text(encoding="utf-8"))
    assert last_restart["status"] == "completed"
    assert last_restart["reason_code"] == "fubon_ws_maintenance"


def test_planned_stop_takes_priority_over_restart_request(tmp_path, monkeypatch):
    runtime = tmp_path / ".runtime"

    class RunningProcess(FakeProcess):
        def poll(self):
            return None

    class StopFactory:
        def __init__(self):
            self.processes = []

        def __call__(self, _command, **_kwargs):
            process = RunningProcess(3301, 0)
            self.processes.append(process)
            request_supervised_restart(
                runtime,
                reason_code="fubon_ws_maintenance",
                source="scheduler",
            )
            (runtime / "backend-service.stop").write_text("planned\n", encoding="utf-8")
            return process

    factory = StopFactory()
    supervisor = LocalServiceSupervisor(
        settings(tmp_path),
        runtime_dir=runtime,
        port_probe=lambda _port: None,
        popen_factory=factory,
    )
    monkeypatch.setattr(
        supervisor,
        "_terminate_started_process",
        lambda process: setattr(process, "killed", True),
    )

    assert supervisor.run() == 0
    assert len(factory.processes) == 1
    assert factory.processes[0].killed is True
    assert not supervisor.restart_marker.exists()
    assert not supervisor.last_restart_path.exists()


class PollingProcess(FakeProcess):
    def __init__(self, pid: int, *, exit_after_polls: int | None = None) -> None:
        super().__init__(pid, 0)
        self.running = True
        self.exit_after_polls = exit_after_polls
        self.poll_count = 0

    def poll(self):
        self.poll_count += 1
        if not self.running:
            return self.exit_code
        if self.exit_after_polls is not None and self.poll_count >= self.exit_after_polls:
            return self.exit_code
        return None


def test_health_probe_is_not_called_during_startup_grace(tmp_path):
    clock = FakeClock()
    health_calls = []
    process = PollingProcess(4401, exit_after_polls=6)
    supervisor = LocalServiceSupervisor(
        settings(
            tmp_path,
            health_startup_grace_seconds=10,
            health_check_interval_seconds=1,
        ),
        runtime_dir=tmp_path / ".runtime",
        health_probe=lambda *_args: health_calls.append(_args) or (False, "connection_error"),
        clock=clock,
        sleep=clock.sleep,
    )

    exit_code, reason, _ = supervisor._wait_for_child(process)

    assert exit_code == 0
    assert reason == "exited"
    assert health_calls == []


def test_single_health_failure_then_recovery_does_not_recycle(tmp_path):
    clock = FakeClock()
    results = [(False, "connection_error"), (True, "ready")]
    health_calls = {"count": 0}

    def probe(*_args):
        index = min(health_calls["count"], len(results) - 1)
        health_calls["count"] += 1
        return results[index]

    process = PollingProcess(4402, exit_after_polls=4)
    supervisor = LocalServiceSupervisor(
        settings(
            tmp_path,
            health_startup_grace_seconds=0,
            health_check_interval_seconds=0.5,
            health_failure_threshold=2,
        ),
        runtime_dir=tmp_path / ".runtime",
        health_probe=probe,
        clock=clock,
        sleep=clock.sleep,
    )

    exit_code, reason, _ = supervisor._wait_for_child(process)

    assert exit_code == 0
    assert reason == "exited"
    assert process.killed is False
    assert not supervisor.last_health_recycle_path.exists()


def test_heartbeat_write_failure_does_not_interrupt_monitoring(tmp_path, monkeypatch, capsys):
    clock = FakeClock()
    process = PollingProcess(4410, exit_after_polls=4)
    supervisor = LocalServiceSupervisor(
        settings(tmp_path, health_startup_grace_seconds=0, health_check_interval_seconds=0.5),
        runtime_dir=tmp_path / ".runtime",
        health_probe=lambda *_args: (True, "ready"),
        clock=clock,
        sleep=clock.sleep,
    )
    supervisor._write_running_state(process.pid, 0)
    publish = supervisor._write_health_state
    writes = []

    def write(*args, **kwargs):
        writes.append(kwargs["reason_code"])
        if len(writes) < 3:
            raise PermissionError("status file is busy")
        publish(*args, **kwargs)

    monkeypatch.setattr(supervisor, "_write_health_state", write)
    assert supervisor._wait_for_child(process) == (0, "exited", None)
    assert len(writes) == 3
    assert json.loads(supervisor.state_path.read_text(encoding="utf-8"))["health"]["status"] == "healthy"
    assert capsys.readouterr().out.count("Backend health could not be saved") == 1


def test_health_recycle_continues_if_evidence_cannot_be_saved(tmp_path, monkeypatch):
    clock = FakeClock()
    process = PollingProcess(4411)
    supervisor = LocalServiceSupervisor(
        settings(tmp_path, health_startup_grace_seconds=0, health_failure_threshold=1),
        runtime_dir=tmp_path / ".runtime",
        health_probe=lambda *_args: (False, "connection_error"),
        clock=clock,
        sleep=clock.sleep,
    )
    supervisor._write_running_state(process.pid, 0)
    terminated = []
    publish = supervisor_module._atomic_json_write

    def write(path, payload):
        if path == supervisor.last_health_recycle_path:
            raise PermissionError("status file is busy")
        publish(path, payload)

    monkeypatch.setattr(supervisor_module, "_atomic_json_write", write)
    monkeypatch.setattr(supervisor, "_terminate_started_process", terminated.append)
    exit_code, reason, evidence = supervisor._wait_for_child(process)

    assert (exit_code, reason) == (1, "unhealthy")
    assert evidence["reason_code"] == "connection_error"
    assert terminated == [process]
    assert not supervisor.last_health_recycle_path.exists()


def test_consecutive_health_failures_recycle_managed_child(tmp_path, monkeypatch):
    clock = FakeClock()
    process = PollingProcess(4403)
    supervisor = LocalServiceSupervisor(
        settings(
            tmp_path,
            health_startup_grace_seconds=0,
            health_check_interval_seconds=0.5,
            health_failure_threshold=2,
        ),
        runtime_dir=tmp_path / ".runtime",
        health_probe=lambda *_args: (False, "connection_error"),
        clock=clock,
        sleep=clock.sleep,
    )
    supervisor._write_running_state(process.pid, 0)
    monkeypatch.setattr(
        supervisor,
        "_terminate_started_process",
        lambda child: setattr(child, "running", False),
    )

    exit_code, reason, event = supervisor._wait_for_child(process)
    state = json.loads(supervisor.state_path.read_text(encoding="utf-8"))
    recycled = json.loads(
        supervisor.last_health_recycle_path.read_text(encoding="utf-8")
    )

    assert exit_code == 1
    assert reason == "unhealthy"
    assert event["reason_code"] == "connection_error"
    assert state["health"]["consecutive_failures"] == 2
    assert recycled["consecutive_failures"] == 2
    assert "url" not in json.dumps(recycled).lower()
    assert "response" not in json.dumps(recycled).lower()


def test_planned_restart_takes_priority_over_health_probe(tmp_path, monkeypatch):
    runtime = tmp_path / ".runtime"
    process = PollingProcess(4404)
    health_calls = []
    supervisor = LocalServiceSupervisor(
        settings(tmp_path, health_startup_grace_seconds=0),
        runtime_dir=runtime,
        health_probe=lambda *_args: health_calls.append(_args) or (False, "connection_error"),
    )
    request_supervised_restart(
        runtime,
        reason_code="fubon_ws_maintenance",
        source="scheduler",
    )
    monkeypatch.setattr(
        supervisor,
        "_terminate_started_process",
        lambda child: setattr(child, "running", False),
    )

    exit_code, reason, request = supervisor._wait_for_child(process)

    assert exit_code == 0
    assert reason == "restart"
    assert request["reason_code"] == "fubon_ws_maintenance"
    assert health_calls == []


def test_probe_ready_endpoint_requires_ready_true(monkeypatch):
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return b'{"status":"not_ready","ready":false}'

    monkeypatch.setattr(
        supervisor_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )

    assert probe_ready_endpoint("127.0.0.1", 8001, 1) == (False, "not_ready")


@pytest.mark.parametrize('returncode,stdout,reachable,expected', [
    (1, '', False, -1),
    (0, '', True, -1),
    (0, '', False, None),
    (0, 'TCP 127.0.0.1:8001 0.0.0.0:0 LISTENING 0', True, -1),
    (0, 'TCP 127.0.0.1:8001 0.0.0.0:0 LISTENING 42', True, 42),
])
def test_port_probe_never_calls_hidden_listener_free(monkeypatch, returncode, stdout, reachable, expected):
    monkeypatch.setattr(supervisor_module.sys, 'platform', 'win32')
    monkeypatch.setattr(supervisor_module.subprocess, 'run',
        lambda *a, **kw: SimpleNamespace(returncode=returncode, stdout=stdout))
    monkeypatch.setattr(supervisor_module, '_connected_server_pid', lambda port: -1 if reachable else None)
    assert supervisor_module.find_listening_pid(8001) == expected


@pytest.mark.parametrize('rows,expected', [
    ('TCP 127.0.0.1:8001 127.0.0.1:54321 ESTABLISHED 42', 42),
    ('TCP 127.0.0.1:8001 127.0.0.1:54322 ESTABLISHED 42', -1),
    ('TCP 127.0.0.1:54321 127.0.0.1:8001 ESTABLISHED 42', -1),
    ('TCP 127.0.0.1:8001 127.0.0.1:54321 TIME_WAIT 42', -1),
    ('TCP 127.0.0.1:8001 127.0.0.1:54321 ESTABLISHED 0', -1),
    ('TCP 127.0.0.1:8001 127.0.0.1:54321 ESTABLISHED 42\nTCP 127.0.0.1:8001 127.0.0.1:54321 ESTABLISHED 43', -1),
])
def test_hidden_listener_requires_our_exact_live_connection(monkeypatch, rows, expected):
    class Socket:
        opened = False
        def __enter__(self): self.opened = True; return self
        def __exit__(self, *a): self.opened = False
        def settimeout(self, seconds): pass
        def connect(self, address): assert address == ('127.0.0.1', 8001)
        def getsockname(self): return ('127.0.0.1', 54321)
        def sendall(self, data): assert b'GET /api/health ' in data
        def recv(self, size): return b'H'
    connection = Socket()
    monkeypatch.setattr(supervisor_module.socket, 'socket', lambda *a: connection)
    def run(*a, **kw):
        assert connection.opened
        return SimpleNamespace(returncode=0, stdout=rows)
    monkeypatch.setattr(supervisor_module.subprocess, 'run', run)
    assert supervisor_module._connected_server_pid(8001) == expected
    assert not connection.opened


def test_correlated_pid_still_cannot_stop_unconfirmed_process(tmp_path):
    service = LocalServiceSupervisor(settings(tmp_path), runtime_dir=tmp_path/'.runtime',
        port_probe=lambda port: 42, command_line_probe=lambda pid: '')
    assert service.preflight()['status'] == PREFLIGHT_COLLISION
    with pytest.raises(SupervisorError): service.request_stop()
    assert not service.stop_marker.exists()


@pytest.mark.parametrize('bindable,expected', [(True, None), (False, -1)])
def test_windows_connect_timeout_requires_exclusive_bind_proof(monkeypatch, bindable, expected):
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def settimeout(self, seconds): pass
        def connect(self, address): raise TimeoutError('Windows socket timeout')
    monkeypatch.setattr(supervisor_module.socket, 'socket', lambda *a: Socket())
    monkeypatch.setattr(supervisor_module, '_port_bindable', lambda port: bindable)
    assert supervisor_module._connected_server_pid(8001) == expected


def test_exclusive_bind_detects_a_real_listener():
    import socket
    if not hasattr(socket, 'SO_EXCLUSIVEADDRUSE'): pytest.skip('Windows exclusive bind')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        assert not supervisor_module._port_bindable(port)
    assert supervisor_module._port_bindable(port)


@pytest.mark.parametrize('owned,ready', [(False, True), (True, False), (True, True)])
def test_fresh_launch_requires_managed_process_and_ready(tmp_path, owned, ready):
    runtime = tmp_path / '.runtime'
    runtime.mkdir()
    if owned:
        (runtime / 'backend-service.json').write_text(json.dumps({'process_pid': 42, 'port': 8001}))
    service = LocalServiceSupervisor(settings(tmp_path), runtime_dir=runtime,
        port_probe=lambda port: 42,
        command_line_probe=lambda pid: f'{settings(tmp_path).python_path} -m uvicorn main:app --port 8001',
        health_probe=lambda *a: (ready, 'ready' if ready else 'not_ready'))
    if owned and ready:
        assert service.verify_managed_ready()['ready']
    else:
        with pytest.raises(SupervisorError): service.verify_managed_ready()
