from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

import service_orphan as orphan


PORT = 8001
LISTENER, LAUNCHER, SUPERVISOR, FOREIGN = 105, 104, 103, 101
SERVER = ("127.0.0.1", PORT)
CLIENT = ("127.0.0.1", 53220)
SID = b"same-ordinary-user"
START = datetime(2026, 11, 30, 8, 24, tzinfo=timezone.utc)


def ticks(stamp):
    difference = stamp - orphan.WINDOWS_EPOCH
    return (difference.days * 86400 + difference.seconds) * 10_000_000 + difference.microseconds * 10


def write_events(runtime, events):
    (runtime / "backend-service-events.json").write_text(
        json.dumps({"version": 1, "events": events}), encoding="utf-8",
    )


def event_pair():
    return [
        {"event": "started", "process_pid": LAUNCHER, "at": START.isoformat()},
        {"event": "exited", "process_pid": LAUNCHER, "at": (START + timedelta(hours=3)).isoformat(),
         "exit_code": None, "reason": "exited", "planned": False},
    ]


def running_state():
    return {
        "schema_version": 1, "status": "running", "service": "quantvision-backend",
        "signature": "uvicorn main:app", "process_pid": LAUNCHER, "supervisor_pid": SUPERVISOR,
        "port": PORT, "started_at": START.isoformat(),
    }


class FakeWindows:
    def __init__(self):
        argv = (str(orphan.PROJECT_ROOT / "venv" / "Scripts" / "python.exe"), "-X", "utf8", "-m",
                "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8001", "--no-use-colors")
        self.processes = {
            LISTENER: SimpleNamespace(parent=LAUNCHER, birth=ticks(START) - 25000, sid=SID, argv=argv),
            LAUNCHER: SimpleNamespace(parent=SUPERVISOR, birth=ticks(START) - 130000, sid=SID, argv=argv),
        }
        self.tcp = [orphan._TcpRow(2, SERVER, ("0.0.0.0", 0), 0),
                    orphan._TcpRow(5, SERVER, CLIENT, LISTENER),
                    orphan._TcpRow(5, CLIENT, SERVER, FOREIGN)]
        self.terminated = []
        self.active_handles = []
        self.deny = set()
        self.exit_when_listener_stops = False
        self.stalled = set()

    @contextmanager
    def process(self, pid, *, terminate=False):
        if pid in self.deny:
            raise orphan._NotProven
        handle = (pid, terminate) if pid in self.processes else None
        self.active_handles.append(handle)
        try:
            yield handle
        finally:
            self.active_handles.remove(handle)

    def tcp_rows(self):
        return self.tcp

    def birth(self, handle):
        return self.processes[handle[0]].birth

    def parent(self, handle):
        return self.processes[handle[0]].parent

    def argv(self, handle):
        return self.processes[handle[0]].argv

    def user_sid(self, handle=None):
        return self.processes[handle[0]].sid if handle else SID

    def stopped(self, handle, milliseconds=0):
        pid = handle[0]
        if not milliseconds:
            return False
        if pid in self.stalled:
            return False
        return pid in self.terminated or (pid == LAUNCHER and self.exit_when_listener_stops)

    def terminate(self, handle):
        pid, terminate = handle
        assert terminate and handle in self.active_handles
        self.terminated.append(pid)
        return True


@pytest.fixture
def native(tmp_path, monkeypatch):
    driver = FakeWindows()
    probe = SimpleNamespace(getsockname=lambda: CLIENT, getpeername=lambda: SERVER)

    @contextmanager
    def silent_socket(port):
        assert port == PORT
        yield probe

    monkeypatch.setattr(orphan, "_Windows", lambda: driver)
    monkeypatch.setattr(orphan, "_unresponsive_socket", silent_socket)
    monkeypatch.setattr(orphan, "_is_silent", lambda probe: True)
    monkeypatch.setattr(orphan, "ON_WINDOWS", True)
    write_events(tmp_path, event_pair())
    return tmp_path, driver


def test_unresponsive_owned_launcher_and_listener_can_recover_under_revalidated_handles(native):
    runtime, driver = native
    proof = orphan.find_orphan(runtime, PORT)
    assert proof and (proof.pid, proof.launcher_pid, proof.supervisor_pid) == (LISTENER, LAUNCHER, SUPERVISOR)
    assert not driver.terminated and not driver.active_handles
    assert orphan.reclaim_orphan(runtime, PORT, proof)
    assert driver.terminated == [LISTENER, LAUNCHER]
    assert not driver.active_handles


@pytest.mark.parametrize("change", [
    "wrong_owner", "wrong_launch_owner", "foreign_argv", "extra_argv", "wrong_parent",
    "late_child", "live_supervisor", "uninspectable_supervisor", "duplicate_socket", "foreign_listener",
])
def test_requires_positive_tcp_parent_owners_and_command_proof(native, change):
    runtime, driver = native
    child, parent = driver.processes[LISTENER], driver.processes[LAUNCHER]
    if change == "wrong_owner":
        child.sid = b"different-user"
    elif change == "wrong_launch_owner":
        parent.sid = b"different-user"
    elif change == "foreign_argv":
        child.argv = (str(runtime / "foreign.exe"), *child.argv[1:])
    elif change == "extra_argv":
        parent.argv += ("--reload",)
    elif change == "wrong_parent":
        child.parent = FOREIGN
    elif change == "late_child":
        child.birth = ticks(START + timedelta(minutes=10))
    elif change == "live_supervisor":
        driver.processes[SUPERVISOR] = SimpleNamespace(birth=parent.birth - 10_000_000)
    elif change == "uninspectable_supervisor":
        driver.deny.add(SUPERVISOR)
    elif change == "duplicate_socket":
        driver.tcp.append(orphan._TcpRow(5, SERVER, CLIENT, FOREIGN))
    elif change == "foreign_listener":
        driver.tcp.append(orphan._TcpRow(2, ("0.0.0.0", PORT), ("0.0.0.0", 0), FOREIGN))
    assert orphan.find_orphan(runtime, PORT) is None
    assert not driver.terminated and not driver.active_handles


@pytest.mark.parametrize("event_change", [
    {"planned": True}, {"exit_code": 0}, {"reason": "restart"}, {"process_pid": FOREIGN},
])
def test_latest_exit_must_be_unplanned_and_without_exit_code(native, event_change):
    runtime, driver = native
    events = event_pair()
    events[-1].update(event_change)
    write_events(runtime, events)
    assert orphan.find_orphan(runtime, PORT) is None
    assert not driver.terminated


def test_supervisor_exception_can_leave_an_authenticated_orphan(native):
    runtime, _ = native
    events = event_pair()
    events[-1]["reason"] = "supervisor_error"
    write_events(runtime, events)
    assert orphan.find_orphan(runtime, PORT) is not None


def test_abrupt_supervisor_exit_requires_committed_state_and_fresh_launch_event(native):
    runtime, driver = native
    write_events(runtime, event_pair()[:1])
    state = runtime / "backend-service.json"
    state.with_suffix(".json.tmp").write_text(json.dumps(running_state()), encoding="utf-8")
    assert orphan.find_orphan(runtime, PORT) is None
    state.write_text(json.dumps({**running_state(), "supervisor_pid": FOREIGN}), encoding="utf-8")
    assert orphan.find_orphan(runtime, PORT) is None
    state.write_text(json.dumps(running_state()), encoding="utf-8")
    assert orphan.find_orphan(runtime, PORT) is not None
    driver.processes[LAUNCHER].birth = ticks(START - timedelta(minutes=2))
    assert orphan.find_orphan(runtime, PORT) is None


def test_reaper_leaves_reused_supervisor_and_exited_launcher_alone(native):
    runtime, driver = native
    driver.processes[SUPERVISOR] = SimpleNamespace(birth=ticks(START + timedelta(minutes=20)))
    driver.exit_when_listener_stops = True
    proof = orphan.find_orphan(runtime, PORT)
    assert proof and orphan.reclaim_orphan(runtime, PORT, proof)
    assert driver.terminated == [LISTENER]


def test_changed_identity_responsive_backend_or_manual_pause_blocks_reclaim(native, monkeypatch):
    runtime, driver = native
    proof = orphan.find_orphan(runtime, PORT)
    assert proof
    assert not orphan.reclaim_orphan(runtime, PORT, replace(proof, launcher_birth=proof.launcher_birth - 10))
    monkeypatch.setattr(orphan, "_is_silent", lambda probe: False)
    assert not orphan.reclaim_orphan(runtime, PORT, proof)
    monkeypatch.setattr(orphan, "_is_silent", lambda probe: True)
    (runtime / "backend-service-paused.json").touch()
    assert not orphan.reclaim_orphan(runtime, PORT, proof)
    assert driver.terminated == []


@pytest.mark.parametrize("marker", ["backend-service.stop", "backend-service.restart", "backend-service-breaker.json"])
def test_operator_control_markers_block_direct_proof(native, marker):
    runtime, driver = native
    (runtime / marker).touch()
    assert orphan.find_orphan(runtime, PORT) is None
    assert not driver.terminated


def test_failed_child_exit_never_kills_launcher(native):
    runtime, driver = native
    proof = orphan.find_orphan(runtime, PORT)
    driver.stalled.add(LISTENER)
    assert proof and not orphan.reclaim_orphan(runtime, PORT, proof)
    assert driver.terminated == [LISTENER]


@pytest.mark.parametrize("received", [b"H", b""])
def test_http_or_eof_proves_no_hung_live_socket(monkeypatch, received):
    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def sendall(self, request):
            assert request.startswith(b"GET /api/health ")

        def recv(self, count):
            assert count == 1
            return received

    monkeypatch.setattr(orphan.socket, "create_connection", lambda target, timeout: Socket())
    with pytest.raises(orphan._NotProven):
        with orphan._unresponsive_socket(PORT):
            pytest.fail("A peer returning data or EOF must not qualify")
