"""Unified operational and market-data quality snapshot."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone, time, timedelta
from zoneinfo import ZoneInfo
from cache import AsyncTTLCache
from data_runtime_health import feed_checks
from typing import Any

from market_freshness import is_at_least_as_recent, market_aware_freshness
from security_sanitizer import redact_sensitive_data


STATUS_RANK = {"healthy": 0, "idle": 0, "warning": 1, "error": 2}


def _component(status: str, label: str, **details: Any) -> dict[str, Any]:
    return {"status": status, "label": label, **details}


@dataclass(slots=True)
class DataQualityService:
    db: Any
    scheduler: Any
    fubon_pool: Any
    ws_manager: Any
    futopt_recorder: Any = None
    futopt_enabled: bool = True
    backup_status_provider: Any = None
    backup_evidence_provider: Any = None
    quote_refresh_service: Any = None
    flow_storage_provider: Any = None
    paper_status_provider: Any = None
    _stock_cache: Any = field(default_factory=lambda: AsyncTTLCache(ttl_seconds=120, max_entries=2), init=False)

    async def build_snapshot(self, *, now: datetime | None = None) -> dict[str, Any]:
        reference = now or datetime.now(timezone.utc)
        database_health, migrations, watchlist = await asyncio.gather(
            self._safe_async(self.db.health_check, fallback={"connected": False, "error": "health_check_failed"}),
            self._safe_async(self.db.get_migration_status, fallback={"pending_count": None, "up_to_date": False}),
            self._watchlist_quality(reference),
        )
        components: dict[str, dict[str, Any]] = {}
        issues: list[dict[str, str]] = []

        if self.flow_storage_provider is not None:
            try:
                from isolated_io import run_io
                components['flow_storage'] = await asyncio.wait_for(
                    run_io('flow-storage', self.flow_storage_provider), timeout=3,
                )
            except TimeoutError:
                components['flow_storage'] = _component('warning', '封存容量暫未取得，請稍後重新整理')
            except Exception:
                components['flow_storage'] = _component('error','封存容量檢查失敗，請檢查容量設定與檔案存取權限')

        database_ok = bool(database_health.get("connected"))
        components["database"] = _component(
            "healthy" if database_ok else "error",
            "MySQL 可用" if database_ok else "MySQL 無法查詢",
            **database_health,
        )

        pending_count = migrations.get("pending_count")
        unknown_versions = migrations.get("unknown_applied_versions") or []
        migration_ok = bool(migrations.get("up_to_date")) and not unknown_versions
        components["migrations"] = _component(
            "healthy" if migration_ok else "warning",
            "資料庫版本已同步" if migration_ok else "資料庫 migration 待處理",
            current_version=migrations.get("current_version"),
            applied_versions=migrations.get("applied_versions") or [],
            pending_count=pending_count,
            pending_versions=[item.get("version") for item in migrations.get("pending") or []],
            unknown_applied_versions=unknown_versions,
        )

        scheduler_summary = self._safe_sync(self.scheduler.health_summary, fallback={
            "running": False,
            "task_count": 0,
            "active_count": 0,
            "tasks": [],
        }) if self.scheduler is not None else {
            "running": False,
            "task_count": 0,
            "active_count": 0,
            "tasks": [],
        }
        scheduler_failed = int(scheduler_summary.get("failed_count") or 0)
        scheduler_stopped = int(scheduler_summary.get("unexpected_stopped_count") or 0)
        scheduler_business_failed = int(scheduler_summary.get('business_failed_count') or 0)
        scheduler_ok = bool(
            scheduler_summary.get("running")
            and scheduler_summary.get("active_count", 0) > 0
            and scheduler_failed == 0
            and scheduler_stopped == 0
            and scheduler_business_failed == 0
        )
        components["scheduler"] = _component(
            "healthy" if scheduler_ok else ("error" if scheduler_failed else "warning"),
            "背景排程運作中" if scheduler_ok else (
                "背景排程有任務異常停止" if scheduler_failed else "背景工作持續失敗，請查看最後成功與錯誤" if scheduler_business_failed else "背景排程未完整運作"
            ),
            **scheduler_summary,
        )

        components.update(feed_checks(scheduler_summary, reference))

        if self.backup_status_provider is None:
            components["backups"] = _component(
                "warning",
                "尚未設定資料庫備份健康檢查",
                healthy=False,
            )
        else:
            backup_status = self._safe_sync(
                self.backup_status_provider,
                fallback={"healthy": False, "status": "error", "error": "backup_status_check_failed"},
            )
            backup_healthy = bool(backup_status.get("healthy"))
            backup_error = backup_status.get("error")
            backup_details = {
                key: value for key, value in backup_status.items()
                if key not in {"status", "error"}
            }
            components["backups"] = _component(
                "healthy" if backup_healthy else ("error" if backup_status.get("status") == "error" else "warning"),
                "資料庫備份在有效期限內" if backup_healthy else "資料庫備份需要注意",
                **backup_details,
                error=backup_error,
            )

        if self.backup_evidence_provider is not None:
            try:
                scopes = await asyncio.to_thread(self.backup_evidence_provider)
            except Exception:
                scopes={key:{'healthy':False,'reason':'backup_status_unavailable'} for key in ('market_history','research_evidence')}
            labels={'market_history':'市場歷史備份','research_evidence':'研究與封存備份'}
            for key,label in labels.items():
                data=scopes[key]
                status='healthy' if data.get('healthy') else 'warning'
                details={k:data[k] for k in ('scope','date','created_at','age_hours','verified_at','file_count',
                                             'reason','business_date_range','restore_drill') if k in data}
                components['backup_'+key]=_component(status,label+('已驗證' if status=='healthy' else '待補齊'),**details)

        ws_status = self._safe_sync(self.ws_manager.get_status, fallback={
            "client_count": 0,
            "subscribed_ticker_count": 0,
            "subscription_count": 0,
            "subscribed_tickers": [],
        }) if self.ws_manager is not None else {
            "client_count": 0,
            "subscribed_ticker_count": 0,
            "subscription_count": 0,
            "subscribed_tickers": [],
        }
        ws_state = "error" if ws_status.get("error") else ("healthy" if ws_status.get("client_count", 0) else "idle")
        components["websocket"] = _component(
            ws_state,
            "WebSocket 狀態無法讀取" if ws_state == "error" else (
                "WebSocket 已連線" if ws_status.get("client_count", 0) else "目前無 WebSocket 用戶端"
            ),
            **ws_status,
        )

        fubon_result = self._safe_sync(
            self.fubon_pool.get_account_runtime_statuses,
            fallback={"status_check_failed": True},
        ) if self.fubon_pool is not None else {}
        fubon_error = fubon_result.get("error") if fubon_result.get("status_check_failed") else None
        fubon_statuses = {} if fubon_error else redact_sensitive_data(fubon_result)
        connected_accounts = sum(1 for item in fubon_statuses.values() if item.get("realtime_connected"))
        reconnect_attempts = sum(
            int(target.get("attempts") or 0)
            for item in fubon_statuses.values()
            for target in (item.get("realtime_reconnect") or {}).values()
        )
        fubon_connection = self._safe_sync(
            lambda: {"connected": bool(getattr(self.fubon_pool, "connected", False))},
            fallback={"connected": False},
        ) if self.fubon_pool is not None else {"connected": False}
        fubon_error = fubon_error or fubon_connection.get("error")
        fubon_connected = bool(fubon_connection.get("connected"))
        warmup = self._safe_sync(
            self.fubon_pool.get_warmup_status,
            fallback={"state": "unknown", "error": "warmup_status_failed"},
        ) if self.fubon_pool is not None and hasattr(self.fubon_pool, "get_warmup_status") else {
            "state": "unconfigured",
            "configured_account_count": len(fubon_statuses),
            "connected_account_count": connected_accounts,
        }
        warmup_state = str(warmup.get("state") or "unknown")
        configured_accounts = int(warmup.get("configured_account_count") or len(fubon_statuses))
        all_configured_connected = configured_accounts > 0 and connected_accounts >= configured_accounts
        if fubon_error:
            fubon_state = "error"
            fubon_label = "富邦行情狀態無法讀取"
        elif warmup_state in {"scheduled", "running"}:
            fubon_state = "warning"
            fubon_label = "富邦行情帳號連線中"
        elif configured_accounts == 0:
            fubon_state = "idle"
            fubon_label = "尚未設定富邦行情帳號"
        elif all_configured_connected:
            fubon_state = "healthy"
            fubon_label = "富邦行情已連線"
        else:
            fubon_state = "warning"
            fubon_label = "富邦行情部分帳號未連線" if fubon_connected else "富邦行情未連線"
        components["fubon"] = _component(
            fubon_state,
            fubon_label,
            connected=fubon_connected,
            account_count=configured_accounts,
            connected_account_count=connected_accounts,
            reconnect_attempts=reconnect_attempts,
            accounts=fubon_statuses,
            warmup=warmup,
            error=fubon_error,
        )

        components["watchlist"] = watchlist
        if callable(getattr(self.db, 'get_tw_analysis_kline_coverage', None)):
            components['stock_report_data'] = await self._stock_report_quality(reference)
        if self.quote_refresh_service is not None:
            refresh_status = self._safe_sync(
                self.quote_refresh_service.status,
                fallback={"enabled": False, "degraded_count": 1, "error": "quote_refresh_status_failed"},
            )
            degraded_count = int(refresh_status.get("degraded_count") or 0)
            refresh_enabled = bool(refresh_status.get("enabled"))
            components["overseas_quotes"] = _component(
                "healthy" if refresh_enabled and degraded_count == 0 else ("warning" if refresh_enabled else "idle"),
                (
                    "Yahoo／海外行情排程正常"
                    if refresh_enabled and degraded_count == 0
                    else ("Yahoo／海外行情供應商退避中" if refresh_enabled else "Yahoo／海外行情自動排程已停用")
                ),
                **refresh_status,
            )
        components["futures_recorder"] = await self._futures_quality(reference)
        if self.paper_status_provider is not None:
            components["paper_bots"] = await self._paper_quality()

        for key, item in components.items():
            if item["status"] in {"warning", "error"}:
                issues.append({"component": key, "status": item["status"], "message": item["label"]})
        worst_rank = max((STATUS_RANK.get(item["status"], 1) for item in components.values()), default=0)
        overall_status = "error" if worst_rank >= 2 else ("warning" if worst_rank == 1 else "healthy")
        counts = Counter(item["status"] for item in components.values())
        return {
            "status": overall_status,
            "generated_at": reference.astimezone(timezone.utc).isoformat(),
            "summary": {
                "component_count": len(components),
                "healthy_count": counts["healthy"],
                "idle_count": counts["idle"],
                "warning_count": counts["warning"],
                "error_count": counts["error"],
            },
            "issues": issues,
            "components": components,
        }

    async def _stock_report_quality(self, reference):
        from tw_trading_calendar import calendar
        try:
            local = reference.astimezone(ZoneInfo('Asia/Taipei'))
            # Before the closing-data sync window, assess the previous session.
            day = local.date() - timedelta(days=int(local.time() < time(16, 30)))
            target = calendar.previous_or_same(day)
            async def load():
                coverage = await self.db.get_tw_analysis_kline_coverage(target_date=target)
                return {**coverage, 'checked_at':datetime.now(timezone.utc).isoformat()}
            coverage = await self._stock_cache.get_or_load(target, load)
            sources = coverage.get('status_sources') or []
            source_issues = []
            for source in sources:
                stamp = source.get('checked_at')
                stamp = datetime.fromtimestamp(float(source['checked_at_epoch']),timezone.utc) if source.get('checked_at_epoch') else (
                    datetime.fromisoformat(str(stamp)).replace(tzinfo=timezone.utc) if stamp else None)
                # Dated venue reconciliations and closed-year archives are historical evidence.
                name = source['source']
                archived = name == 'tpex_emerging_daily' or (
                    name.startswith('tpex_delisted_') and int(name.rsplit('_', 1)[1]) < local.year - 1
                )
                if source.get('status') != 'ok' or (not archived and (not stamp or (reference-stamp).total_seconds() > 36*3600)):
                    source_issues.append(source['source'])
            ready = coverage.get('report_ready_coverage_pct',0) >= 99
            healthy = ready and sources and not source_issues and not coverage.get('status_conflicts')
            return _component('healthy' if healthy else 'warning',
                '普通股日報資料就緒' if healthy else '普通股日報資料或官方狀態來源待核對',
                **coverage, source_issues=source_issues, status_sources_available=bool(sources), cache_seconds=120)
        except Exception:
            return _component('warning','普通股日報資料核對失敗，請檢查日曆或資料庫')

    async def _watchlist_quality(self, reference: datetime) -> dict[str, Any]:
        try:
            groups = await self.db.get_watchlist_groups()
            tickers = list(dict.fromkeys(
                str(item.get("ticker") or "").strip().upper()
                for group in groups
                for item in group.get("items", [])
                if item.get("ticker")
            ))
            if hasattr(self.db, "get_market_quotes") and hasattr(self.db, "get_latest_ohlcv_many"):
                quotes, latest_rows = await asyncio.gather(
                    self.db.get_market_quotes(tickers),
                    self.db.get_latest_ohlcv_many(tickers),
                )
            else:
                quote_rows, ohlcv_rows = await asyncio.gather(
                    asyncio.gather(*(self.db.get_market_quote(ticker) for ticker in tickers)),
                    asyncio.gather(*(self.db.get_latest_ohlcv(ticker) for ticker in tickers)),
                )
                quotes = {ticker: row for ticker, row in zip(tickers, quote_rows) if row}
                latest_rows = {ticker: row for ticker, row in zip(tickers, ohlcv_rows) if row}
            items = []
            source_counts: Counter[str] = Counter()
            for ticker in tickers:
                quote = quotes.get(ticker)
                row = latest_rows.get(ticker)
                quote_time = (quote or {}).get("quote_timestamp") or (quote or {}).get("synced_at")
                row_time = (row or {}).get("date")
                use_quote = bool(quote) and (not row or is_at_least_as_recent(quote_time, row_time))
                selected = quote if use_quote else row
                timestamp = quote_time if use_quote else row_time
                data_origin = "quote" if use_quote else ("ohlcv" if row else "missing")
                freshness = market_aware_freshness(
                    timestamp,
                    ticker=ticker,
                    data_origin=data_origin,
                    now=reference,
                )
                if self.quote_refresh_service is not None:
                    freshness = self.quote_refresh_service.enrich_freshness(ticker, freshness)
                source = str((selected or {}).get("source") or "missing")
                source_counts[source] += 1
                items.append({
                    "ticker": ticker,
                    "source": source,
                    "data_origin": data_origin,
                    **freshness,
                })
            stale_items = [item for item in items if item["is_stale"]]
            status = "healthy" if items and not stale_items else "warning"
            label = "觀察池行情皆在有效期限內" if status == "healthy" else "觀察池存在過期或缺少行情"
            return _component(
                status,
                label,
                ticker_count=len(items),
                current_count=len(items) - len(stale_items),
                stale_count=len(stale_items),
                source_counts=dict(source_counts),
                stale_items=stale_items[:50],
            )
        except Exception as exc:
            return _component("error", "無法檢查觀察池行情", error=str(exc)[:300])

    async def _paper_quality(self):
        # Only aggregate current runtime counts. Historical startup failures,
        # stopped experiments and pending recoveries are not current errors.
        try:
            report = await asyncio.wait_for(self.paper_status_provider(), timeout=3)
            counts = report["current_counts"]
            public = {k: int(counts[k]) for k in ("running", "error", "waiting", "inactive")}
            if any(n < 0 for n in public.values()):
                raise ValueError("invalid bot counts")
        except Exception:
            return _component("warning", "暫時無法核對模擬 Bot 狀態")
        if report.get("state") in ("scheduled", "waiting_for_provider", "starting"):
            return _component("idle", "模擬 Bot 啟動中", counts=public)
        if public["error"]:
            return _component("warning", f'有 {public["error"]} 個模擬 Bot 發生錯誤，請查看模擬交易頁', counts=public)
        if public["waiting"]:
            return _component("idle", "模擬 Bot 等待續接", counts=public)
        if not public["running"]:
            return _component("idle", "目前沒有運行中的模擬 Bot", counts=public)
        return _component("healthy", "模擬 Bot 運行中", counts=public)

    async def _futures_quality(self, reference: datetime) -> dict[str, Any]:
        if not self.futopt_enabled:
            return _component("idle", "期貨 K 線記錄功能目前停用", active=False, enabled=False)
        if self.futopt_recorder is None:
            return _component("warning", "期貨 K 線記錄器未設定", active=False)
        status = self._safe_sync(
            self.futopt_recorder.get_status,
            fallback={"active": False, "last_error": "status_check_failed"},
        )
        records = []
        try:
            for symbol in status.get("symbols") or []:
                row = await self.db.get_latest_ohlcv(symbol, status.get("interval") or "1m")
                freshness = market_aware_freshness(
                    (row or {}).get("date"),
                    ticker=symbol,
                    data_origin="quote",
                    now=reference,
                )
                records.append({"symbol": symbol, **freshness})
        except Exception as exc:
            return _component(
                "error",
                "無法檢查期貨 K 線持久化資料",
                **status,
                error=str(exc)[:300],
            )
        stale_count = sum(1 for item in records if item["is_stale"])
        has_runtime_problem = bool(status.get("last_error") or status.get("dropped_messages") or stale_count)
        if has_runtime_problem:
            component_status = "warning"
            label = "期貨 K 線記錄器需要注意"
        elif status.get("active"):
            component_status = "healthy"
            label = "期貨 K 線記錄器運作中"
        else:
            component_status = "idle"
            label = "期貨 K 線記錄器目前待命"
        return _component(
            component_status,
            label,
            enabled=True,
            **status,
            persisted_records=records,
            stale_symbol_count=stale_count,
        )

    @staticmethod
    async def _safe_async(callable_obj, *, fallback: dict[str, Any]) -> dict[str, Any]:
        try:
            return await callable_obj()
        except Exception as exc:
            return {**fallback, "error": str(exc)[:300]}

    @staticmethod
    def _safe_sync(callable_obj, *, fallback: dict[str, Any]) -> dict[str, Any]:
        try:
            return callable_obj()
        except Exception as exc:
            return {**fallback, "error": str(exc)[:300]}
