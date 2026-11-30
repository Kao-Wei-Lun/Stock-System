from typing import Any, Dict, List, Optional
from database.helpers import *
from database.core import DEFAULT_OWNER_ID
from chip_archive_codec import ChipArchiveError, find_archived_branch_payload
# Import common serialization helpers here if needed

OFFICIAL_TAIWAN_CHIP_SOURCES = ("twse_t86", "tpex_3itrade_hedge")
OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS = ", ".join(["%s"] * len(OFFICIAL_TAIWAN_CHIP_SOURCES))
TAIWAN_CHIP_LIGHT_COLUMNS = """
    `id`, `ticker`, `market`, `snapshot_date`, `margin_balance`, `short_balance`,
    `securities_lending_balance`, `foreign_net_buy_sell`,
    `investment_trust_net_buy_sell`, `dealer_net_buy_sell`,
    `institutional_net_buy_sell`, `source`, `summary_json`,
    `created_at`, `updated_at`
""".strip()
TAIFEX_OVERVIEW_FIELDS = (
    "trade_long_futures_volume",
    "trade_long_options_volume",
    "trade_long_futures_amount",
    "trade_long_options_amount",
    "trade_short_futures_volume",
    "trade_short_options_volume",
    "trade_short_futures_amount",
    "trade_short_options_amount",
    "trade_net_futures_volume",
    "trade_net_options_volume",
    "trade_net_futures_amount",
    "trade_net_options_amount",
    "trade_net_futures_volume_change",
    "trade_net_options_volume_change",
    "trade_net_futures_amount_change",
    "trade_net_options_amount_change",
)
TAIFEX_CONTRACT_FIELDS = (
    "rank",
    "trade_long_volume",
    "trade_long_amount",
    "trade_short_volume",
    "trade_short_amount",
    "trade_net_volume",
    "trade_net_amount",
    "oi_long_volume",
    "oi_long_amount",
    "oi_short_volume",
    "oi_short_amount",
    "oi_net_volume",
    "oi_net_amount",
    "trade_net_volume_change",
    "trade_net_amount_change",
    "oi_net_volume_change",
    "oi_net_amount_change",
)
TAIFEX_CALL_PUT_FIELDS = (
    "rank",
    "trade_buy_volume",
    "trade_buy_amount",
    "trade_sell_volume",
    "trade_sell_amount",
    "trade_net_volume",
    "trade_net_amount",
    "oi_buy_volume",
    "oi_buy_amount",
    "oi_sell_volume",
    "oi_sell_amount",
    "oi_net_volume",
    "oi_net_amount",
    "trade_net_volume_change",
    "trade_net_amount_change",
    "oi_net_volume_change",
    "oi_net_amount_change",
)
TAIFEX_CASH_SUMMARY_FIELDS = (
    "buy_amount",
    "sell_amount",
    "net_amount",
    "net_amount_change",
)
TAIFEX_STRUCTURED_ROW_TABLES = (
    "taifex_overview_daily",
    "taifex_futures_daily",
    "taifex_options_daily",
    "taifex_call_put_daily",
    "taifex_cash_summary_daily",
)
TAIFEX_STRUCTURED_SECTION_TABLES = {
    "meta": "taifex_institutional_meta",
    "overview": "taifex_overview_daily",
    "futures": "taifex_futures_daily",
    "options": "taifex_options_daily",
    "call_puts": "taifex_call_put_daily",
    "cash_summary": "taifex_cash_summary_daily",
}
TAIFEX_STRUCTURED_SECTION_FILTERS = {
    "meta": {"resolved_date", "query_date"},
    "overview": {"resolved_date", "institution"},
    "futures": {"resolved_date", "commodity", "institution"},
    "options": {"resolved_date", "commodity", "institution"},
    "call_puts": {"resolved_date", "commodity", "institution", "option_side"},
    "cash_summary": {"resolved_date", "institution"},
}
TAIFEX_STRUCTURED_SECTION_ORDER = {
    "meta": "`resolved_date` DESC",
    "overview": "`resolved_date` DESC, `institution` ASC",
    "futures": "`resolved_date` DESC, `commodity` ASC, `rank` ASC, `institution` ASC",
    "options": "`resolved_date` DESC, `commodity` ASC, `rank` ASC, `institution` ASC",
    "call_puts": "`resolved_date` DESC, `commodity` ASC, `option_side` ASC, `rank` ASC, `institution` ASC",
    "cash_summary": "`resolved_date` DESC, `institution` ASC",
}


def _normalize_taifex_date(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip() or None


def _normalize_taifex_text(value: Any, max_length: int) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    return text[:max_length]


def _normalize_taifex_int(value: Any) -> int:
    if value is None or value == "":
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0


def _normalize_taifex_meta_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    resolved_date = _normalize_taifex_date(payload.get("resolved_date"))
    query_date = _normalize_taifex_date(payload.get("query_date") or resolved_date)
    if not resolved_date or not query_date:
        raise ValueError("Institutional snapshot requires query_date and resolved_date")
    return {
        "resolved_date": resolved_date,
        "query_date": query_date,
        "previous_date": _normalize_taifex_date(payload.get("previous_date")),
        "default_futures_commodity": _normalize_taifex_text(payload.get("default_futures_commodity"), 64),
        "default_options_commodity": _normalize_taifex_text(payload.get("default_options_commodity"), 64),
        "cash_summary_source": _normalize_taifex_text(payload.get("cash_summary_source"), 64),
        "cash_summary_warning": _normalize_taifex_text(payload.get("cash_summary_warning"), 65535),
    }


def _normalize_taifex_overview_rows(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    resolved_date = _normalize_taifex_date(payload.get("resolved_date"))
    rows: List[Dict[str, Any]] = []
    for item in payload.get("overview") or []:
        if not isinstance(item, dict):
            continue
        institution = _normalize_taifex_text(item.get("institution"), 32)
        if not institution:
            continue
        normalized = {"resolved_date": resolved_date, "institution": institution}
        normalized.update({field: _normalize_taifex_int(item.get(field)) for field in TAIFEX_OVERVIEW_FIELDS})
        rows.append(normalized)
    return rows


def _normalize_taifex_contract_rows(
    payload: Dict[str, Any],
    key: str,
) -> List[Dict[str, Any]]:
    resolved_date = _normalize_taifex_date(payload.get("resolved_date"))
    rows: List[Dict[str, Any]] = []
    for item in payload.get(key) or []:
        if not isinstance(item, dict):
            continue
        commodity = _normalize_taifex_text(item.get("commodity"), 64)
        institution = _normalize_taifex_text(item.get("institution"), 32)
        if not commodity or not institution:
            continue
        normalized = {
            "resolved_date": resolved_date,
            "commodity": commodity,
            "institution": institution,
        }
        normalized.update({field: _normalize_taifex_int(item.get(field)) for field in TAIFEX_CONTRACT_FIELDS})
        rows.append(normalized)
    return rows


def _normalize_taifex_call_put_rows(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    resolved_date = _normalize_taifex_date(payload.get("resolved_date"))
    rows: List[Dict[str, Any]] = []
    for item in payload.get("call_puts") or []:
        if not isinstance(item, dict):
            continue
        commodity = _normalize_taifex_text(item.get("commodity"), 64)
        option_side = _normalize_taifex_text(item.get("option_side"), 16)
        institution = _normalize_taifex_text(item.get("institution"), 32)
        if not commodity or not option_side or not institution:
            continue
        normalized = {
            "resolved_date": resolved_date,
            "commodity": commodity,
            "option_side": option_side,
            "institution": institution,
        }
        normalized.update({field: _normalize_taifex_int(item.get(field)) for field in TAIFEX_CALL_PUT_FIELDS})
        rows.append(normalized)
    return rows


def _normalize_taifex_cash_summary_rows(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    resolved_date = _normalize_taifex_date(payload.get("resolved_date"))
    rows: List[Dict[str, Any]] = []
    for item in payload.get("cash_summary") or []:
        if not isinstance(item, dict):
            continue
        institution = _normalize_taifex_text(item.get("institution"), 64)
        if not institution:
            continue
        normalized = {
            "resolved_date": resolved_date,
            "institution": institution,
        }
        normalized.update({field: _normalize_taifex_int(item.get(field)) for field in TAIFEX_CASH_SUMMARY_FIELDS})
        rows.append(normalized)
    return rows


def _build_taifex_structured_snapshot(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "meta": _normalize_taifex_meta_payload(payload),
        "overview_rows": _normalize_taifex_overview_rows(payload),
        "futures_rows": _normalize_taifex_contract_rows(payload, "futures"),
        "options_rows": _normalize_taifex_contract_rows(payload, "options"),
        "call_put_rows": _normalize_taifex_call_put_rows(payload),
        "cash_summary_rows": _normalize_taifex_cash_summary_rows(payload),
    }


def _deserialize_taifex_meta_row(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    return {
        "resolved_date": _date_to_iso(row.get("resolved_date")),
        "query_date": _date_to_iso(row.get("query_date")),
        "previous_date": _date_to_iso(row.get("previous_date")),
        "default_futures_commodity": row.get("default_futures_commodity"),
        "default_options_commodity": row.get("default_options_commodity"),
        "cash_summary_source": row.get("cash_summary_source"),
        "cash_summary_warning": row.get("cash_summary_warning"),
    }


def _deserialize_taifex_section_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: value
        for key, value in row.items()
        if key not in {"resolved_date", "created_at", "updated_at"}
    }


def _serialize_taifex_query_row(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    payload: Dict[str, Any] = {}
    for key, value in row.items():
        if key in {"created_at", "updated_at"}:
            continue
        if key in {"resolved_date", "query_date", "previous_date"}:
            payload[key] = _date_to_iso(value)
        elif isinstance(value, datetime):
            payload[key] = _datetime_to_iso(value)
        else:
            payload[key] = value
    return payload


def _group_taifex_rows_by_resolved_date(rows: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        resolved_date = _date_to_iso(row.get("resolved_date"))
        if not resolved_date:
            continue
        grouped.setdefault(resolved_date, []).append(_deserialize_taifex_section_row(row))
    return grouped


def _build_taifex_snapshot_payload_from_tables(
    meta_row: Dict[str, Any],
    overview_rows: List[Dict[str, Any]],
    futures_rows: List[Dict[str, Any]],
    options_rows: List[Dict[str, Any]],
    call_put_rows: List[Dict[str, Any]],
    cash_summary_rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    meta = _deserialize_taifex_meta_row(meta_row) or {}
    return {
        **meta,
        "overview": overview_rows,
        "futures": futures_rows,
        "options": options_rows,
        "call_puts": call_put_rows,
        "cash_summary": cash_summary_rows,
    }


class TaiwanChipMixin:
    async def upsert_taiwan_chip_snapshots(self, snapshots: List[Dict[str, Any]]) -> int:
        if not snapshots:
            return 0
        parameters = []
        for snapshot in snapshots:
            item = _normalize_taiwan_chip_snapshot_payload(snapshot)
            parameters.append((
                item["ticker"], item["market"], item["snapshot_date"], item["margin_balance"],
                item["short_balance"], item["securities_lending_balance"], item["foreign_net_buy_sell"],
                item["investment_trust_net_buy_sell"], item["dealer_net_buy_sell"], item["institutional_net_buy_sell"],
                item["source"], _json_dumps(item.get("branch_payload") or {}), _json_dumps(item.get("summary") or {}),
            ))
        # The driver cannot batch executemany with MySQL's INSERT row alias.
        # Explicit multi-row statements keep one market's publication atomic.
        async with self.transaction():
            for offset in range(0, len(parameters), 100):
                batch = parameters[offset:offset + 100]
                placeholders = ','.join(['(' + ','.join(['%s'] * 13) + ')'] * len(batch))
                await self._execute(
                        f"""
                        INSERT INTO `taiwan_chip_snapshots`
                            (`ticker`, `market`, `snapshot_date`, `margin_balance`, `short_balance`,
                             `securities_lending_balance`, `foreign_net_buy_sell`,
                             `investment_trust_net_buy_sell`, `dealer_net_buy_sell`,
                             `institutional_net_buy_sell`, `source`, `branch_payload_json`, `summary_json`)
                        VALUES {placeholders}
                        AS `incoming`
                        ON DUPLICATE KEY UPDATE
                            `market`=`incoming`.`market`,
                            `margin_balance`=`incoming`.`margin_balance`,
                            `short_balance`=`incoming`.`short_balance`,
                            `securities_lending_balance`=`incoming`.`securities_lending_balance`,
                            `foreign_net_buy_sell`=`incoming`.`foreign_net_buy_sell`,
                            `investment_trust_net_buy_sell`=`incoming`.`investment_trust_net_buy_sell`,
                            `dealer_net_buy_sell`=`incoming`.`dealer_net_buy_sell`,
                            `institutional_net_buy_sell`=`incoming`.`institutional_net_buy_sell`,
                            `source`=`incoming`.`source`,
                            `branch_payload_json`=`incoming`.`branch_payload_json`,
                            `summary_json`=`incoming`.`summary_json`
                        """,
                        tuple(value for row in batch for value in row),
                )
        return len(parameters)

    async def get_taiwan_chip_snapshot(
        self,
        ticker: str,
        snapshot_date: Optional[str] = None,
        *,
        include_branch_payload: bool = False,
    ) -> Optional[Dict[str, Any]]:
        branch_selection = (
            "`branch_payload_json`"
            if include_branch_payload
            else "NULL AS `branch_payload_json`"
        )
        if snapshot_date:
            row = await self._fetchone(
                f"""
                SELECT {TAIWAN_CHIP_LIGHT_COLUMNS}, {branch_selection}
                FROM `taiwan_chip_snapshots`
                WHERE `ticker`=%s AND `snapshot_date`=%s
                  AND `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
                LIMIT 1
                """,
                (ticker, snapshot_date, *OFFICIAL_TAIWAN_CHIP_SOURCES),
            )
        else:
            row = await self._fetchone(
                f"""
                SELECT {TAIWAN_CHIP_LIGHT_COLUMNS}, {branch_selection}
                FROM `taiwan_chip_snapshots`
                WHERE `ticker`=%s
                  AND `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
                ORDER BY `snapshot_date` DESC, `id` DESC
                LIMIT 1
                """,
                (ticker, *OFFICIAL_TAIWAN_CHIP_SOURCES),
            )
        snapshot = _deserialize_taiwan_chip_snapshot(row)
        if (
            snapshot
            and include_branch_payload
            and not row.get("branch_payload_json")
            and hasattr(self, "get_chip_branch_archive")
        ):
            archive = await self.get_chip_branch_archive(
                snapshot_date=snapshot["snapshot_date"],
                source=str(snapshot.get("source") or ""),
            )
            try:
                archived_payload = find_archived_branch_payload(archive, ticker)
            except ChipArchiveError:
                archived_payload = None
            if archived_payload is not None:
                snapshot["branch_payload"] = archived_payload
                snapshot["branch_payload_source"] = "archive"
        elif snapshot and include_branch_payload:
            snapshot["branch_payload_source"] = "online"
        return snapshot

    async def get_taiwan_chip_snapshot_count(self, snapshot_date: str) -> int:
        row = await self._fetchone(
            f"""
            SELECT COUNT(*) AS `row_count`
            FROM `taiwan_chip_snapshots`
            WHERE `snapshot_date`=%s
              AND `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
            """,
            (snapshot_date, *OFFICIAL_TAIWAN_CHIP_SOURCES),
        )
        return int((row or {}).get("row_count") or 0)

    async def get_taiwan_chip_snapshot_source_counts(self, snapshot_date: str) -> Dict[str, int]:
        rows = await self._fetchall(
            f"""
            SELECT `source`, COUNT(*) AS `row_count`
            FROM `taiwan_chip_snapshots`
            WHERE `snapshot_date`=%s
              AND `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
            GROUP BY `source`
            """,
            (snapshot_date, *OFFICIAL_TAIWAN_CHIP_SOURCES),
        )
        return {
            str(item.get("source") or ""): int(item.get("row_count") or 0)
            for item in rows
            if item.get("source")
        }

    async def get_latest_taiwan_chip_snapshot_date(
        self,
        on_or_before: Optional[str] = None,
    ) -> Optional[str]:
        if on_or_before:
            row = await self._fetchone(
                f"""
                SELECT `snapshot_date`
                FROM `taiwan_chip_snapshots`
                WHERE `snapshot_date`<=%s
                  AND `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
                ORDER BY `snapshot_date` DESC
                LIMIT 1
                """,
                (on_or_before, *OFFICIAL_TAIWAN_CHIP_SOURCES),
            )
        else:
            row = await self._fetchone(
                f"""
                SELECT `snapshot_date`
                FROM `taiwan_chip_snapshots`
                WHERE `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
                ORDER BY `snapshot_date` DESC
                LIMIT 1
                """,
                OFFICIAL_TAIWAN_CHIP_SOURCES,
            )
        if not row or not row.get("snapshot_date"):
            return None
        return _date_to_iso(row.get("snapshot_date"))

    async def get_taiwan_chip_coverage(self, on_or_before: Optional[str] = None) -> Dict[str, Any]:
        latest_date = await self.get_latest_taiwan_chip_snapshot_date(on_or_before)
        if not latest_date:
            return {
                "latest_date": None,
                "resolved_date": None,
                "universe_count": 0,
                "latest_covered_count": 0,
                "coverage_pct": 0.0,
                "row_count": 0,
                "source_counts": {},
            }

        row = await self._fetchone(
            f"""
            SELECT
                COUNT(*) AS `universe_count`,
                SUM(CASE WHEN latest_chips.`ticker` IS NOT NULL THEN 1 ELSE 0 END)
                    AS `latest_covered_count`
            FROM `tw_equity_universe` AS u
            LEFT JOIN (
                SELECT DISTINCT `ticker`
                FROM `taiwan_chip_snapshots`
                WHERE `snapshot_date`=%s
                  AND `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
            ) AS latest_chips ON latest_chips.`ticker` = u.`ticker`
            WHERE u.`is_active`=1
              AND u.`is_etf`=0
              AND u.`symbol` REGEXP '^[0-9]{{4}}$'
            """,
            (latest_date, *OFFICIAL_TAIWAN_CHIP_SOURCES),
        )
        payload = dict(row or {})
        universe_count = int(payload.get("universe_count") or 0)
        latest_covered_count = int(payload.get("latest_covered_count") or 0)
        payload["latest_date"] = latest_date
        payload["resolved_date"] = latest_date
        payload["universe_count"] = universe_count
        payload["latest_covered_count"] = latest_covered_count
        payload["coverage_pct"] = (
            round(latest_covered_count / universe_count * 100.0, 2) if universe_count else 0.0
        )
        payload["row_count"] = await self.get_taiwan_chip_snapshot_count(latest_date)
        payload["source_counts"] = await self.get_taiwan_chip_snapshot_source_counts(latest_date)
        return payload

    async def list_taiwan_chip_snapshots_many(self, tickers, limit=20, end_date=None, known_before=None):
        grouped = {ticker: [] for ticker in dict.fromkeys(tickers)}
        keys = list(grouped)
        for offset in range(0, len(keys), 64):
            queries, params = [], []
            for ticker in keys[offset:offset+64]:
                dated = " AND `snapshot_date`<=%s" if end_date else ""
                known = " AND UNIX_TIMESTAMP(`updated_at`)<=%s" if known_before is not None else ""
                queries.append(f"""(SELECT {TAIWAN_CHIP_LIGHT_COLUMNS}, NULL AS `branch_payload_json`
                    FROM `taiwan_chip_snapshots` WHERE `ticker`=%s{dated}{known}
                    AND `source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})
                    ORDER BY `snapshot_date` DESC, `id` DESC LIMIT %s)""")
                params.extend([ticker, *([end_date] if end_date else []),
                               *([known_before] if known_before is not None else []),
                               *OFFICIAL_TAIWAN_CHIP_SOURCES, max(1, min(limit, 200))])
            for row in await self._fetchall(" UNION ALL ".join(queries), tuple(params)):
                grouped[row["ticker"]].append(_deserialize_taiwan_chip_snapshot(row))
        for rows in grouped.values():
            rows.sort(key=lambda row: (str(row["snapshot_date"]), row["id"]), reverse=True)
        return grouped

    async def list_taiwan_chip_snapshots(
        self,
        ticker: Optional[str] = None,
        limit: int = 30,
        end_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clean_limit = max(1, min(limit, 200))
        filters = ["1=1"]
        params: List[Any] = []
        if ticker:
            filters.append("`ticker`=%s")
            params.append(ticker)
        if end_date:
            filters.append('`snapshot_date`<=%s')
            params.append(end_date)
        filters.append(f"`source` IN ({OFFICIAL_TAIWAN_CHIP_SOURCE_PLACEHOLDERS})")
        rows = await self._fetchall(
            f"""
            SELECT {TAIWAN_CHIP_LIGHT_COLUMNS}, NULL AS `branch_payload_json`
            FROM `taiwan_chip_snapshots`
            WHERE {' AND '.join(filters)}
            ORDER BY `snapshot_date` DESC, `id` DESC
            LIMIT %s
            """,
            tuple(params + list(OFFICIAL_TAIWAN_CHIP_SOURCES) + [clean_limit]),
        )
        return [_deserialize_taiwan_chip_snapshot(item) for item in rows]

    async def upsert_institutional_snapshot(self, payload: Dict[str, Any]) -> None:
        resolved_date = payload.get("resolved_date")
        query_date = payload.get("query_date") or resolved_date
        if not resolved_date or not query_date:
            raise ValueError("Institutional snapshot requires query_date and resolved_date")

        sql = """
            INSERT INTO `institutional_snapshots`
                (`resolved_date`, `query_date`, `payload_json`)
            VALUES (%s, %s, %s)
            AS `incoming`
            ON DUPLICATE KEY UPDATE
                `query_date` = `incoming`.`query_date`,
                `payload_json` = `incoming`.`payload_json`
        """
        params = (
            resolved_date,
            query_date,
            json.dumps(payload, ensure_ascii=False),
        )

        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(sql, params)

    async def upsert_taifex_structured_snapshot(self, payload: Dict[str, Any]) -> Dict[str, int]:
        normalized = _build_taifex_structured_snapshot(payload)
        meta = normalized["meta"]
        resolved_date = meta["resolved_date"]

        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO `taifex_institutional_meta`
                            (`resolved_date`, `query_date`, `previous_date`, `default_futures_commodity`,
                             `default_options_commodity`, `cash_summary_source`, `cash_summary_warning`)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        AS `incoming`
                        ON DUPLICATE KEY UPDATE
                            `query_date`=`incoming`.`query_date`,
                            `previous_date`=`incoming`.`previous_date`,
                            `default_futures_commodity`=`incoming`.`default_futures_commodity`,
                            `default_options_commodity`=`incoming`.`default_options_commodity`,
                            `cash_summary_source`=`incoming`.`cash_summary_source`,
                            `cash_summary_warning`=`incoming`.`cash_summary_warning`
                        """,
                        (
                            meta["resolved_date"],
                            meta["query_date"],
                            meta["previous_date"],
                            meta["default_futures_commodity"],
                            meta["default_options_commodity"],
                            meta["cash_summary_source"],
                            meta["cash_summary_warning"],
                        ),
                    )
                    for table_name in TAIFEX_STRUCTURED_ROW_TABLES:
                        await cur.execute(
                            f"DELETE FROM `{table_name}` WHERE `resolved_date`=%s",
                            (resolved_date,),
                        )

                    if normalized["overview_rows"]:
                        await cur.executemany(
                            """
                            INSERT INTO `taifex_overview_daily`
                                (`resolved_date`, `institution`, `trade_long_futures_volume`,
                                 `trade_long_options_volume`, `trade_long_futures_amount`,
                                 `trade_long_options_amount`, `trade_short_futures_volume`,
                                 `trade_short_options_volume`, `trade_short_futures_amount`,
                                 `trade_short_options_amount`, `trade_net_futures_volume`,
                                 `trade_net_options_volume`, `trade_net_futures_amount`,
                                 `trade_net_options_amount`, `trade_net_futures_volume_change`,
                                 `trade_net_options_volume_change`, `trade_net_futures_amount_change`,
                                 `trade_net_options_amount_change`)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            [
                                (
                                    item["resolved_date"],
                                    item["institution"],
                                    item["trade_long_futures_volume"],
                                    item["trade_long_options_volume"],
                                    item["trade_long_futures_amount"],
                                    item["trade_long_options_amount"],
                                    item["trade_short_futures_volume"],
                                    item["trade_short_options_volume"],
                                    item["trade_short_futures_amount"],
                                    item["trade_short_options_amount"],
                                    item["trade_net_futures_volume"],
                                    item["trade_net_options_volume"],
                                    item["trade_net_futures_amount"],
                                    item["trade_net_options_amount"],
                                    item["trade_net_futures_volume_change"],
                                    item["trade_net_options_volume_change"],
                                    item["trade_net_futures_amount_change"],
                                    item["trade_net_options_amount_change"],
                                )
                                for item in normalized["overview_rows"]
                            ],
                        )

                    if normalized["futures_rows"]:
                        await cur.executemany(
                            """
                            INSERT INTO `taifex_futures_daily`
                                (`resolved_date`, `commodity`, `institution`, `rank`,
                                 `trade_long_volume`, `trade_long_amount`, `trade_short_volume`,
                                 `trade_short_amount`, `trade_net_volume`, `trade_net_amount`,
                                 `oi_long_volume`, `oi_long_amount`, `oi_short_volume`,
                                 `oi_short_amount`, `oi_net_volume`, `oi_net_amount`,
                                 `trade_net_volume_change`, `trade_net_amount_change`,
                                 `oi_net_volume_change`, `oi_net_amount_change`)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            [
                                (
                                    item["resolved_date"],
                                    item["commodity"],
                                    item["institution"],
                                    item["rank"],
                                    item["trade_long_volume"],
                                    item["trade_long_amount"],
                                    item["trade_short_volume"],
                                    item["trade_short_amount"],
                                    item["trade_net_volume"],
                                    item["trade_net_amount"],
                                    item["oi_long_volume"],
                                    item["oi_long_amount"],
                                    item["oi_short_volume"],
                                    item["oi_short_amount"],
                                    item["oi_net_volume"],
                                    item["oi_net_amount"],
                                    item["trade_net_volume_change"],
                                    item["trade_net_amount_change"],
                                    item["oi_net_volume_change"],
                                    item["oi_net_amount_change"],
                                )
                                for item in normalized["futures_rows"]
                            ],
                        )

                    if normalized["options_rows"]:
                        await cur.executemany(
                            """
                            INSERT INTO `taifex_options_daily`
                                (`resolved_date`, `commodity`, `institution`, `rank`,
                                 `trade_long_volume`, `trade_long_amount`, `trade_short_volume`,
                                 `trade_short_amount`, `trade_net_volume`, `trade_net_amount`,
                                 `oi_long_volume`, `oi_long_amount`, `oi_short_volume`,
                                 `oi_short_amount`, `oi_net_volume`, `oi_net_amount`,
                                 `trade_net_volume_change`, `trade_net_amount_change`,
                                 `oi_net_volume_change`, `oi_net_amount_change`)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            [
                                (
                                    item["resolved_date"],
                                    item["commodity"],
                                    item["institution"],
                                    item["rank"],
                                    item["trade_long_volume"],
                                    item["trade_long_amount"],
                                    item["trade_short_volume"],
                                    item["trade_short_amount"],
                                    item["trade_net_volume"],
                                    item["trade_net_amount"],
                                    item["oi_long_volume"],
                                    item["oi_long_amount"],
                                    item["oi_short_volume"],
                                    item["oi_short_amount"],
                                    item["oi_net_volume"],
                                    item["oi_net_amount"],
                                    item["trade_net_volume_change"],
                                    item["trade_net_amount_change"],
                                    item["oi_net_volume_change"],
                                    item["oi_net_amount_change"],
                                )
                                for item in normalized["options_rows"]
                            ],
                        )

                    if normalized["call_put_rows"]:
                        await cur.executemany(
                            """
                            INSERT INTO `taifex_call_put_daily`
                                (`resolved_date`, `commodity`, `option_side`, `institution`, `rank`,
                                 `trade_buy_volume`, `trade_buy_amount`, `trade_sell_volume`,
                                 `trade_sell_amount`, `trade_net_volume`, `trade_net_amount`,
                                 `oi_buy_volume`, `oi_buy_amount`, `oi_sell_volume`,
                                 `oi_sell_amount`, `oi_net_volume`, `oi_net_amount`,
                                 `trade_net_volume_change`, `trade_net_amount_change`,
                                 `oi_net_volume_change`, `oi_net_amount_change`)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            [
                                (
                                    item["resolved_date"],
                                    item["commodity"],
                                    item["option_side"],
                                    item["institution"],
                                    item["rank"],
                                    item["trade_buy_volume"],
                                    item["trade_buy_amount"],
                                    item["trade_sell_volume"],
                                    item["trade_sell_amount"],
                                    item["trade_net_volume"],
                                    item["trade_net_amount"],
                                    item["oi_buy_volume"],
                                    item["oi_buy_amount"],
                                    item["oi_sell_volume"],
                                    item["oi_sell_amount"],
                                    item["oi_net_volume"],
                                    item["oi_net_amount"],
                                    item["trade_net_volume_change"],
                                    item["trade_net_amount_change"],
                                    item["oi_net_volume_change"],
                                    item["oi_net_amount_change"],
                                )
                                for item in normalized["call_put_rows"]
                            ],
                        )

                    if normalized["cash_summary_rows"]:
                        await cur.executemany(
                            """
                            INSERT INTO `taifex_cash_summary_daily`
                                (`resolved_date`, `institution`, `buy_amount`, `sell_amount`,
                                 `net_amount`, `net_amount_change`)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            [
                                (
                                    item["resolved_date"],
                                    item["institution"],
                                    item["buy_amount"],
                                    item["sell_amount"],
                                    item["net_amount"],
                                    item["net_amount_change"],
                                )
                                for item in normalized["cash_summary_rows"]
                            ],
                        )

        return {
            "overview_rows": len(normalized["overview_rows"]),
            "futures_rows": len(normalized["futures_rows"]),
            "options_rows": len(normalized["options_rows"]),
            "call_put_rows": len(normalized["call_put_rows"]),
            "cash_summary_rows": len(normalized["cash_summary_rows"]),
        }

    async def get_institutional_snapshot(self, target_date: Optional[date] = None) -> Optional[Dict[str, Any]]:
        if target_date:
            sql = """
                SELECT `resolved_date`, `query_date`, `payload_json`
                FROM `institutional_snapshots`
                WHERE `resolved_date`<=%s
                ORDER BY `resolved_date` DESC
                LIMIT 1
            """
            params = (target_date.isoformat(),)
        else:
            sql = """
                SELECT `resolved_date`, `query_date`, `payload_json`
                FROM `institutional_snapshots`
                ORDER BY `resolved_date` DESC
                LIMIT 1
            """
            params = ()

        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, params)
                row = await cur.fetchone()
        return _deserialize_institutional_snapshot(row)

    async def get_institutional_snapshot_exact(self, target_date: date) -> Optional[Dict[str, Any]]:
        sql = """
            SELECT `resolved_date`, `query_date`, `payload_json`
            FROM `institutional_snapshots`
            WHERE `resolved_date`=%s
            LIMIT 1
        """
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, (target_date.isoformat(),))
                row = await cur.fetchone()
        return _deserialize_institutional_snapshot(row)

    async def get_institutional_snapshots(self, target_date: date, limit: int) -> List[Dict[str, Any]]:
        if limit <= 0:
            return []

        sql = """
            SELECT `resolved_date`, `query_date`, `payload_json`
            FROM `institutional_snapshots`
            WHERE `resolved_date`<=%s
            ORDER BY `resolved_date` DESC
            LIMIT %s
        """
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, (target_date.isoformat(), limit))
                rows = await cur.fetchall()

        snapshots = [
            snapshot
            for snapshot in (
                _deserialize_institutional_snapshot(row)
                for row in rows
            )
            if snapshot
        ]
        snapshots.reverse()
        return snapshots

    async def list_institutional_snapshot_payloads(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        filters = ["1=1"]
        params: List[Any] = []
        normalized_start = _normalize_taifex_date(start_date)
        normalized_end = _normalize_taifex_date(end_date)
        if normalized_start:
            filters.append("`resolved_date`>=%s")
            params.append(normalized_start)
        if normalized_end:
            filters.append("`resolved_date`<=%s")
            params.append(normalized_end)

        sql = f"""
            SELECT `resolved_date`, `query_date`, `payload_json`
            FROM `institutional_snapshots`
            WHERE {' AND '.join(filters)}
            ORDER BY `resolved_date` ASC
        """
        if limit and limit > 0:
            sql += " LIMIT %s"
            params.append(int(limit))

        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, tuple(params))
                rows = await cur.fetchall()
        return [
            snapshot
            for snapshot in (_deserialize_institutional_snapshot(row) for row in rows)
            if snapshot
        ]

    async def get_taifex_structured_snapshot_counts(self, resolved_date: str | date) -> Dict[str, int]:
        normalized_date = _normalize_taifex_date(resolved_date)
        if not normalized_date:
            raise ValueError("resolved_date is required")

        counts: Dict[str, int] = {}
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                for table_name in ("taifex_institutional_meta", *TAIFEX_STRUCTURED_ROW_TABLES):
                    await cur.execute(
                        f"SELECT COUNT(*) AS `row_count` FROM `{table_name}` WHERE `resolved_date`=%s",
                        (normalized_date,),
                    )
                    row = await cur.fetchone()
                    counts[table_name] = int((row or {}).get("row_count") or 0)
        return counts

    async def _load_taifex_structured_snapshots_from_meta_rows(
        self,
        meta_rows: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        if not meta_rows:
            return []

        resolved_dates = [
            _date_to_iso(item.get("resolved_date"))
            for item in meta_rows
            if _date_to_iso(item.get("resolved_date"))
        ]
        if not resolved_dates:
            return []

        placeholders = ", ".join(["%s"] * len(resolved_dates))
        params = tuple(resolved_dates)
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(
                    f"""
                    SELECT *
                    FROM `taifex_overview_daily`
                    WHERE `resolved_date` IN ({placeholders})
                    ORDER BY `resolved_date` ASC, `institution` ASC
                    """,
                    params,
                )
                overview_rows = await cur.fetchall()

                await cur.execute(
                    f"""
                    SELECT *
                    FROM `taifex_futures_daily`
                    WHERE `resolved_date` IN ({placeholders})
                    ORDER BY `resolved_date` ASC, `rank` ASC, `commodity` ASC, `institution` ASC
                    """,
                    params,
                )
                futures_rows = await cur.fetchall()

                await cur.execute(
                    f"""
                    SELECT *
                    FROM `taifex_options_daily`
                    WHERE `resolved_date` IN ({placeholders})
                    ORDER BY `resolved_date` ASC, `rank` ASC, `commodity` ASC, `institution` ASC
                    """,
                    params,
                )
                options_rows = await cur.fetchall()

                await cur.execute(
                    f"""
                    SELECT *
                    FROM `taifex_call_put_daily`
                    WHERE `resolved_date` IN ({placeholders})
                    ORDER BY `resolved_date` ASC, `rank` ASC, `commodity` ASC, `option_side` ASC, `institution` ASC
                    """,
                    params,
                )
                call_put_rows = await cur.fetchall()

                await cur.execute(
                    f"""
                    SELECT *
                    FROM `taifex_cash_summary_daily`
                    WHERE `resolved_date` IN ({placeholders})
                    ORDER BY `resolved_date` ASC, `institution` ASC
                    """,
                    params,
                )
                cash_summary_rows = await cur.fetchall()

        overview_map = _group_taifex_rows_by_resolved_date(overview_rows)
        futures_map = _group_taifex_rows_by_resolved_date(futures_rows)
        options_map = _group_taifex_rows_by_resolved_date(options_rows)
        call_put_map = _group_taifex_rows_by_resolved_date(call_put_rows)
        cash_summary_map = _group_taifex_rows_by_resolved_date(cash_summary_rows)

        snapshots: List[Dict[str, Any]] = []
        for meta_row in meta_rows:
            resolved_date = _date_to_iso(meta_row.get("resolved_date"))
            if not resolved_date:
                continue
            snapshots.append(
                _build_taifex_snapshot_payload_from_tables(
                    meta_row,
                    overview_map.get(resolved_date, []),
                    futures_map.get(resolved_date, []),
                    options_map.get(resolved_date, []),
                    call_put_map.get(resolved_date, []),
                    cash_summary_map.get(resolved_date, []),
                )
            )
        return snapshots

    async def get_taifex_structured_snapshot(self, target_date: Optional[date] = None) -> Optional[Dict[str, Any]]:
        if target_date:
            sql = """
                SELECT *
                FROM `taifex_institutional_meta`
                WHERE `resolved_date`<=%s
                ORDER BY `resolved_date` DESC
                LIMIT 1
            """
            params = (target_date.isoformat(),)
        else:
            sql = """
                SELECT *
                FROM `taifex_institutional_meta`
                ORDER BY `resolved_date` DESC
                LIMIT 1
            """
            params = ()

        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, params)
                meta_row = await cur.fetchone()
        snapshots = await self._load_taifex_structured_snapshots_from_meta_rows([meta_row] if meta_row else [])
        return snapshots[0] if snapshots else None

    async def get_taifex_structured_snapshot_exact(self, target_date: date) -> Optional[Dict[str, Any]]:
        sql = """
            SELECT *
            FROM `taifex_institutional_meta`
            WHERE `resolved_date`=%s
            LIMIT 1
        """
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, (target_date.isoformat(),))
                meta_row = await cur.fetchone()
        snapshots = await self._load_taifex_structured_snapshots_from_meta_rows([meta_row] if meta_row else [])
        return snapshots[0] if snapshots else None

    async def get_taifex_structured_snapshots(self, target_date: date, limit: int) -> List[Dict[str, Any]]:
        if limit <= 0:
            return []

        sql = """
            SELECT *
            FROM `taifex_institutional_meta`
            WHERE `resolved_date`<=%s
            ORDER BY `resolved_date` DESC
            LIMIT %s
        """
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, (target_date.isoformat(), limit))
                meta_rows = await cur.fetchall()

        snapshots = await self._load_taifex_structured_snapshots_from_meta_rows(meta_rows)
        snapshots.sort(key=lambda item: str(item.get("resolved_date") or ""))
        return snapshots

    async def list_taifex_structured_rows(
        self,
        section: str,
        *,
        resolved_date: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        commodity: Optional[str] = None,
        institution: Optional[str] = None,
        option_side: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        normalized_section = str(section or "").strip().lower()
        table_name = TAIFEX_STRUCTURED_SECTION_TABLES.get(normalized_section)
        if not table_name:
            raise ValueError(f"Unsupported TAIFEX structured section: {section}")

        clean_limit = max(1, min(int(limit or 200), 1000))
        supported_filters = TAIFEX_STRUCTURED_SECTION_FILTERS[normalized_section]
        filters = ["1=1"]
        params: List[Any] = []

        normalized_resolved = _normalize_taifex_date(resolved_date)
        normalized_start = _normalize_taifex_date(start_date)
        normalized_end = _normalize_taifex_date(end_date)
        normalized_commodity = _normalize_taifex_text(commodity, 64)
        normalized_institution = _normalize_taifex_text(institution, 64)
        normalized_option_side = _normalize_taifex_text(option_side, 16)

        if normalized_resolved:
            if "resolved_date" not in supported_filters:
                raise ValueError(f"section '{normalized_section}' does not support resolved_date filtering")
            filters.append("`resolved_date`=%s")
            params.append(normalized_resolved)
        else:
            if normalized_start:
                if "resolved_date" not in supported_filters:
                    raise ValueError(f"section '{normalized_section}' does not support date range filtering")
                filters.append("`resolved_date`>=%s")
                params.append(normalized_start)
            if normalized_end:
                if "resolved_date" not in supported_filters:
                    raise ValueError(f"section '{normalized_section}' does not support date range filtering")
                filters.append("`resolved_date`<=%s")
                params.append(normalized_end)

        if normalized_commodity:
            if "commodity" not in supported_filters:
                raise ValueError(f"section '{normalized_section}' does not support commodity filtering")
            filters.append("`commodity`=%s")
            params.append(normalized_commodity)

        if normalized_institution:
            if "institution" not in supported_filters:
                raise ValueError(f"section '{normalized_section}' does not support institution filtering")
            filters.append("`institution`=%s")
            params.append(normalized_institution)

        if normalized_option_side:
            if "option_side" not in supported_filters:
                raise ValueError(f"section '{normalized_section}' does not support option_side filtering")
            filters.append("`option_side`=%s")
            params.append(normalized_option_side)

        rows = await self._fetchall(
            f"""
            SELECT *
            FROM `{table_name}`
            WHERE {' AND '.join(filters)}
            ORDER BY {TAIFEX_STRUCTURED_SECTION_ORDER[normalized_section]}
            LIMIT %s
            """,
            tuple(params + [clean_limit]),
        )
        return [
            item
            for item in (_serialize_taifex_query_row(row) for row in rows)
            if item
        ]

