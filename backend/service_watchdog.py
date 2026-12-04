"""One-shot local watchdog for the signed-in user's Windows task."""

import argparse
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from runtime_lock import runtime_lock
from service_orphan import find_orphan, reclaim_orphan, stale_maintenance_request
from service_supervisor import (
    DEPENDENCY_PROBLEMS, PAUSE_FILE, PROJECT_ROOT, SUPERVISOR_LOCK,
    _atomic_json_write, _read_json, find_listening_pid, probe_ready_endpoint,
)

STATE_FILE = "service-watchdog.json"
PORT = 8001
INTERVAL_SECONDS = 60
STALE_AFTER = timedelta(seconds=180)
RECOVERY_WAIT = timedelta(minutes=3)
MESSAGES = {
    "ready": "本機監測正常，後端已就緒。",
    "manual_pause": "已依手動停止指令暫停自動啟動。",
    "planned_restart": "正在進行受控重啟。監測會等待服務恢復。",
    "planned_restart_stalled": "受控重啟標記逾時，請檢查監管程序與近期日誌。",
    "confirming": "偵測到一次異常，下一次檢查將確認狀況。",
    "starting": "已通知既有 Windows 復原工作啟動，正在確認就緒。",
    "supervisor_active": "既有監管程序仍在運行，等待它完成復原。",
    "restart_breaker": "重啟已達保護上限，請檢查後端日誌後手動啟動。",
    "database_unavailable": "MySQL 無法使用，請檢查資料庫服務。",
    "frontend_unavailable": "前端建置檔缺漏，請檢查正式前端檔案。",
    "readiness_slow": "後端仍有回應，但就緒檢查逾時。請檢查資料庫負載或背景工作。",
    "orphan_recovery_unavailable": "已確認舊後端，但 Windows 復原工作或 MySQL 尚未就緒。",
    "orphan_cleanup_failed": "已確認舊後端，但未能安全清理並釋出 8001 埠。",
    "occupied_port": "8001 埠仍由其他或尚未確認的程序使用，請確認程序歸屬。",
    "supervisor_stalled": "監管程序仍在運行，但後端尚未恢復，請查看監管狀態與後端日誌。",
    "recovery_failed": "Windows 自動啟動未完成，請檢查現有復原工作及 MySQL。",
    "probe_failed": "無法取得可靠的本機程序狀態，請檢查 Windows 與服務監管狀態。",
    "task_unavailable": "尚未收到獨立 Windows 監測工作的檢查紀錄。",
    "task_stale": "Windows 監測工作已超過三分鐘未回報，請檢查工作排程器。",
    "application_incidents": "偵測到新的資料或排程異常，請查看系統與資料品質。",
    "application_recovered": "先前的資料與排程異常已確認恢復。",
}


def _time(value):
    try:
        stamp = datetime.fromisoformat(str(value))
        return stamp if stamp.utcoffset() is not None else None
    except ValueError:
        return None


def process_alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True
    # A PID we cannot inspect is treated as active. No process is ever killed
    # by the independent watchdog.
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such PID.
    try:
        return kernel.WaitForSingleObject(handle, 0) != 0  # WAIT_OBJECT_0: process exited.
    finally:
        kernel.CloseHandle(handle)


def _recorded_supervisor_active(runtime, alive):
    value = _read_json(runtime / "backend-service.json").get("supervisor_pid")
    return isinstance(value, int) and value > 0 and alive(value)


def _operator_stopped(runtime):
    if any((runtime / name).exists() for name in (PAUSE_FILE, "backend-service.stop")):
        return True
    # Respect the most recent intentional stop of a pre-upgrade supervisor.
    events = _read_json(runtime / "backend-service-events.json").get("events")
    for event in reversed(events if isinstance(events, list) else []):
        if not isinstance(event, dict):
            continue
        if event.get("event") == "started":
            return False
        if event.get("event") == "exited":
            return event.get("planned") is True and event.get("reason") == "stop"
    return False


def _run_recovery_task(*, inspect=False):
    runner = PROJECT_ROOT / "scripts" / "run-windows-watchdog.ps1"
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(runner), "-InspectRecoveryTask" if inspect else "-Recover"],
            capture_output=True, timeout=12, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        expected = "recovery_task_ready" if inspect else "requested"
        return result.returncode == 0 and json.loads(result.stdout).get("status") == expected
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def _unhealthy_state(runtime, old, now, reason, port_probe, alive, allow_start):
    first = _time(old.get("failure_since")) or now
    attempted = _time(old.get("attempted_at"))
    if (runtime / "backend-service-breaker.json").exists():
        return "action_required", "restart_breaker", first, attempted
    if attempted and old.get("code") == "orphan_cleanup_failed":
        return "action_required", "orphan_cleanup_failed", first, attempted
    if (runtime / "backend-service.restart").exists():
        return "action_required", "planned_restart_stalled", first, attempted
    past_check = _time(old.get("checked_at"))
    if attempted and now - attempted < RECOVERY_WAIT and old.get("code") == "starting":
        return "recovering", "starting", first, attempted
    if attempted:
        return "action_required", "recovery_failed", first, attempted
    if not past_check or now - past_check > STALE_AFTER:
        first = now
    if now - first < timedelta(seconds=INTERVAL_SECONDS - 5):
        return "watching", "confirming", first, None
    if reason in DEPENDENCY_PROBLEMS:
        return "action_required", reason, first, None
    try:
        owner = port_probe(PORT)
        supervised = _recorded_supervisor_active(runtime, alive)
        if allow_start and not supervised:
            with runtime_lock(runtime / SUPERVISOR_LOCK) as supervisor_free:
                supervised = not supervisor_free
    except (OSError, subprocess.SubprocessError):
        return "action_required", "probe_failed", first, None
    if supervised:
        if now - first < RECOVERY_WAIT:
            return "recovering", "supervisor_active", first, None
        return "action_required", "supervisor_stalled", first, None
    if owner is not None:
        return "action_required", "occupied_port", first, None
    if not allow_start:
        return "recovering", "starting", first, None
    return "recovering", "starting", first, now


def _recovery_inhibited(runtime, stale_restart=None):
    restart = runtime / "backend-service.restart"
    blocked_restart = restart.exists() if stale_restart is None else stale_maintenance_request(runtime) != stale_restart
    return _operator_stopped(runtime) or blocked_restart or (runtime / "backend-service-breaker.json").exists()


def _recover_orphan(runtime, path, state, now, *, port_probe, alive, inspect_task, find, reclaim, stale_restart):
    # Protect the ownership check and reclamation from another launcher. The
    # existing recovery task obtains the same lock later, after we release it.
    with runtime_lock(runtime / SUPERVISOR_LOCK) as supervisor_free:
        if not supervisor_free or _recorded_supervisor_active(runtime, alive) or _recovery_inhibited(runtime, stale_restart):
            return
        marker_options = {"stale_restart": stale_restart} if stale_restart else {}
        orphan = find(runtime, PORT, **marker_options)
        if orphan is None:
            return
        if not inspect_task():
            state["code"] = "orphan_recovery_unavailable"
            return
        if _recovery_inhibited(runtime, stale_restart):
            return
        # Reserve the single attempt before making any change to the process.
        state.update(status="recovering", code="starting", attempted_at=now.isoformat())
        _atomic_json_write(path, state)
        try:
            if reclaim(runtime, PORT, orphan, **marker_options):
                state["last_reclaimed_at"] = now.isoformat()
                if port_probe(PORT) is None and not _recovery_inhibited(runtime, stale_restart):
                    if stale_restart:
                        (runtime / "backend-service.restart").replace(runtime / "backend-service-last-stale-restart.json")
                    return
        except (OSError, subprocess.SubprocessError):
            pass
        state.update(status="action_required", code="orphan_cleanup_failed")


def _application_notice(runtime, old, now):
    from operational_incidents import read_incidents

    known = set(old.get("application_notice_ids") or [])
    incident_state = read_incidents(runtime / "operational-incidents.json", now=now)
    if incident_state["status"] != "monitoring":
        return sorted(known), None
    active = {item["id"]: item for item in incident_state["active"] if isinstance(item.get("id"), str)}
    added = active.keys() - known
    if added:
        manual = any(active[identity].get("action") != "automatic" for identity in added)
        code = "application_incidents"
        kind = "action_required" if manual else "incident"
        return sorted(active), {"kind": kind, "code": code, "message": MESSAGES[code]}
    if known and not active:
        confirmed = {item["id"] for item in incident_state["recent"] if item.get("recovered_at")}
        if known <= confirmed:
            code = "application_recovered"
            return [], {"kind": "recovered", "code": code, "message": MESSAGES[code]}
    return sorted(active), None


def check_once(runtime, *, now=None, plan_only=False, probe=probe_ready_endpoint,
               port_probe=find_listening_pid, alive=process_alive, launch=_run_recovery_task,
               inspect_task=None, find=find_orphan, reclaim=reclaim_orphan):
    now = now or datetime.now(timezone.utc)
    path = runtime / STATE_FILE
    old = _read_json(path)
    ready, reason = probe("127.0.0.1", PORT, 3)
    planned_at = _time(_read_json(runtime / "backend-service.restart").get("requested_at"))
    failure_since = attempted_at = None
    if (runtime / PAUSE_FILE).exists() or (not ready and _operator_stopped(runtime)):
        status, code = "paused", "manual_pause"
    elif ready:
        status, code = "healthy", "ready"
    elif planned_at and timedelta(0) <= now - planned_at < RECOVERY_WAIT and not (runtime / "backend-service-breaker.json").exists():
        status, code = "watching", "planned_restart"
    else:
        status, code, failure_since, attempted_at = _unhealthy_state(
            runtime, old, now, reason, port_probe, alive, not plan_only,
        )
    state = {
        "status": status, "code": code, "checked_at": now.isoformat(),
        "failure_since": failure_since.isoformat() if failure_since else None,
        "attempted_at": attempted_at.isoformat() if attempted_at else None,
        "failed_probe_reason": None if ready else reason,
        "last_reclaimed_at": old.get("last_reclaimed_at"),
        "last_detected_at": old.get("last_detected_at"),
        "last_recovered_at": old.get("last_recovered_at"),
        "application_notice_ids": old.get("application_notice_ids") or [],
    }
    if plan_only:
        return {**state, "message": MESSAGES[code], "notice": None}
    previous_check = _time(old.get("checked_at"))
    stale_restart = stale_maintenance_request(runtime, now) if code == "planned_restart_stalled" else None
    if ((code == "occupied_port" or stale_restart is not None) and not state["attempted_at"]
            and reason == old.get("failed_probe_reason") == "connection_error" and previous_check
            and timedelta(seconds=INTERVAL_SECONDS - 5) <= now - previous_check <= STALE_AFTER):
        _recover_orphan(runtime, path, state, now, port_probe=port_probe, alive=alive,
                        inspect_task=inspect_task or (lambda: _run_recovery_task(inspect=True)),
                        find=find, reclaim=reclaim, stale_restart=stale_restart)
    if (state["code"] == "starting" and _time(state["attempted_at"]) == now
            and _time(old.get("attempted_at")) != now):
        # Persist a reservation first. Repeated checks must never relaunch
        # when the prior request had an uncertain result.
        _atomic_json_write(path, state)
        if _recovery_inhibited(runtime) or not launch():
            state.update(status="action_required", code="recovery_failed")
    status, code = state["status"], state["code"]
    notice = None
    previous_open = old.get("status") in ("recovering", "action_required")
    if status in ("recovering", "action_required"):
        if not previous_open:
            state["last_detected_at"] = failure_since.isoformat()
            notice = "incident" if status == "recovering" else "action_required"
        elif status == "action_required" and (old.get("status") != status or old.get("code") != code):
            notice = "action_required"
    elif status == "healthy" and previous_open:
        state["last_recovered_at"] = now.isoformat()
        notice = "recovered"
    event = {"kind": notice, "code": code, "message": MESSAGES[code]} if notice else None
    if not event and status == "healthy":
        state["application_notice_ids"], event = _application_notice(runtime, old, now)
    _atomic_json_write(path, state)
    return {**state, "message": MESSAGES[code], "notice": event}


def watchdog_status(runtime, now=None):
    saved = _read_json(runtime / STATE_FILE)
    now = now or datetime.now(timezone.utc)
    checked = _time(saved.get("checked_at"))
    if not checked:
        code, status = "task_unavailable", "unconfigured"
    elif now - checked > STALE_AFTER or checked - now > timedelta(seconds=30):
        code, status = "task_stale", "unavailable"
    else:
        code = saved.get("code")
        status = saved.get("status")
        if code not in MESSAGES or status not in ("healthy", "watching", "recovering", "action_required", "paused"):
            code, status = "task_stale", "unavailable"
    return {
        "status": status, "code": code, "message": MESSAGES[code],
        "checked_at": checked.isoformat() if checked else None,
        "last_reclaimed_at": saved.get("last_reclaimed_at"),
        "last_detected_at": saved.get("last_detected_at"),
        "last_recovered_at": saved.get("last_recovered_at"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--check", action="store_true")
    options.add_argument("--plan-only", action="store_true")
    args = parser.parse_args()
    runtime = PROJECT_ROOT / ".runtime"
    if args.plan_only:
        print(json.dumps(check_once(runtime, plan_only=True), ensure_ascii=False))
        return 0
    with runtime_lock(runtime / "service-watchdog.lock") as acquired:
        if not acquired:
            print(json.dumps({**watchdog_status(runtime), "notice": None}, ensure_ascii=False))
            return 0
        print(json.dumps(check_once(runtime), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
