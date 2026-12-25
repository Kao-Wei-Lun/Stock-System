"""Track verified operational incidents without starting provider or trading work."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from data_runtime_health import feed_checks


_SOURCE_NAME = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_DELIVERY_KEY = re.compile(r"^[0-9a-f]{64}$")
_MAX_HISTORY = 40
_MAX_PENDING = 80
_QUOTE_PERSISTENCE_SOURCE = "data:quote-persistence"
_EPISODE_FIELDS = ("id", "title", "message", "first_seen_at", "last_seen_at", "action", "action_detail", "level", "recovered_at")
_JOB_LABELS = {
    "opportunity-market": "市場快照收集",
    "opportunity-minutes": "分鐘行情收集",
    "stock-minute-archive": "分鐘行情封存",
    "stock-calendar-maintenance": "交易日曆維護",
    "flow-archive-maintenance": "行情封存維護",
    "realtime-polling": "即時報價備援輪詢",
    "paper-bot-ledger-and-expiry": "模擬交易存檔",
    "afterhours-report-preparation": "盤後報告資料準備",
    "report-data-repair": "盤後報告資料補齊",
    "daily-stock-report": "每日盤後報告寄送",
    "mysql-auto-backup": "MySQL 自動備份",
    "market-and-research-backups": "市場與研究備份",
}


@dataclass(frozen=True)
class Observation:
    source: str
    observed_at: datetime
    unhealthy: bool
    title: str
    message: str
    action_detail: str
    action: str = "manual"
    level: str = "warning"
    confirm_after: int = 2
    recover_after: int = 2
    defer_to_pending_ledger: str | None = None


def _stamp(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _daily_report_observation(job: dict, recorded_at: datetime) -> Observation | None:
    output = job.get("details", {}).get("output", {})
    status = output.get("status")
    # A skipped check, the next trading day, or a successful loop iteration
    # cannot resolve a missed report. Require a confirmed send for that date.
    failed = output.get("alert") is True or bool(job.get("consecutive_failures"))
    if not failed and status != "sent":
        return None
    day = output.get("date") or recorded_at.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()
    retrying = status in {"retrying", "waiting_data", "busy", "waiting_primary"}
    if status == "unknown_delivery":
        message = "日報寄送結果尚未確認，已停止自動重寄。"
        detail = "請核對寄送防重紀錄與 SMTP 收件結果，避免重複寄信。"
    elif retrying:
        message = "日報尚未完成，系統將依排程再次檢查。"
        detail = "請查看日 K、官方籌碼完整度及下次重試時間。"
    elif status == "configuration_error":
        message = "日報自動寄送設定異常。"
        detail = "請核對報告收件範圍、寄送設定與後端排程狀態。"
    elif status in {"failed", "missed"}:
        message = "日報未在排程內完成。"
        detail = "請核對資料就緒、報告檔案與寄送紀錄，勿直接重寄。"
    else:
        message = "日報排程檢查發生異常。"
        detail = "請查看後端日報排程狀態及日誌，核對報告是否成功寄送。"
    return Observation(
        f"job:daily-stock-report:{day}", recorded_at, failed, f"每日盤後報告異常 · {day}",
        message, detail, action="automatic" if retrying else "manual",
        level="warning" if retrying else "error", confirm_after=1, recover_after=1,
        defer_to_pending_ledger=day if status == "unknown_delivery" else None,
    )


def _job_observations(summary: dict, now: datetime):
    tasks = {}
    for task in summary.get("tasks", []):
        name = task.get("name", "")
        if not isinstance(name, str) or not _SOURCE_NAME.fullmatch(name):
            continue
        tasks[name] = task
        state = task.get("state")
        if task.get("persistent") is not True or state not in {"running", "retrying", "failed", "completed", "cancelled"}:
            continue
        retrying = state == "retrying"
        yield Observation(f"task:{name}", now, state != "running",
                          f"背景任務停止 · {_JOB_LABELS.get(name, name)}",
                          "持續執行的任務已停止，可能影響後續收集或運算。",
                          "報價備援輪詢將於退避後重新執行，最多 30 分鐘內嘗試兩次。" if retrying else
                          "到系統設定查閱排程名稱與停止時間，再核對後端和排程日誌。",
                          action="automatic" if retrying else "manual",
                          level="warning" if retrying else "error", confirm_after=1)

    jobs = summary.get("jobs", {})
    for name, job in jobs.items():
        if not isinstance(name, str) or not _SOURCE_NAME.fullmatch(name):
            continue
        failed = int(job.get("consecutive_failures") or 0)
        recorded_at = _stamp(job.get("last_failure_at" if failed else "last_success_at"))
        if not recorded_at or recorded_at > now:
            continue
        if name == "daily-stock-report":
            observation = _daily_report_observation(job, recorded_at)
            if observation is not None:
                yield observation
            continue
        if failed == 1 and name != "mysql-auto-backup":
            continue
        details = job.get("details", {})
        if not failed and details.get("output", {}).get("status") in {"waiting", "idle", "disabled", "skipped"}:
            continue
        if not failed and name in {"opportunity-market", "opportunity-minutes"}:
            section = "market" if name == "opportunity-market" else "minutes"
            observed_data = _stamp(details.get(section, {}).get("as_of"))
            previous_failure = _stamp(job.get("last_failure_at"))
            if not observed_data or previous_failure and observed_data <= previous_failure:
                continue
        running = tasks.get(name, {}).get("state") == "running"
        yield Observation(f"job:{name}", recorded_at, bool(failed),
                          f"背景工作失敗 · {_JOB_LABELS.get(name, name)}",
                          "已有執行失敗紀錄，最新一次成功時間及排程明細可在系統設定查看。",
                          "既有任務仍在運作，會依原排程及限速再處理。" if running else
                          "到系統設定查閱工作狀態和日誌，確認是否需人工處理。",
                          action="automatic" if running else "manual", confirm_after=1, recover_after=1)

    # These observations belong to the data attempts themselves. A new poll
    # or a closed-market skip must not replay old failures or imply recovery.
    sources = (
        ("opportunity-market", "market", "source_errors", bool, "市場快照來源失敗",
         "有行情來源或有效名冊未能完成收集，部分分析可能缺少資料。"),
        ("opportunity-market", "flow_analysis", "status", lambda value: value == "failed", "行情區間分析失敗",
         "有原始快照未能完成後續分析，請查看涵蓋率和封存狀態。"),
        ("opportunity-minutes", "minutes", "failures", bool, "分鐘行情收集失敗",
         "實際分鐘行情或來源驗證有失敗，行情資料可能有缺口。"),
    )
    for name, part, field, unhealthy, title, message in sources:
        details = jobs.get(name, {}).get("details", {}).get(part, {})
        recorded_at = _stamp(details.get("completed_at") or details.get("as_of"))
        if not recorded_at or recorded_at > now or field not in details:
            continue
        if part == "flow_analysis" and details.get(field) not in {"failed", "available"}:
            continue
        if part == "minutes" and not details.get("requested"):
            continue
        running = tasks.get(name, {}).get("state") == "running"
        yield Observation(f"data:{part}", recorded_at, unhealthy(details[field]), title, message,
                          "收集或分析會依既有盤中排程再次執行。" if running else "請核對排程與行情來源狀態。",
                          action="automatic" if running else "manual")

    for key, item in feed_checks(summary, now).items():
        title = {'market_snapshot': '市場快照驗證異常', 'market_intervals': '成交額區間資料不足',
                 'buy_sell_pressure': '買賣力道資料異常'}[key]
        yield Observation(f"data:{key}", _stamp(item['as_of']), item['status'] == 'warning',
                          title, item['label'], '請查看系統設定與市場資料涵蓋率。')

    paper = jobs.get("paper-bot-ledger-and-expiry", {})
    persisted = paper.get("details", {}).get("output", {}).get("persistence_failures")
    completed_at = _stamp(paper.get("last_success_at"))
    if isinstance(persisted, int) and completed_at and completed_at <= now:
        running = tasks.get("paper-bot-ledger-and-expiry", {}).get("state") == "running"
        yield Observation("data:paper-ledger", completed_at, persisted > 0, "模擬交易存檔失敗",
                          "模擬帳戶有持久化失敗紀錄，請查看工作和 Bot 狀態。",
                          "系統會依既有排程再保存。" if running else "請核對排程與模擬帳戶存檔狀態。",
                          action="automatic" if running else "manual")

    calendar_job = jobs.get("stock-calendar-maintenance", {})
    calendar_status = calendar_job.get("details", {}).get("output", {}).get("status")
    checked = _stamp(calendar_job.get("last_success_at"))
    if calendar_status in {"available", "review_required"} and checked and checked <= now:
        yield Observation("data:calendar-review", checked, calendar_status == "review_required",
                          "交易日曆需要核對", "證交所公告仍有待確認項目，系統暫不以日曆進行需要確認的作業。",
                          "到系統設定開啟交易日曆維護，核對公告與影響日期。",
                          confirm_after=1, recover_after=1)


def _quality_observations(quality: dict, now: datetime):
    components = quality.get("components", {})
    measured = _stamp(quality.get("generated_at"))
    if measured and measured <= now:
        # Count distinct inspections, never repeated reads of the cached UI.
        for key, title, message, action in (
            ("backups", "資料庫備份需要注意", "最新備份逾期或驗證未通過。", "請查看備份時間、檔案與自動備份工作結果。"),
            ("paper_bots", "模擬 Bot 狀態異常", "模擬 Bot 發生錯誤或無法查詢狀態。", "請在模擬交易頁核對錯誤與續接狀態。"),
        ):
            status = components.get(key, {}).get("status")
            if status in {"healthy", "warning", "error"}:
                yield Observation(f"quality:{key}", measured, status != "healthy", title, message, action)

        recorder = components.get("futures_recorder", {})
        open_records = [row for row in recorder.get("persisted_records", []) if row.get("market_is_open")]
        if open_records:
            # Trading after midnight belongs to the previous evening. Suppress
            # off-session alerts and never use market closure to clear a gap.
            from tw_trading_calendar import calendar
            local = measured.astimezone(ZoneInfo("Asia/Taipei"))
            session_day = local.date() - timedelta(days=int(local.time() <= time(5)))
            if calendar.session(session_day)["status"] == "open":
                stale = any(row.get("is_stale") for row in open_records)
                yield Observation("quality:futures-bars", measured, stale, "期貨分鐘線寫入落後",
                                  "交易時段內有期貨合約的最新分鐘線過期或缺少。",
                                  "系統會定期補抓，請核對最新寫入時間與訂閱狀態。", action="automatic")

    database = components.get("database", {})
    if database.get("status") in {"healthy", "error"}:
        yield Observation("quality:database", now, database["status"] == "error", "MySQL 健康檢查失敗",
                          "資料庫無法查詢，行情寫入和其他資料功能可能受影響。",
                          "確認資料庫服務、容量與連線狀態。", level="error")

    storage = components.get("flow_storage", {})
    if storage.get("status") in {"healthy", "error"} or storage.get("warning_level") in {"warning", "critical", "blocked"}:
        yield Observation("quality:storage", now, storage.get("status") != "healthy", "行情封存容量或維護異常",
                          "容量檢查或壓縮維護回報問題，容量達上限時寫入會依保護規則停止。",
                          "查閱封存使用量和壓縮結果，確認容量與路徑權限。")

    fubon = components.get("fubon", {})
    if fubon.get("status") == "healthy" or (
        fubon.get("status") in {"warning", "error"}
        and fubon.get("account_count", 0) > 0
        and (fubon.get("warmup") or {}).get("state") not in {"scheduled", "running"}
    ):
        yield Observation("quality:fubon", now, fubon["status"] != "healthy", "即時行情連線異常",
                          "已設定的行情連線尚未全部可用，可能影響即時更新。",
                          "既有連線管理會按規則重連；若持續失敗，可查看各行情連線狀態。",
                          action="automatic")

    daily = components.get("stock_report_data", {})
    local = now.astimezone(ZoneInfo("Asia/Taipei"))
    measured = _stamp(daily.get("checked_at"))
    if (daily.get("target_date") == local.date().isoformat() and local.time() >= time(19, 45)
            and measured and daily.get("status") in {"healthy", "warning"}):
        yield Observation("quality:report-input", measured, daily["status"] != "healthy", "盤後報告日 K 資料待核對",
                          "日報日 K 涵蓋率或官方狀態來源仍未通過品質檢查。",
                          "既有補齊工作會依時間窗與限速運作，可在系統設定查看日 K 資料狀態。",
                          action="automatic")


def _quote_persistence_observation(status, now: datetime) -> Observation | None:
    if not isinstance(status, dict):
        return None
    failures = status.get("consecutive_failures")
    retry_count = status.get("pending_retries")
    failed_at = _stamp(status.get("last_failure_at"))
    written_at = _stamp(status.get("last_success_at"))
    if type(failures) is not int or type(retry_count) is not int or retry_count < 0:
        return None
    # The worker already debounces failed flush batches. A successful write
    # with outstanding retries does not prove that persistence has recovered.
    if failures >= 3:
        observed_at, unhealthy = failed_at, True
    elif failures == 0 and retry_count == 0 and written_at and (not failed_at or written_at > failed_at):
        observed_at, unhealthy = written_at, False
    else:
        return None
    if observed_at is None or observed_at > now:
        return None
    return Observation(
        _QUOTE_PERSISTENCE_SOURCE, observed_at, unhealthy, "即時報價存檔失敗",
        "即時報價連續寫入失敗，資料庫內的報價可能落後。",
        "既有存檔工作會退避重試，收到成功寫入並清除待重試項目後更新狀態。",
        action="automatic", confirm_after=1, recover_after=1,
    )


def _delivery_observations(directory: Path, tracked: dict, now: datetime, pending_days: set[str]):
    """Use explicit ledger outcomes. Missing files and recent sends are inconclusive."""
    local = now.astimezone(ZoneInfo("Asia/Taipei"))
    day = local.date().isoformat()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    for path in directory.glob("*.json"):
        key = path.stem
        if not _DELIVERY_KEY.fullmatch(key):
            continue
        source = f"delivery:{key}"
        try:
            stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if stamp > now or (source not in tracked and stamp < midnight):
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("key") != key:
            continue
        if source not in tracked and record.get("report_date") != day:
            continue
        status = record.get("status")
        if status not in {"pending_or_unknown", "sent"}:
            continue
        pending = status == "pending_or_unknown"
        if pending and record.get("report_date") == day:
            pending_days.add(day)
        if pending and (now - stamp).total_seconds() < 600:
            continue
        yield Observation(source, stamp, pending, "日報寄送結果需核對",
                          "日報已有寄送防重紀錄，但 10 分鐘後仍無成功確認。",
                          "請核對 SMTP 寄送紀錄或收件匣，確認結果後再決定後續處理。",
                          confirm_after=1, recover_after=1)


def _load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "checked_at": None, "tracked": {}, "recent": [], "pending": []}
    if (not isinstance(state, dict) or state.get("version") != 1
            or not isinstance(state.get("tracked"), dict) or not isinstance(state.get("recent"), list)
            or not isinstance(state.get("pending"), list)):
        raise ValueError("invalid operational incident state")
    return state


def read_incidents(path: Path, *, now: datetime | None = None) -> dict:
    try:
        state = _load(path)
        def public(episode):
            return {key: episode[key] for key in _EPISODE_FIELDS if key in episode}

        active = [public(value["episode"]) for value in state["tracked"].values() if value.get("episode")]
        active.sort(key=lambda item: item["first_seen_at"], reverse=True)
        checked_at = _stamp(state.get("checked_at"))
        reference = now or datetime.now(timezone.utc)
        stale = checked_at and (reference - checked_at).total_seconds() > state.get("max_gap_seconds", 240)
        return {"status": "unavailable" if stale else "monitoring" if checked_at else "waiting",
                "checked_at": state.get("checked_at"), "active": active, "recent": [public(x) for x in state["recent"]],
                "pending_notifications": len(state["pending"])}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {"status": "unavailable", "checked_at": None, "active": [], "recent": []}


def _save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            json.dump(state, stream, ensure_ascii=False)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _update(path: Path, now: datetime, observations, max_gap_seconds: int, delivery_path: Path | None) -> dict:
    state = _load(path)
    state["checked_at"] = now.isoformat()
    state["max_gap_seconds"] = max_gap_seconds
    if delivery_path is not None:
        # Let a real pending SMTP claim use its own 10-minute grace period
        # and per-claim recovery. A malformed result without a claim still alerts.
        pending_days = set()
        observations.extend(_delivery_observations(delivery_path, state["tracked"], now, pending_days))
        observations = [o for o in observations if o.defer_to_pending_ledger not in pending_days]
    for observation in observations:
        observed = observation.observed_at.astimezone(timezone.utc).isoformat()
        tracked = state["tracked"].get(observation.source)
        # Monotonic per source, even if an older cached result survives a restart.
        if tracked and observed <= tracked["observed_at"]:
            continue
        if not tracked and not observation.unhealthy:
            continue
        if not tracked:
            tracked = {"bad": 0, "good": 0, "episode": None}
            state["tracked"][observation.source] = tracked
        tracked["observed_at"] = observed
        episode = tracked["episode"]
        if observation.unhealthy:
            if not tracked["bad"]:
                tracked["candidate_at"] = observed
            tracked["bad"] += 1
            tracked["good"] = 0
            new_episode = not episode and tracked["bad"] >= observation.confirm_after
            if new_episode:
                started = tracked["candidate_at"]
                episode = {"id": hashlib.sha256(f"{observation.source}/{started}".encode()).hexdigest()[:24],
                           "title": observation.title, "message": observation.message, "first_seen_at": started}
                tracked["episode"] = episode
            if episode:
                escalation = episode.get("action") == "automatic" and observation.action == "manual"
                episode.update(last_seen_at=observed, action=observation.action, action_detail=observation.action_detail,
                               level=observation.level)
                if new_episode or escalation:
                    state["pending"].append({**episode, "phase": "opened" if new_episode else "needs_attention"})
        else:
            tracked["bad"] = 0
            tracked["good"] += 1
            if episode and tracked["good"] >= observation.recover_after:
                recovered = {**episode, "recovered_at": observed}
                state["recent"].insert(0, recovered)
                state["pending"].append({**recovered, "phase": "recovered"})
                tracked["episode"] = None
            if not tracked["episode"]:
                if observation.source == _QUOTE_PERSISTENCE_SOURCE:
                    # One durable cursor prevents replayed flush outcomes from
                    # reopening a resolved incident after restart.
                    state["tracked"][observation.source] = {
                        "bad": 0, "good": 0, "episode": None, "observed_at": observed,
                    }
                else:
                    state["tracked"].pop(observation.source)
    state["recent"] = state["recent"][:_MAX_HISTORY]
    state["pending"] = state["pending"][-_MAX_PENDING:]
    _save(path, state)
    return state


class OperationalIncidentService:
    def __init__(self, path: Path, notify, *, max_gap_seconds: int = 240, delivery_path: Path | None = None,
                 quote_persistence_status=None, logger=None) -> None:
        self.path = path
        self.notify = notify
        self.max_gap_seconds = max_gap_seconds
        self.delivery_path = delivery_path
        self.quote_persistence_status = quote_persistence_status
        self.log = logger or logging.getLogger(__name__)
        self._lock = asyncio.Lock()

    async def observe(self, summary: dict, quality: dict | None, *, now: datetime) -> None:
        async with self._lock:
            observations = list(_job_observations(summary, now))
            observations.extend(_quality_observations(quality or {}, now))
            if self.quote_persistence_status is not None:
                try:
                    quote_observation = _quote_persistence_observation(self.quote_persistence_status(), now)
                except Exception as exc:
                    self.log.warning("Quote persistence status unavailable: %s", type(exc).__name__)
                else:
                    if quote_observation is not None:
                        observations.append(quote_observation)
            state = await asyncio.to_thread(_update, self.path, now, observations, self.max_gap_seconds,
                                            self.delivery_path)
            sent = 0
            for pending in state["pending"][:8]:
                closed = pending["phase"] == "recovered"
                prefix = {"recovered": "已恢復 · ", "needs_attention": "需要人工處理 · "}.get(pending["phase"], "")
                event_key = f"{pending['id']}:{pending['phase']}"
                event_id = max(1, int.from_bytes(hashlib.sha256(event_key.encode()).digest()[:8], "big") >> 1)
                try:
                    await asyncio.wait_for(self.notify({
                        "category": "system", "level": "info" if closed else pending["level"],
                        "title": prefix + pending["title"],
                        "message": ("已收到後續正常的檢查證據。請在系統設定查看發生與恢復時間。" if closed else
                                    f"{pending['message']} {pending['action_detail']}"),
                        "related_entity_type": "operational_incident", "related_entity_id": event_id,
                        "link_url": "/app/settings?tab=system",
                        "payload": {"incident_id": pending["id"], "phase": pending["phase"]},
                    }), timeout=3)
                except Exception as exc:
                    self.log.warning("Operational incident notice pending: %s", type(exc).__name__)
                    break
                sent += 1
            if sent:
                state["pending"] = state["pending"][sent:]
                await asyncio.to_thread(_save, self.path, state)
