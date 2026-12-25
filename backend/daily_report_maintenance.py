"""Supervise the local Codex report without depending on the desktop process."""
from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import httpx

from report_delivery_state import ReportBusy, confirmed_not_sent, content_hash, delivery_record, report_run_guard
from runtime_lock import runtime_lock
from tw_trading_calendar import calendar

TAIPEI = ZoneInfo("Asia/Taipei")
PRIMARY = time(19, 30)
TAKEOVER = time(19, 50)
DEADLINE = time(22, 45)
RECHECK = timedelta(minutes=5)
MAX_FAILURES = 3


def _now():
    return datetime.now(TAIPEI)


def _save(path, state):
    # Save a launch before starting the child so a service recycle cannot
    # accidentally clear retry limits. Never persist recipients or CLI output.
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf8", delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(state, stream, ensure_ascii=False)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class DailyReportMaintenance:
    def __init__(self, root: Path, *, port=8001, clock=_now):
        self.root = root
        self.log = root / "log"
        self.claims = self.log / "report_deliveries"
        self.state_dir = self.log / "report_maintenance"
        self.base = f"http://127.0.0.1:{port}"
        self.clock = clock

    async def _ready(self):
        try:
            async with httpx.AsyncClient(base_url=self.base, timeout=5, trust_env=False) as client:
                ready = (await client.get("/api/ready")).raise_for_status().json()
                jobs = (await client.get("/api/scheduler/health")).raise_for_status().json()
            return (ready.get("ready") is True and ready.get("degraded") is False
                    and jobs.get("running") is True and jobs.get("active_count", 0) > 0
                    and not jobs.get("failed_count") and not jobs.get("unexpected_stopped_count"))
        except (httpx.HTTPError, ValueError, AttributeError, TypeError):
            return False

    async def _launch(self, day):
        # Use the backend's venv. A separate process keeps report generation,
        # env overrides and slow HTTP calls out of the serving event loop.
        env = dict(os.environ, DAILY_REPORT_AI_ANALYSIS_ENABLED="false", PYTHONUTF8="1",
                   DAILY_REPORT_BACKEND_EMAIL_URL=self.base + "/api/reports/daily-tw/email")
        args = [sys.executable, "-X", "utf8", "-u", str(self.root / "scripts" / "send_daily_tw_report_email.py"),
                "--base", self.base, "--date", day, "--scheduled-fallback", "--send-mode", "backend"]
        proc = subprocess.Popen(args, cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            async with asyncio.timeout(12 * 60):
                while proc.poll() is None:
                    await asyncio.sleep(1)
                return proc.returncode
        finally:
            if proc.poll() is None:
                proc.kill()
                await asyncio.to_thread(proc.wait, timeout=10)

    def _delivery(self, day, claim):
        """A zero exit, a preview or an EML alone is never proof of sending."""
        if claim["status"] != "sent":
            return claim["status"], "none"
        stem = self.log / f"ai_daily_tw_report_{day}"
        try:
            md = stem.with_suffix(".md").read_text(encoding="utf8")
            html = stem.with_suffix(".html").read_text(encoding="utf8")
            if (claim.get("markdown_sha256") != content_hash(md)
                    or claim.get("html_sha256") != content_hash(html)
                    or not stem.with_suffix(".eml").stat().st_size):
                return "incomplete", "none"
        except (OSError, ValueError):
            return "incomplete", "none"
        return "sent", "backend" if "後端備援" in md else "primary"

    async def tick(self):
        now = self.clock().astimezone(TAIPEI)
        day = now.date().isoformat()
        info = dict(date=day, attempts=0, source="none", alert=False)
        if now.time() < PRIMARY:
            return dict(info, status="idle")
        session = calendar.session(day)
        if session["status"] == "closed":
            return dict(info, status="skipped_market_closed")
        if session["status"] != "open":
            return dict(info, status="configuration_error", reason="calendar_unknown", alert=True)
        recipients = [s.strip() for s in os.getenv("DAILY_REPORT_EMAIL_TO", "").replace(";", ",").split(",")
                      if s.strip()]
        if not recipients or any("@" not in s or "\n" in s or "\r" in s for s in recipients):
            return dict(info, status="configuration_error", reason="recipients_invalid", alert=True)
        # This separate lock coordinates backend workers, not the primary CLI.
        with runtime_lock(self.state_dir / "monitor.lock") as acquired:
            if not acquired:
                return dict(info, status="busy", reason="monitor_busy")
            return await self._check(day, now, recipients, info)

    async def _check(self, day, now, recipients, initial):
        path = self.state_dir / f"{day}.json"
        try:
            previous = json.loads(path.read_text(encoding="utf8"))
            if (not isinstance(previous, dict) or previous.get("date") != day
                    or any(type(previous.get(k)) is not int or previous[k] < 0 for k in ("attempts", "failures"))):
                raise ValueError
            retry_at = datetime.fromisoformat(previous["next_attempt_at"]) if previous.get("next_attempt_at") else None
            if retry_at is not None and retry_at.tzinfo is None:
                raise ValueError
        except FileNotFoundError:
            previous, retry_at = {}, None
        except (ValueError, TypeError):
            return dict(initial, status="configuration_error", reason="invalid_state", alert=True)

        state = dict(initial, attempts=previous.get("attempts", 0), failures=previous.get("failures", 0))

        def finish(status, reason="", *, retry=None, alert=False, source="none"):
            payload = dict(state, status=status, reason=reason, source=source, alert=alert,
                           next_attempt_at=retry.isoformat() if retry else None)
            if status == "sent":
                payload["last_success_at"] = previous.get("last_success_at") or self.clock().isoformat()
            if payload != previous:
                _save(path, payload)
            return payload

        def verify():
            claim = delivery_record(self.claims, day, recipients)
            status, source = self._delivery(day, claim)
            if status == "sent":
                return finish("sent", source=source)
            if status == "incomplete":
                return finish("failed", "sent_archive_mismatch", alert=True)
            if status == "unknown":
                if claim.get("pending_id"):
                    state["pending_id"] = claim["pending_id"]
                return finish("unknown_delivery", "delivery_unconfirmed", alert=True)
            return None

        def inspect():
            try:
                # Hold the lock only while inspecting files, never while the
                # child itself has to acquire it to generate the report.
                with report_run_guard(self.claims, day):
                    return verify()
            except ReportBusy:
                # A busy writer cannot clear a prior delivery or retry limit.
                return dict(state, status="busy", reason="report_in_progress",
                            alert=now.time() >= DEADLINE or previous.get("alert") is True)

        done = await asyncio.to_thread(inspect)
        if done:
            return done
        if previous.get("status") == "unknown_delivery":
            # HTTP can time out while the API is still trying to connect to
            # SMTP. Only the exact claim archived by the API proves no handoff.
            if not confirmed_not_sent(self.claims, day, recipients, previous.get("pending_id")):
                return finish("unknown_delivery", "ledger_missing", alert=True)
            if now.time() < DEADLINE and state["failures"] < MAX_FAILURES:
                return finish("retrying", "smtp_not_sent", retry=now + RECHECK, alert=state["failures"] >= 2)
        if previous.get("status") == "sent" or previous.get("reason") == "sent_archive_mismatch":
            return finish("unknown_delivery", "ledger_missing", alert=True)
        if now.time() >= DEADLINE:
            return finish("missed", "deadline", alert=True)
        if state["failures"] >= MAX_FAILURES:
            return finish("failed", "retry_limit", alert=True)
        if retry_at and now < retry_at:
            return previous

        takeover = datetime.combine(now.date(), TAKEOVER, TAIPEI)
        snapshot = self.log / f"report_snapshot_{day}.json"
        if not state["attempts"] and snapshot.is_file():
            # The CLI releases its lock while Codex reads the frozen facts.
            frozen = datetime.fromtimestamp(snapshot.stat().st_mtime, TAIPEI)
            if frozen.date() == now.date() and frozen <= now:
                takeover = max(takeover, frozen + timedelta(minutes=10))
        if now < takeover:
            return finish("waiting_primary", "primary_grace", retry=takeover)

        if not await self._ready():
            return finish("retrying", "backend_not_ready", alert=True, retry=now + RECHECK)
        current = self.clock().astimezone(TAIPEI)
        if current.date() != now.date() or current.time() >= DEADLINE:
            return finish("missed", "deadline", alert=True)

        state["attempts"] += 1
        # Reserve a failure before launch so a crash/restart consumes one
        # attempt. Release it on a normal data wait or concurrent primary.
        state["failures"] += 1
        finish("retrying", "worker_started", retry=current + RECHECK, source="backend")
        try:
            code = await self._launch(day)
        except TimeoutError:
            code = -1
        except OSError:
            code = -2
        # Always reconcile after timeout, process failure, or a lost HTTP acknowledgement.
        if code in (0, 2, 75):
            state["failures"] -= 1
        if code == 75:
            return finish("busy", "report_in_progress")
        done = await asyncio.to_thread(inspect)
        if done:
            return done
        if code in (0, 3):
            return finish("unknown_delivery", "delivery_unconfirmed", alert=True)
        retry = self.clock().astimezone(TAIPEI) + RECHECK
        if code == 2:
            return finish("waiting_data", "data_not_ready", retry=retry, alert=state["attempts"] >= 3)
        if state["failures"] >= MAX_FAILURES:
            return finish("failed", "retry_limit", alert=True)
        reason = {-1: "worker_timeout", -2: "worker_unavailable"}.get(code, "worker_failed")
        return finish("retrying", reason, retry=retry, alert=state["failures"] >= 2)
