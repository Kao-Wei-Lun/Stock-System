"""Bounded post-close capacity evidence, never a claim of contractual quotas."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from collections import Counter, deque
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fubon_history_pool import HISTORY_PROBE_PHASE
from history_diagnostics import sanitize_event

TZ = ZoneInfo("Asia/Taipei")


def summarize(events, *, started, elapsed, accounts):
    events = [e for e in events if e.get('event_kind','request_completed') == 'request_completed' and e["phase"] == "accelerated"
              and started <= e["started"] < started + elapsed]
    successes = [e for e in events if e["outcome"] == "success"]
    counts = Counter(e["account_id"] for e in successes)
    windows = [sum(started + offset <= e["started"] < started + offset + 60 for e in successes)
               for offset in (0, 60)]
    latencies = sorted(e["elapsed_seconds"] for e in events)
    return {
        "requests": len(events), "successes": len(successes),
        "failures": len(events)-len(successes),
        "successful_requests_per_60s": windows,
        "per_account_successes": {str(key): counts[key] for key in accounts},
        "p95_latency_seconds": latencies[min(len(latencies)-1, int(len(latencies)*0.95))] if latencies else None,
        "elapsed_seconds": round(elapsed, 2),
        # Two complete windows and all configured identities, not a short burst.
        "load_passed": elapsed >= 120 and all(n > 60 for n in windows)
                       and len(events) == len(successes) and all(counts[key] >= 2 for key in accounts),
    }


def validate_probe_payload(payload, symbol, start, end):
    if not isinstance(payload, dict) or payload.get("symbol") != symbol:
        raise ValueError("invalid_symbol")
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        raise ValueError("missing_history")
    for row in rows:
        day = str(row.get("date", ""))[:10]
        values = [float(row[k]) for k in ("open", "high", "low", "close", "volume")]
        o, h, l, c, v = values
        if (not start <= day <= end or not all(math.isfinite(v) for v in values)
                or not 0 < l <= min(o, c) <= max(o, c) <= h or v < 0):
            raise ValueError("invalid_history")


class HistoryQuotaMonitor:
    def __init__(self, pool, root):
        self.pool = pool
        self.budget = pool.budget
        self.root = Path(root)
        self.events = deque(maxlen=5000)
        self.totals = Counter()
        self.results = []
        self.last_failure = ""
        self.storage_error = False
        self.task = None
        self.phase = "idle"
        self.approved_signature = None
        self._leased_signature = None
        self._load()
        self.budget.observer = self.record
        self.budget.acceleration_guard = lambda: self._leased_signature is not None and self._signature() == self._leased_signature

    def _load(self):
        try:
            path = self.root / "state.json"
            if path.exists():
                if path.stat().st_size > 1024*1024:
                    raise ValueError("oversized_state")
                data = json.loads(path.read_text(encoding="utf-8"))
                self.results = data["results"][-30:]
                self.last_failure = data.get("last_failure", "")
                if self.last_failure:
                    remaining = 60 - (datetime.now(TZ) - datetime.fromisoformat(self.last_failure)).total_seconds()
                    self.budget._cooldown_until = time.monotonic() + max(0, min(60, remaining))
        except (OSError, ValueError, KeyError, TypeError):
            self.storage_error = True

    def _save(self):
        from flow_storage import check_storage
        check_storage(self.root.parent, scope='telemetry')
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.root / "state.tmp"
        temporary.write_text(json.dumps({"results": self.results[-30:], "last_failure": self.last_failure},
                                        ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.root / "state.json")

    def _signature(self):
        managers = self.pool._connected()
        identities = [(key, getattr(manager, "history_key_fingerprint", None)) for key, manager in managers.items()]
        if len(identities) < 2 or any(not value for _, value in identities):
            return None
        # Duplicate registrations of one Key do not count as independent keys.
        if len({value for _, value in identities}) != len(identities):
            return None
        return hashlib.sha256(json.dumps(identities).encode()).hexdigest()

    def record(self, event):
        row = {**sanitize_event(event), "at": datetime.now(TZ).isoformat()}
        self.events.append(row)
        if row['event_kind'] == 'request_completed':
            self.totals[(row.get("account_id"), "requests")] += 1
            self.totals[(row.get("account_id"), row["outcome"])] += 1
            self.totals[(row.get("account_id"), 'category:'+row['error_category'])] += 1
        else:
            self.totals[(row.get("account_id"), row['event_kind'])] += 1
        if row["outcome"] != "success":
            self.last_failure = row["at"]
            self.approved_signature = None
            self.budget.reset()
        try:
            from flow_storage import check_storage
            check_storage(self.root.parent, scope='telemetry')
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / (row["at"][:10] + ".jsonl")
            if path.exists() and path.stat().st_size > 20*1024*1024:
                raise OSError("telemetry_capacity")
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            if row["outcome"] != "success":
                self._save()
        except OSError:
            self.storage_error = True
            self.budget.reset()

    def _passing_days(self, signature):
        return sorted({r["date"] for r in self.results if signature and r.get("signature") == signature
                       and r.get("status") == "load_passed" and r["completed_at"] > self.last_failure})

    def _observed_limit(self, signature):
        return any(r.get("signature") == signature and r.get("rate_limit_observed",
                   r.get("status") == "stopped" and r.get("rate_limit_count", 0) > 0)
                   for r in self.results)

    def status(self):
        signature = self._signature()
        if self.approved_signature and signature != self.approved_signature:
            self.budget.reset()
            self.approved_signature = None
        recent = [e for e in self.events if e['event_kind']=='request_completed' and e["started"] >= time.monotonic()-60]
        return {"running": bool(self.task and not self.task.done()), "phase": self.phase,
                "factor": self.budget.factor, "storage_error": self.storage_error,
                "last_failure_at": self.last_failure or None,
                "passing_dates": self._passing_days(signature), "required_passing_dates": 3,
                "accounts": [{"account_id": key,
                              "requests_since_start": self.totals[(key, "requests")],
                              "successes_since_start": self.totals[(key, "success")],
                              "rate_limits_since_start": self.totals[(key, "rate_limited")],
                              "errors_since_start": self.totals[(key, "error")],
                              "caller_cancellations_since_start": self.totals[(key, "caller_cancelled")],
                              "queue_cancellations_since_start": self.totals[(key, "queue_cancelled")],
                              "error_categories": {category.split(':',1)[1]:count for (account,category),count in self.totals.items()
                                                   if account==key and category.startswith('category:') and category!='category:none' and count},
                              "requests_last_60s": sum(e.get("account_id") == key for e in recent)}
                             for key in self.pool._connected()],
                "latest": self.results[-1] if self.results else None,
                "quota_independence": "not_supported_by_test" if self._observed_limit(signature) else "unconfirmed",
                "aggregate_limit_observed": self._observed_limit(signature),
                "diagnostics_version": "history-download-diagnostics-v2",
                "request_activity": self.budget.activity(),
                "recent_failures": [e for e in self.events if e['outcome']!='success'][-20:],
                "automatic_maximum_factor": 2}

    def start(self):
        now = datetime.now(TZ)
        if self.task and not self.task.done():
            raise ValueError("experiment_already_running")
        if now.weekday() >= 5 or now.hour < 14 or now.hour >= 23:
            raise ValueError("experiment_requires_weekday_after_close")
        if not self._signature() or self.budget.cooldown_seconds or self.storage_error:
            raise ValueError("accounts_cooldown_or_telemetry_not_ready")
        if self._observed_limit(self._signature()):
            raise ValueError("shared_limit_already_observed_for_current_keys")
        if self.last_failure and (now - datetime.fromisoformat(self.last_failure)).total_seconds() < 86400:
            raise ValueError("failure_observation_requires_24_hours")
        if any(r.get("date") == now.date().isoformat() for r in self.results):
            raise ValueError("at_most_one_experiment_per_day")
        self.budget.reset()
        self.task = asyncio.create_task(self._run(), name="history-quota-experiment")
        return {"started": True, "maximum_seconds": 210, "tested_factor": 2}

    async def _run(self):
        now = datetime.now(TZ)
        signature = self._signature()
        accounts = sorted(self.pool._connected())
        result = {"date": now.date().isoformat(), "started_at": now.isoformat(),
                  "signature": signature, "account_count": len(accounts), "status": "inconclusive"}
        before = self.last_failure
        initial_rate_limits = self.budget.rate_limit_count
        accelerated_start = None
        collected = []
        try:
            async with asyncio.timeout(210):
                for phase, duration in (("baseline", 30), ("accelerated", 120)):
                    self.phase = phase
                    token = HISTORY_PROBE_PHASE.set(phase)
                    try:
                        if phase == "accelerated":
                            self._leased_signature = signature
                            self.budget.accelerate(accounts, seconds=125)
                        started = time.monotonic()
                        if phase == "accelerated":
                            accelerated_start = started
                        number = 0
                        while time.monotonic() - started < duration:
                            if self._signature() != signature or self.storage_error or self.last_failure != before:
                                raise RuntimeError("environment_changed")
                            if phase == "accelerated" and self.budget.factor != 2:
                                raise RuntimeError("acceleration_reverted")
                            symbol = ("2330", "2317", "2454", "2308", "2303")[number % 5]
                            start, end = (now.date()-timedelta(days=10)).isoformat(), (now.date()-timedelta(days=1)).isoformat()
                            payload = await asyncio.wait_for(self.pool.fetch_stock_historical_candles(
                                symbol, from_date=start, to_date=end, timeframe="D", adjusted=True, sort="asc"), 10)
                            validate_probe_payload(payload, symbol, start, end)
                            number += 1
                        if phase == "baseline":
                            result["baseline"] = {"requests": number, "elapsed_seconds": round(time.monotonic()-started, 2)}
                    finally:
                        HISTORY_PROBE_PHASE.reset(token)
                collected = list(self.events)
                result["accelerated"] = summarize(collected, started=accelerated_start,
                    elapsed=time.monotonic()-accelerated_start, accounts=accounts)
                if self.last_failure == before and self._signature() == signature and result["accelerated"]["load_passed"]:
                    result["status"] = "load_passed"
        except asyncio.CancelledError:
            result["status"] = "cancelled"
            raise
        except Exception as exc:
            result["status"] = "stopped"
            result["reason"] = type(exc).__name__  # never persist raw SDK errors
            self.last_failure = datetime.now(TZ).isoformat()
        finally:
            self.budget.reset()
            self.phase = "idle"
            result["completed_at"] = datetime.now(TZ).isoformat()
            if accelerated_start is not None and "accelerated" not in result:
                result["accelerated"] = summarize(list(self.events), started=accelerated_start,
                    elapsed=time.monotonic()-accelerated_start, accounts=accounts)
            # Include sanitized per-request evidence for aborted trials as well.
            result["rate_limit_count"] = self.budget.rate_limit_count
            result["rate_limit_observed"] = self.budget.rate_limit_count > initial_rate_limits
            self.results.append(result)
            self.results = self.results[-30:]
            try:
                self._save()
            except OSError:
                self.storage_error = True

    def promote(self):
        signature = self._signature()
        if self.status()["running"] or self.storage_error or self._observed_limit(signature) or len(self._passing_days(signature)) < 3:
            raise ValueError("three_distinct_passing_dates_required")
        # A renewable daily observation lease, never permanent inferred entitlement.
        self._leased_signature = signature
        self.budget.accelerate(self.pool._connected(), seconds=86400)
        self.approved_signature = signature
        return self.status()

    async def shutdown(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.budget.reset()
