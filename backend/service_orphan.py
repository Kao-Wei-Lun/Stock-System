"""Identify a hung Windows launcher left by this project's dead supervisor."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import select
import socket
import struct


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ON_WINDOWS = os.name == "nt"
LOOPBACK = "127.0.0.1"
WINDOWS_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
EARLY_LAUNCH = timedelta(seconds=5)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SYNCHRONIZE = 0x100000
PROCESS_TERMINATE = 1
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258


class _NotProven(Exception):
    pass


@dataclass(frozen=True)
class Orphan:
    listener_pid: int
    launcher_pid: int
    supervisor_pid: int
    listener_birth: int
    launcher_birth: int
    started_at: datetime

    @property
    def pid(self) -> int:
        return self.listener_pid


@dataclass(frozen=True)
class _TcpRow:
    state: int
    local: tuple[str, int]
    remote: tuple[str, int]
    pid: int


class _TcpNativeRow(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in (
        "state", "local_addr", "local_port", "remote_addr", "remote_port", "pid",
    )]


class _ProcessBasicInfo(ctypes.Structure):
    _fields_ = [
        ("exit_status", wintypes.LONG), ("peb", ctypes.c_void_p),
        ("affinity", ctypes.c_size_t), ("priority", wintypes.LONG),
        ("pid", ctypes.c_size_t), ("parent_pid", ctypes.c_size_t),
    ]


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", wintypes.USHORT), ("maximum", wintypes.USHORT), ("buffer", ctypes.c_void_p)]


class _Windows:
    def __init__(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        iphlp = ctypes.WinDLL("iphlpapi")

        def bind(dll, name, result, *args):
            function = getattr(dll, name)
            function.restype, function.argtypes = result, args
            return function

        handle, dword = wintypes.HANDLE, wintypes.DWORD
        ptr, pdword = ctypes.c_void_p, ctypes.POINTER(dword)
        filetime = ctypes.POINTER(wintypes.FILETIME)
        self._open = bind(kernel, "OpenProcess", handle, dword, wintypes.BOOL, dword)
        self._close = bind(kernel, "CloseHandle", wintypes.BOOL, handle)
        self._get_times = bind(kernel, "GetProcessTimes", wintypes.BOOL, handle, filetime, filetime, filetime, filetime)
        self._wait = bind(kernel, "WaitForSingleObject", dword, handle, dword)
        self._terminate = bind(kernel, "TerminateProcess", wintypes.BOOL, handle, dword)
        self._current = bind(kernel, "GetCurrentProcess", handle)
        self._free = bind(kernel, "LocalFree", handle, handle)
        self._open_token = bind(advapi, "OpenProcessToken", wintypes.BOOL, handle, dword, ctypes.POINTER(handle))
        self._token_info = bind(advapi, "GetTokenInformation", wintypes.BOOL, handle, dword, ptr, dword, pdword)
        self._sid_length = bind(advapi, "GetLengthSid", dword, ptr)
        self._process_info = bind(ntdll, "NtQueryInformationProcess", wintypes.LONG, handle, dword, ptr, dword, pdword)
        self._split = bind(shell, "CommandLineToArgvW", ctypes.POINTER(wintypes.LPWSTR),
                           wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
        self._tcp_table = bind(iphlp, "GetExtendedTcpTable", dword, ptr, pdword, wintypes.BOOL, dword, dword, dword)

    @contextmanager
    def process(self, pid: int, *, terminate: bool = False):
        access = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE
        handle = self._open(access | (PROCESS_TERMINATE if terminate else 0), False, pid)
        if not handle:
            if ctypes.get_last_error() != 87:  # Access denied and ambiguous failures are not absence.
                raise _NotProven
            yield None
            return
        try:
            yield handle
        finally:
            self._close(handle)

    def birth(self, handle) -> int:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self._get_times(handle, *(ctypes.byref(value) for value in times)):
            raise _NotProven
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def stopped(self, handle, milliseconds: int = 0) -> bool:
        status = self._wait(handle, milliseconds)
        if status not in (WAIT_OBJECT_0, WAIT_TIMEOUT):
            raise _NotProven
        return status == WAIT_OBJECT_0

    def terminate(self, handle) -> bool:
        return bool(self._terminate(handle, 1))

    def user_sid(self, handle=None) -> bytes:
        token = wintypes.HANDLE()
        if not self._open_token(handle if handle is not None else self._current(), 0x0008, ctypes.byref(token)):
            raise _NotProven
        try:
            needed = wintypes.DWORD()
            self._token_info(token, 1, None, 0, ctypes.byref(needed))
            if not 0 < needed.value <= 65536:
                raise _NotProven
            raw = ctypes.create_string_buffer(needed.value)
            if not self._token_info(token, 1, raw, needed.value, ctypes.byref(needed)):
                raise _NotProven
            sid = ctypes.cast(raw, ctypes.POINTER(ctypes.c_void_p))[0]
            if not sid:
                raise _NotProven
            length = self._sid_length(sid)
            if not 0 < length <= 68:
                raise _NotProven
            return ctypes.string_at(sid, length)
        finally:
            self._close(token)

    def parent(self, handle) -> int:
        basic = _ProcessBasicInfo()
        if self._process_info(handle, 0, ctypes.byref(basic), ctypes.sizeof(basic), None) != 0:
            raise _NotProven
        return basic.parent_pid

    def argv(self, handle) -> tuple[str, ...]:
        needed = wintypes.DWORD()
        self._process_info(handle, 60, None, 0, ctypes.byref(needed))
        if not ctypes.sizeof(_UnicodeString) < needed.value <= 131072:
            raise _NotProven
        raw = ctypes.create_string_buffer(needed.value)
        if self._process_info(handle, 60, raw, needed.value, None) != 0:
            raise _NotProven
        text = _UnicodeString.from_buffer(raw)
        start = ctypes.addressof(raw)
        if (not text.buffer or text.length % 2 or text.length == 0 or
                not start <= text.buffer <= start + needed.value - text.length):
            raise _NotProven
        command = ctypes.wstring_at(text.buffer, text.length // 2)
        count = ctypes.c_int()
        argv = self._split(command, ctypes.byref(count))
        if not argv:
            raise _NotProven
        try:
            return tuple(argv[i] for i in range(count.value))
        finally:
            self._free(ctypes.cast(argv, ctypes.c_void_p))

    def tcp_rows(self) -> list[_TcpRow]:
        needed = wintypes.DWORD()
        raw = None
        for _ in range(3):
            status = self._tcp_table(raw, ctypes.byref(needed), False, socket.AF_INET, 5, 0)
            if status == 0:
                break
            if status != 122 or not 4 <= needed.value <= 16 * 1024 * 1024:
                raise _NotProven
            raw = ctypes.create_string_buffer(needed.value)
        else:
            raise _NotProven
        if raw is None:
            raise _NotProven
        count = wintypes.DWORD.from_buffer(raw).value
        start = ctypes.sizeof(wintypes.DWORD)
        size = ctypes.sizeof(_TcpNativeRow)
        if start + count * size > len(raw):
            raise _NotProven
        rows = []
        for offset in range(start, start + count * size, size):
            row = _TcpNativeRow.from_buffer(raw, offset)
            local = (socket.inet_ntoa(struct.pack("<I", row.local_addr)), socket.ntohs(row.local_port & 0xffff))
            remote = (socket.inet_ntoa(struct.pack("<I", row.remote_addr)), socket.ntohs(row.remote_port & 0xffff))
            rows.append(_TcpRow(row.state, local, remote, row.pid))
        return rows


def _socket_owner(probe, rows: list[_TcpRow]) -> int:
    client, server = probe.getsockname(), probe.getpeername()
    if client[0] != LOOPBACK or server[0] != LOOPBACK:
        raise _NotProven
    exact = [row.pid for row in rows if row.state == 5 and row.local == server and row.remote == client]
    if len(exact) != 1 or exact[0] <= 0:
        raise _NotProven
    # Hidden ownership (PID 0 or no listener row) is expected in the incident.
    # Visible conflicting listeners on the same local endpoint are not.
    if any(row.state == 2 and row.local in (server, ("0.0.0.0", server[1]))
           and row.pid not in (0, exact[0]) for row in rows):
        raise _NotProven
    return exact[0]


@contextmanager
def _unresponsive_socket(port: int):
    with socket.create_connection((LOOPBACK, port), timeout=2) as probe:
        probe.sendall(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n\r\n")
        try:
            probe.recv(1)
        except TimeoutError:
            yield probe
            return
        # Any data or a closed socket is weaker evidence than a live hung peer.
        raise _NotProven


def _is_silent(probe) -> bool:
    readable, _, exceptional = select.select([probe], [], [probe], 0)
    return not readable and not exceptional


def _read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise _NotProven
    return value


def _timestamp(value) -> datetime:
    if not isinstance(value, str):
        raise _NotProven
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise _NotProven
    return stamp


def stale_maintenance_request(runtime: Path, now: datetime | None = None) -> dict | None:
    """Recognize only this application's unattended, expired restart request."""
    try:
        request = _read_json(runtime / "backend-service.restart")
        if (request.get("schema_version") == 1 and request.get("source") == "scheduler"
                and request.get("reason_code") == "fubon_ws_maintenance"
                and (now or datetime.now(timezone.utc)) - _timestamp(request.get("requested_at")) >= timedelta(minutes=3)):
            return request
    except (OSError, ValueError, _NotProven):
        pass
    return None


def _control_markers_clear(runtime: Path, stale_restart: dict | None) -> bool:
    if any((runtime / name).exists() for name in (
        "backend-service-paused.json", "backend-service.stop", "backend-service-breaker.json",
    )):
        return False
    if stale_restart is None:
        return not (runtime / "backend-service.restart").exists()
    return stale_maintenance_request(runtime) == stale_restart


def _lifecycle(runtime, port, launcher, supervisor, birth, stale_restart):
    if not _control_markers_clear(runtime, stale_restart):
        raise _NotProven
    evidence = _read_json(runtime / "backend-service-events.json")
    if evidence.get("version") != 1 or not isinstance(evidence.get("events"), list):
        raise _NotProven
    events = [row for row in evidence["events"]
              if isinstance(row, dict) and row.get("event") in ("started", "exited")]
    if not events or events[-1].get("process_pid") != launcher:
        raise _NotProven
    last = events[-1]
    exited = last["event"] == "exited"
    if exited:
        if (len(events) < 2 or last.get("planned") is not False
                or "exit_code" not in last or last["exit_code"] is not None
                or last.get("reason") not in ("exited", "supervisor_error")):
            raise _NotProven
        started = events[-2]
    else:
        started = last
    if started["event"] != "started" or started.get("process_pid") != launcher:
        raise _NotProven
    stamp = _timestamp(started.get("at"))
    if stale_restart and _timestamp(stale_restart["requested_at"]) < stamp:
        raise _NotProven
    created = WINDOWS_EPOCH + timedelta(microseconds=birth // 10)
    if not timedelta(0) <= stamp - created <= EARLY_LAUNCH:
        raise _NotProven
    if exited and _timestamp(last.get("at")) < stamp:
        raise _NotProven
    state_path = runtime / "backend-service.json"
    if not exited or state_path.exists():
        state = _read_json(state_path)
        state_start = _timestamp(state.get("started_at"))
        if (state.get("schema_version") != 1 or state.get("status") != "running"
                or state.get("service") != "quantvision-backend" or state.get("signature") != "uvicorn main:app"
                or state.get("process_pid") != launcher or state.get("supervisor_pid") != supervisor
                or state.get("port") != port
                or not timedelta(0) <= state_start - created <= EARLY_LAUNCH):
            raise _NotProven
    return stamp


def _expected_argv(argv, port: int) -> bool:
    if not argv:
        return False
    python_path = PROJECT_ROOT / "venv" / "Scripts" / "python.exe"
    return (
        os.path.isabs(argv[0])
        and os.path.normcase(os.path.normpath(argv[0])) == os.path.normcase(str(python_path))
        and argv[1:] == ("-X", "utf8", "-m", "uvicorn", "main:app", "--host", LOOPBACK,
                        "--port", str(port), "--no-use-colors")
    )


def _identify(api, stack, runtime: Path, port: int, probe, *, terminate: bool = False, stale_restart=None):
    listener = _socket_owner(probe, api.tcp_rows())
    handle = stack.enter_context(api.process(listener, terminate=terminate))
    if handle is None or api.stopped(handle):
        raise _NotProven
    listener_birth = api.birth(handle)
    current_sid = api.user_sid()
    if api.user_sid(handle) != current_sid or not _expected_argv(api.argv(handle), port):
        raise _NotProven

    # The native Windows venv redirector is a direct parent. If Python is
    # executing without a redirector, the same recorded PID owns the socket.
    events = _read_json(runtime / "backend-service-events.json").get("events", [])
    last_start = next((event for event in reversed(events)
                       if isinstance(event, dict) and event.get("event") == "started"), {})
    launcher = last_start.get("process_pid")
    if type(launcher) is not int or launcher <= 0:
        raise _NotProven
    launcher_handle = handle
    if launcher != listener:
        if api.parent(handle) != launcher:
            raise _NotProven
        launcher_handle = stack.enter_context(api.process(launcher, terminate=terminate))
        if (launcher_handle is None or api.stopped(launcher_handle)
                or api.user_sid(launcher_handle) != current_sid or not _expected_argv(api.argv(launcher_handle), port)):
            raise _NotProven
    launcher_birth = api.birth(launcher_handle)
    if not 0 <= listener_birth - launcher_birth <= int(EARLY_LAUNCH.total_seconds() * 10_000_000):
        raise _NotProven
    supervisor = api.parent(launcher_handle)
    if supervisor <= 0 or supervisor in (launcher, listener):
        raise _NotProven
    stamp = _lifecycle(runtime, port, launcher, supervisor, launcher_birth, stale_restart)
    with api.process(supervisor) as parent_handle:
        if parent_handle is not None and not api.stopped(parent_handle) and api.birth(parent_handle) <= launcher_birth:
            raise _NotProven

    if (_socket_owner(probe, api.tcp_rows()) != listener or not _is_silent(probe)
            or api.stopped(handle) or api.stopped(launcher_handle)):
        raise _NotProven
    return Orphan(listener, launcher, supervisor, listener_birth, launcher_birth, stamp), handle, launcher_handle


def find_orphan(runtime: Path, port: int, *, stale_restart: dict | None = None) -> Orphan | None:
    """Read-only positive proof. The caller must first confirm HTTP failure."""
    if not ON_WINDOWS:
        return None
    try:
        with _unresponsive_socket(port) as probe, ExitStack() as stack:
            proof, _, _ = _identify(_Windows(), stack, runtime, port, probe, stale_restart=stale_restart)
            return proof
    except (OSError, OverflowError, TypeError, ValueError, _NotProven):
        return None


def reclaim_orphan(runtime: Path, port: int, orphan: Orphan, *, stale_restart: dict | None = None) -> bool:
    """Repeat proof under the caller's exclusive supervisor lock before stopping."""
    if not ON_WINDOWS:
        return False
    try:
        with _unresponsive_socket(port) as probe, ExitStack() as stack:
            api = _Windows()
            proof, listener, launcher = _identify(api, stack, runtime, port, probe, terminate=True,
                                                 stale_restart=stale_restart)
            if (proof != orphan or not _is_silent(probe)
                    or not _control_markers_clear(runtime, stale_restart)):
                return False
            # Handles refer to the original processes even if a PID is reused.
            if not api.terminate(listener) or not api.stopped(listener, 2500):
                return False
            if launcher == listener or api.stopped(launcher, 1000):
                return True
            return api.terminate(launcher) and api.stopped(launcher, 1500)
    except (OSError, OverflowError, TypeError, ValueError, _NotProven):
        return False
