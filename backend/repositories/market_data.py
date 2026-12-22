import asyncio
from typing import Any, Dict, List, Optional
from database.helpers import *
from database.core import DEFAULT_OWNER_ID
from quote_session import quote_event_time, quote_session
from stock_bar_time import instant, stock_minutes, normalized, query_bounds, select_range

def _ohlcv_updates(ticker, interval, rows):
    # Futures candles are cumulative within one minute. A delayed websocket
    # revision must not roll back a fuller candle already reconciled by REST.
    # Decide atomically against the stored row, not a pre-write SELECT. Keep
    # volume last because MySQL evaluates the assignments from left to right.
    columns = ("open", "high", "low", "close", "adj_close", "price_basis", "source", "volume")
    guarded = False
    if interval == "1m" and not stock_minutes(ticker, interval) and any(
        row.get("source") == "fubon_neo_ws" for row in rows
    ):
        from fubon_symbols import is_exact_futopt_contract, is_futopt_base_alias
        guarded = is_exact_futopt_contract(ticker) or is_futopt_base_alias(ticker)
    parts = []
    for column in columns:
        incoming = f"`incoming`.`{column}`"
        if guarded:
            incoming = (
                "IF(`incoming`.`source` = 'fubon_neo_ws' AND "
                "`ohlcv`.`source` IN ('fubon_neo','fubon_neo_ws') AND "
                "`incoming`.`volume` <= `ohlcv`.`volume`, "
                f"`ohlcv`.`{column}`, {incoming})"
            )
        parts.append(f"`{column}` = {incoming}")
    return ", ".join(parts)


class MarketDataMixin:
    @staticmethod
    def _normalized_tickers(tickers) -> List[str]:
        return list(dict.fromkeys(
            str(ticker or "").strip().upper()
            for ticker in tickers or []
            if str(ticker or "").strip()
        ))

    async def upsert_ohlcv_batch(self, ticker: str, rows: List[Dict], interval: str = "1d") -> int:
        if not rows:
            return 0
        if stock_minutes(ticker, interval):
            rows = normalized(rows)

        sql = f"""
            INSERT INTO `ohlcv`
                (`ticker`, `date`, `interval`, `open`, `high`, `low`, `close`, `volume`, `adj_close`, `source`, `price_basis`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            AS `incoming`
            ON DUPLICATE KEY UPDATE
                {_ohlcv_updates(ticker, interval, rows)}
        """
        params = [
            (
                ticker,
                row["date"],
                interval,
                row["open"],
                row["high"],
                row["low"],
                row["close"],
                row.get("volume", 0),
                row.get("adj_close"),
                row.get("source", "yahoo_finance"),
                row.get("price_basis") if row.get("price_basis") in ("adjusted", "unadjusted") else None,
            )
            for row in rows
        ]

        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.executemany(sql, params)
        return len(rows)

    async def delete_ohlcv_range(
        self,
        ticker: str,
        interval: str = "1d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> int:
        conditions = ["`ticker`=%s", "`interval`=%s"]
        params: List = [ticker, interval]

        if start_date:
            conditions.append("`date`>=%s")
            params.append(start_date)
        if end_date:
            conditions.append("`date`<=%s")
            params.append(end_date)

        sql = f"DELETE FROM `ohlcv` WHERE {' AND '.join(conditions)}"
        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(sql, tuple(params))
                    return cur.rowcount

    async def get_ohlcv(
        self,
        ticker: str,
        period: str = "1y",
        interval: str = "1d",
        *,
        since: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict]:
        period_start = _period_to_date(period)
        lower_bound = since or period_start
        if stock_minutes(ticker, interval):
            from datetime import datetime, timedelta
            from stock_bar_time import TZ

            end = (datetime.now(TZ) + timedelta(days=1)).isoformat()
            if limit is not None:
                return await self._get_recent_stock_minutes(ticker, lower_bound, end, interval, max(1, min(int(limit), 5000)))
            return await self.get_ohlcv_range(ticker, lower_bound, end, interval)
        select_sql = """
            SELECT `date`, `open`, `high`, `low`, `close`, `volume`, `adj_close`, `source`, `updated_at`
            FROM `ohlcv`
            WHERE `ticker`=%s AND `interval`=%s AND `date`>=%s
        """
        params: tuple = (ticker, interval, lower_bound)
        if limit is not None:
            clean_limit = max(1, min(int(limit), 5000))
            sql = f"""
                SELECT * FROM ({select_sql} ORDER BY `date` DESC LIMIT %s) AS `bounded`
                ORDER BY `date` ASC
            """
            params = (*params, clean_limit)
        else:
            sql = f"{select_sql} ORDER BY `date` ASC"
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, params)
                rows = await cur.fetchall()
        return list(rows)

    async def _get_recent_stock_minutes(self, ticker, start, end, interval, limit):
        from datetime import date, timedelta

        start_date, end_date, low, high = query_bounds(start, end)
        batch_size = max(512, limit)
        sql = """
            SELECT `date`, `open`, `high`, `low`, `close`, `volume`, `adj_close`, `source`, `updated_at`
            FROM `ohlcv`
            WHERE `ticker`=%s AND `interval`=%s AND `date`>=%s AND `date` {upper_bound}
            ORDER BY `date` DESC LIMIT %s
        """
        # Stored timestamps include legacy offsets. Keep scanning until no
        # unseen key can map into the returned minutes (including duplicates).
        groups = {}
        comparator = "<=%s"
        while True:
            rows = await self._fetchall(sql.format(upper_bound=comparator),
                                        (ticker, interval, start_date, end_date, batch_size))
            for row in rows:
                stamp = instant(row["date"])
                if low <= stamp <= high:
                    groups.setdefault(stamp, []).append(row)
            latest = sorted(groups)[-limit:]
            if len(rows) < batch_size:
                break
            end_date = rows[-1]["date"]
            comparator = "<%s"
            # Any ISO offset is under 24h; converting to Taipei adds at
            # most another 8h. Once two whole intervening dates separate
            # the frontier from our result, none of its aliases can remain.
            last_raw_day = date.fromisoformat(str(end_date)[:10])
            if len(latest) == limit and (latest[0].date() - last_raw_day) >= timedelta(days=3):
                break
        return normalized([row for stamp in latest for row in groups[stamp]])

    async def get_ohlcv_range(
        self,
        ticker: str,
        start_date: str,
        end_date: str,
        interval: str = "1d",
    ) -> List[Dict]:
        minute = stock_minutes(ticker, interval)
        if minute:
            start_date, end_date, low, high = query_bounds(start_date, end_date)
        sql = """
            SELECT `date`, `open`, `high`, `low`, `close`, `volume`, `adj_close`, `source`, `updated_at`
            FROM `ohlcv`
            WHERE `ticker`=%s AND `interval`=%s AND `date`>=%s AND `date`<=%s
            ORDER BY `date` ASC
        """
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, (ticker, interval, start_date, end_date))
                rows = await cur.fetchall()
        return select_range(rows, low, high) if minute else list(rows)

    async def get_latest_ohlcv(self, ticker: str, interval: str = "1d") -> Optional[Dict]:
        sql = """
            SELECT *
            FROM `ohlcv`
            WHERE `ticker`=%s AND `interval`=%s
            ORDER BY `date` DESC
            LIMIT 1
        """
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, (ticker, interval))
                return await cur.fetchone()

    async def get_recent_ohlcv_many(
        self,
        tickers,
        interval: str = "1d",
        per_ticker_limit: int = 2,
    ) -> Dict[str, List[Dict]]:
        normalized = self._normalized_tickers(tickers)
        if not normalized:
            return {}
        clean_limit = max(1, min(int(per_ticker_limit), 10))
        # A window function over the 1-minute OHLCV table scans too many rows.
        # Each UNION branch can use the ticker/interval/date index and still
        # returns the whole watchlist in one database round trip.
        rows = []
        for start in range(0, len(normalized), 100):
            batch = normalized[start:start + 100]
            branches = [
                "(SELECT * FROM `ohlcv` WHERE `ticker`=%s AND `interval`=%s ORDER BY `date` DESC LIMIT %s)"
                for _ in batch
            ]
            params = tuple(
                value
                for ticker in batch
                for value in (ticker, interval, clean_limit)
            )
            rows.extend(await self._fetchall(
                f"""
                SELECT *
                FROM ({' UNION ALL '.join(branches)}) AS `recent`
                ORDER BY `ticker`, `date` DESC
                """,
                params,
            ))
        grouped: Dict[str, List[Dict]] = {ticker: [] for ticker in normalized}
        for row in rows:
            item = dict(row)
            grouped.setdefault(str(item.get("ticker") or "").upper(), []).append(item)
        return grouped

    async def get_latest_ohlcv_many(self, tickers, interval: str = "1d") -> Dict[str, Dict]:
        tickers = self._normalized_tickers(tickers)
        if interval == '1d' and len(tickers) >= 512:
            # MySQL can skip to the end of each ticker/interval index group.
            # Only join full bar payloads for the selected latest rows.
            placeholders = ','.join(['%s']*len(tickers))
            rows = await self._fetchall(f"""SELECT o.* FROM (
                SELECT ticker, MAX(date) AS latest_date FROM ohlcv
                WHERE `interval`=%s GROUP BY ticker, `interval`
            ) AS latest JOIN ohlcv o
              ON o.ticker=latest.ticker AND o.date=latest.latest_date AND o.`interval`=%s
            WHERE latest.ticker IN ({placeholders})""", (interval, interval, *tickers))
            return {row['ticker']: dict(row) for row in rows}
        grouped = await self.get_recent_ohlcv_many(tickers, interval=interval, per_ticker_limit=1)
        return {ticker: rows[0] for ticker, rows in grouped.items() if rows}

    async def get_prev_close(self, ticker: str) -> Optional[float]:
        sql = """
            SELECT `close`
            FROM `ohlcv`
            WHERE `ticker`=%s AND `interval`='1d'
            ORDER BY `date` DESC
            LIMIT 1 OFFSET 1
        """
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, (ticker,))
                row = await cur.fetchone()
        return row["close"] if row else None

    async def upsert_stock_info(self, ticker: str, info: Dict):
        sql = """
            INSERT INTO `stock_info`
                (`ticker`, `name`, `sector`, `industry`, `market_cap`, `pe_ratio`,
                 `dividend_yield`, `week_52_high`, `week_52_low`, `avg_volume`,
                 `description`, `currency`, `exchange`, `country`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            AS `incoming`
            ON DUPLICATE KEY UPDATE
                `name` = `incoming`.`name`,
                `sector` = `incoming`.`sector`,
                `industry` = `incoming`.`industry`,
                `market_cap` = `incoming`.`market_cap`,
                `pe_ratio` = `incoming`.`pe_ratio`,
                `dividend_yield` = `incoming`.`dividend_yield`,
                `week_52_high` = `incoming`.`week_52_high`,
                `week_52_low` = `incoming`.`week_52_low`,
                `avg_volume` = `incoming`.`avg_volume`,
                `description` = `incoming`.`description`,
                `currency` = `incoming`.`currency`,
                `exchange` = `incoming`.`exchange`,
                `country` = `incoming`.`country`
        """
        params = (
            ticker,
            info.get("longName") or info.get("shortName") or ticker,
            info.get("sector"),
            info.get("industry"),
            info.get("marketCap"),
            info.get("trailingPE"),
            info.get("dividendYield"),
            info.get("fiftyTwoWeekHigh"),
            info.get("fiftyTwoWeekLow"),
            info.get("averageVolume"),
            (info.get("longBusinessSummary") or "")[:500],
            info.get("currency"),
            info.get("exchange"),
            info.get("country"),
        )

        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(sql, params)

    async def get_stock_info(self, ticker: str) -> Optional[Dict]:
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute("SELECT * FROM `stock_info` WHERE `ticker`=%s", (ticker,))
                return await cur.fetchone()

    async def get_stock_info_many(self, tickers) -> Dict[str, Dict]:
        normalized = self._normalized_tickers(tickers)
        if not normalized:
            return {}
        placeholders = ", ".join(["%s"] * len(normalized))
        rows = await self._fetchall(
            f"SELECT * FROM `stock_info` WHERE `ticker` IN ({placeholders})",
            tuple(normalized),
        )
        return {str(row["ticker"]).upper(): row for row in rows}

    async def upsert_tw_equity_universe(self, rows: List[Dict[str, Any]]) -> int:
        if not rows:
            return 0

        sql = """
            INSERT INTO `tw_equity_universe`
                (`ticker`, `symbol`, `market`, `name`, `sector`, `security_type`, `is_etf`,
                 `is_active`, `source`, `latest_snapshot_date`, `last_seen_at`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
            AS `incoming`
            ON DUPLICATE KEY UPDATE
                `symbol`=`incoming`.`symbol`,
                `market`=`incoming`.`market`,
                `name`=`incoming`.`name`,
                `sector`=`incoming`.`sector`,
                `security_type`=`incoming`.`security_type`,
                `is_etf`=`incoming`.`is_etf`,
                `is_active`=`incoming`.`is_active`,
                `source`=`incoming`.`source`,
                `latest_snapshot_date`=`incoming`.`latest_snapshot_date`,
                `last_seen_at`=NOW()
        """
        params = [
            (
                row["ticker"],
                row.get("symbol") or str(row["ticker"]).split(".", 1)[0],
                row.get("market") or "TSE",
                row.get("name"),
                row.get("sector"),
                row.get("security_type"),
                1 if row.get("is_etf") else 0,
                1 if row.get("is_active", True) else 0,
                row.get("source") or "fubon_neo",
                row.get("latest_snapshot_date"),
            )
            for row in rows
            if row.get("ticker")
        ]
        if not params:
            return 0
        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.executemany(sql, params)
        return len(params)

    async def deactivate_stale_tw_equities(self, snapshot_date: str) -> int:
        return await self._execute(
            """
            UPDATE `tw_equity_universe`
            SET `is_active`=0
            WHERE `source`='fubon_neo'
              AND (`latest_snapshot_date` IS NULL OR `latest_snapshot_date`<>%s)
            """,
            (snapshot_date,),
        )

    async def list_tw_equity_universe(
        self,
        *,
        active_only: bool = True,
        include_etf: bool = True,
        markets: Optional[List[str]] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        conditions: List[str] = []
        params: List[Any] = []
        if active_only:
            conditions.append("`is_active`=1")
        if not include_etf:
            conditions.append("`is_etf`=0")
        if markets:
            clean_markets = [str(item).strip().upper() for item in markets if str(item or "").strip()]
            if clean_markets:
                placeholders = ", ".join(["%s"] * len(clean_markets))
                conditions.append(f"`market` IN ({placeholders})")
                params.extend(clean_markets)
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        limit_clause = ""
        if limit is not None:
            limit_clause = "LIMIT %s"
            params.append(max(1, min(int(limit), 10000)))
        return await self._fetchall(
            f"""
            SELECT *
            FROM `tw_equity_universe`
            {where_clause}
            ORDER BY `market` ASC, `ticker` ASC
            {limit_clause}
            """,
            tuple(params),
        )

    async def record_tw_history_sync_status(
        self,
        *,
        ticker: str,
        interval: str,
        status: str,
        requested_start_date: Optional[str] = None,
        requested_end_date: Optional[str] = None,
        last_success_date: Optional[str] = None,
        rows_synced: int = 0,
        error: Optional[str] = None,
        source: str = "fubon_neo",
    ) -> Dict[str, Any]:
        await self._execute(
            """
            INSERT INTO `tw_history_sync_status`
                (`ticker`, `interval`, `status`, `requested_start_date`, `requested_end_date`,
                 `last_success_date`, `last_attempt_at`, `last_success_at`, `rows_synced_total`,
                 `last_rows_synced`, `attempts`, `last_error`, `source`)
            VALUES (%s, %s, %s, %s, %s, %s, NOW(), IF(%s='success', NOW(), NULL), %s, %s, 1, %s, %s)
            AS `incoming`
            ON DUPLICATE KEY UPDATE
                `status`=`incoming`.`status`,
                `requested_start_date`=`incoming`.`requested_start_date`,
                `requested_end_date`=`incoming`.`requested_end_date`,
                `last_success_date`=IF(
                    `incoming`.`last_success_date` IS NULL,
                    `tw_history_sync_status`.`last_success_date`,
                    `incoming`.`last_success_date`
                ),
                `last_attempt_at`=NOW(),
                `last_success_at`=IF(`incoming`.`status`='success', NOW(), `tw_history_sync_status`.`last_success_at`),
                `rows_synced_total`=`tw_history_sync_status`.`rows_synced_total` + `incoming`.`last_rows_synced`,
                `last_rows_synced`=`incoming`.`last_rows_synced`,
                `attempts`=`tw_history_sync_status`.`attempts` + 1,
                `last_error`=IF(`incoming`.`status`='success', NULL, `incoming`.`last_error`),
                `source`=`incoming`.`source`
            """,
            (
                ticker,
                interval,
                status,
                requested_start_date,
                requested_end_date,
                last_success_date,
                status,
                max(0, int(rows_synced or 0)),
                max(0, int(rows_synced or 0)),
                error[:2000] if error else None,
                source,
            ),
        )
        return await self.get_tw_history_sync_status(ticker, interval) or {
            "ticker": ticker,
            "interval": interval,
            "status": status,
        }

    async def get_tw_history_sync_status(self, ticker: str, interval: str = "1d") -> Optional[Dict[str, Any]]:
        return await self._fetchone(
            """
            SELECT *
            FROM `tw_history_sync_status`
            WHERE `ticker`=%s AND `interval`=%s
            LIMIT 1
            """,
            (ticker, interval),
        )

    async def list_tw_history_sync_status(
        self,
        *,
        interval: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        conditions: List[str] = []
        params: List[Any] = []
        if interval:
            conditions.append("`interval`=%s")
            params.append(interval)
        if status:
            conditions.append("`status`=%s")
            params.append(status)
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(max(1, min(int(limit or 500), 5000)))
        return await self._fetchall(
            f"""
            SELECT *
            FROM `tw_history_sync_status`
            {where_clause}
            ORDER BY `updated_at` DESC, `ticker` ASC
            LIMIT %s
            """,
            tuple(params),
        )

    async def get_tw_universe_coverage(self, interval: str = "1d", *, include_row_count: bool = True) -> Dict[str, Any]:
        # Screener only needs the active roster and its latest-date coverage.
        # Callers of the full endpoint retain the exact historical row count.
        if not include_row_count:
            row = await self._fetchone("""
                SELECT COUNT(*) AS universe_count, COUNT(latest.latest_date) AS covered_count,
                       MIN(latest.latest_date) AS oldest_latest_date, MAX(latest.latest_date) AS newest_latest_date,
                       NULL AS ohlcv_rows
                FROM tw_equity_universe u LEFT JOIN (
                    SELECT ticker, MAX(date) AS latest_date FROM ohlcv WHERE `interval`=%s
                    GROUP BY ticker, `interval`
                ) latest ON latest.ticker=u.ticker
                WHERE u.is_active=1
                """, (interval,))
        else:
            row = await self._fetchone(
                """
                SELECT
                    COUNT(*) AS `universe_count`,
                    SUM(CASE WHEN latest.`row_count` > 0 THEN 1 ELSE 0 END) AS `covered_count`,
                    MIN(latest.`latest_date`) AS `oldest_latest_date`,
                    MAX(latest.`latest_date`) AS `newest_latest_date`,
                    SUM(COALESCE(latest.`row_count`, 0)) AS `ohlcv_rows`
                FROM (
                    SELECT u.`ticker`, MAX(o.`date`) AS `latest_date`, COUNT(o.`ticker`) AS `row_count`
                    FROM `tw_equity_universe` AS u
                    LEFT JOIN `ohlcv` AS o
                        ON o.`ticker` = u.`ticker` AND o.`interval`=%s
                    WHERE u.`is_active`=1
                    GROUP BY u.`ticker`
                ) AS latest
                """,
                (interval,),
            )
        payload = dict(row or {})
        universe_count = int(payload.get("universe_count") or 0)
        covered_count = int(payload.get("covered_count") or 0)
        payload["universe_count"] = universe_count
        payload["covered_count"] = covered_count
        payload["coverage_pct"] = round(covered_count / universe_count * 100.0, 2) if universe_count else 0.0
        payload["interval"] = interval
        return payload

    async def get_ohlcv_on_date_many(self, tickers, target_date: str, interval: str = "1d") -> Dict[str, Dict]:
        from datetime import date, timedelta
        day = date.fromisoformat(target_date)
        end = (day + timedelta(days=1)).isoformat()
        normalized = self._normalized_tickers(tickers)
        rows = []
        for start in range(0, len(normalized), 100):
            batch = normalized[start:start + 100]
            placeholders = ','.join('%s' for _ in batch)
            rows.extend(await self._fetchall(
                f"SELECT * FROM ohlcv WHERE ticker IN ({placeholders}) AND `interval`=%s AND date >= %s AND date < %s",
                (*batch, interval, day.isoformat(), end)))
        # Duplicate timestamps within a daily session are not a complete daily bar.
        grouped = {}
        duplicates = set()
        for row in rows:
            ticker = row['ticker']
            if ticker in grouped: duplicates.add(ticker)
            grouped[ticker] = row
        return {ticker: row for ticker, row in grouped.items() if ticker not in duplicates}

    async def get_tw_day_exclusions(self, tickers, target_date, valid_tickers=()):
        from trading_status import classify_exclusions, LABELS
        from daily_data_quality import verified_no_trade_tickers
        from collections import Counter
        read_day = getattr(self, 'get_security_status_events_for_day', None)
        if callable(read_day):
            events = await read_day(target_date)
        else:
            read_events = getattr(self, 'get_security_status_events', None)
            events = await read_events() if callable(read_events) else []
        excluded, conflicts = classify_exclusions(tickers,events,target_date,valid_tickers)
        archives = await self._fetchall(
            'SELECT market,snapshot_date,payload_json FROM fubon_market_snapshots WHERE snapshot_date=%s',
            (target_date,))
        no_trade = verified_no_trade_tickers(archives,target_date) & (set(tickers)-set(valid_tickers)-set(excluded))
        status_tickers = sorted(excluded)
        for t in no_trade:
            excluded[t] = {'ticker':t,'reason':'no_trade','label':LABELS['no_trade'],
                           'source':'fubon_close_snapshot','effective_from':target_date,'effective_to':target_date}
        read_health = getattr(self, 'get_security_status_health', None)
        return {'exclusions': sorted(excluded.values(),key=lambda r:r['ticker']),
                'exclusion_counts': dict(Counter(e['reason'] for e in excluded.values())),
                'status_excluded_tickers':status_tickers, 'status_excluded_count':len(status_tickers),
                'verified_no_trade_tickers':sorted(no_trade), 'verified_no_trade_count':len(no_trade),
                'status_conflicts':conflicts,
                'status_sources': await read_health() if callable(read_health) else []}

    async def get_tw_analysis_kline_coverage(self, interval: str = "1d", target_date: Optional[str] = None) -> Dict[str, Any]:
        universe = await self.list_tw_equity_universe(
            # Current snapshot membership is not historical listing evidence.
            # Keep inactive/unknown names until dated official evidence excludes them.
            active_only=not bool(target_date),
            include_etf=False,
            limit=5000,
        )
        analysis_tickers = [
            str(row.get("ticker") or "").strip().upper()
            for row in universe
            if len(str(row.get("symbol") or "").strip()) == 4
            and str(row.get("symbol") or "").strip().isdigit()
            and str(row.get("ticker") or "").strip()
        ]
        day_rows = None
        if target_date:
            from datetime import date
            target_date = date.fromisoformat(target_date).isoformat()
            latest_by_ticker, day_rows = await asyncio.gather(
                self.get_latest_ohlcv_many(analysis_tickers, interval),
                self.get_ohlcv_on_date_many(analysis_tickers, target_date, interval),
            )
        else:
            latest_by_ticker = await self.get_latest_ohlcv_many(analysis_tickers, interval)
        latest_dates = {
            ticker: str(row.get("date") or "")[:10]
            for ticker, row in latest_by_ticker.items()
            if row.get("date")
        }
        expected_latest_date = max(latest_dates.values(), default=None)
        universe_count = len(analysis_tickers)
        covered_count = len(latest_dates)
        latest_covered_count = (
            sum(1 for latest_date in latest_dates.values() if latest_date == expected_latest_date)
            if expected_latest_date
            else 0
        )
        extras = {}
        if target_date:
            from daily_data_quality import valid_daily_tickers
            valid = valid_daily_tickers(day_rows, target_date)
            expected_latest_date = target_date
            latest_covered_count = len(valid)
            eligibility = await self.get_tw_day_exclusions(analysis_tickers,target_date,valid)
            excluded = {r['ticker'] for r in eligibility['exclusions']}
            valid -= excluded  # A wrong-market alias is not a second valid security.
            latest_covered_count = len(valid)
            required = universe_count - len(excluded)
            extras = {**eligibility, 'target_date': target_date, 'coverage_basis': 'validated_target_date',
                      'universe_basis': 'retained_roster_with_dated_official_exclusions',
                      'missing_tickers': sorted(set(analysis_tickers) - valid),
                      'excluded_count':len(excluded),
                      'required_traded_count': required,
                      'report_ready_coverage_pct': round(len(valid) / required * 100, 2) if required else 0.0,
                      'unresolved_tickers': sorted(set(analysis_tickers) - valid - excluded)}
        return {
            **extras,
            "universe_count": universe_count,
            "covered_count": covered_count,
            "latest_covered_count": latest_covered_count,
            "oldest_latest_date": min(latest_dates.values(), default=None),
            "newest_latest_date": max(latest_dates.values(), default=None),
            "expected_latest_date": expected_latest_date,
            # Counting the entire historical table made this readiness check
            # take tens of seconds. No caller relies on the total row count.
            "ohlcv_rows": None,
            "coverage_pct": (
                round(covered_count / universe_count * 100.0, 2)
                if universe_count
                else 0.0
            ),
            "latest_coverage_pct": (
                round(latest_covered_count / universe_count * 100.0, 2)
                if universe_count
                else 0.0
            ),
            "interval": interval,
        }

    async def list_screenable_tickers(self, limit: int = 400) -> List[Dict[str, Any]]:
        clean_limit = max(1, min(limit, 5000))
        rows = await self._fetchall(
            """
            SELECT
                o.`ticker`,
                o.`date`,
                o.`open`,
                o.`high`,
                o.`low`,
                o.`close`,
                o.`volume`,
                si.`name`,
                si.`sector`,
                si.`industry`,
                si.`market_cap`,
                si.`pe_ratio`,
                si.`dividend_yield`,
                si.`week_52_high`,
                si.`week_52_low`,
                si.`avg_volume`,
                si.`exchange`,
                si.`country`,
                mq.`change_pct` AS `quote_change_pct`,
                mq.`is_delayed` AS `quote_is_delayed`,
                mq.`quote_timestamp`,
                mq.`source` AS `quote_source`
            FROM `ohlcv` AS o
            INNER JOIN (
                SELECT `ticker`, MAX(`date`) AS `latest_date`
                FROM `ohlcv`
                WHERE `interval`='1d'
                GROUP BY `ticker`
            ) AS latest
                ON latest.`ticker` = o.`ticker`
               AND latest.`latest_date` = o.`date`
            LEFT JOIN `stock_info` AS si ON si.`ticker` = o.`ticker`
            LEFT JOIN `market_quotes_latest` AS mq ON mq.`ticker` = o.`ticker`
            WHERE o.`interval`='1d'
            ORDER BY o.`date` DESC, o.`ticker` ASC
            LIMIT %s
            """,
            (clean_limit,),
        )
        return list(rows)

    async def get_recent_ohlcv_rows_many(self, tickers, limit=260, interval="1d", end_date=None, known_before=None):
        """Indexed per-symbol LIMITs in bounded batches; never scan all history."""
        tickers = self._normalized_tickers(tickers)
        grouped = {ticker: [] for ticker in tickers}
        for offset in range(0, len(tickers), 64):
            queries, params = [], []
            for ticker in tickers[offset:offset+64]:
                dated = " AND `date`<=%s" if end_date else ""
                known = " AND UNIX_TIMESTAMP(`updated_at`)<=%s" if known_before is not None else ""
                queries.append(f"""(SELECT `ticker`, `date`, `open`, `high`, `low`, `close`,
                    `volume`, `adj_close`, `source`, `updated_at`,
                    UNIX_TIMESTAMP(`updated_at`) AS `available_epoch` FROM `ohlcv`
                    WHERE `ticker`=%s AND `interval`=%s{dated}{known} ORDER BY `date` DESC LIMIT %s)""")
                params.extend([ticker, interval, *([end_date] if end_date else []),
                               *([known_before] if known_before is not None else []), max(2, min(limit, 1000))])
            rows = await self._fetchall(" UNION ALL ".join(queries), tuple(params))
            for row in rows:
                item = dict(row)
                grouped[item.pop("ticker")].append(item)
        for rows in grouped.values():
            rows.sort(key=lambda row: str(row["date"]))
        return grouped

    async def get_recent_ohlcv_rows(
        self,
        ticker: str,
        limit: int = 260,
        interval: str = "1d",
        end_date: Optional[str] = None,
        known_before: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        clean_limit = max(2, min(limit, 1000))
        dated = ' AND `date`<=%s' if end_date else ''
        known = ' AND UNIX_TIMESTAMP(`updated_at`)<=%s' if known_before is not None else ''
        rows = await self._fetchall(
            f"""
            SELECT `date`, `open`, `high`, `low`, `close`, `volume`, `adj_close`, `source`, `price_basis`, `updated_at`,
                UNIX_TIMESTAMP(`updated_at`) AS `available_epoch`
            FROM `ohlcv`
            WHERE `ticker`=%s AND `interval`=%s{dated}{known}
            ORDER BY `date` DESC
            LIMIT %s
            """,
            (ticker, interval, *((end_date,) if end_date else ()),
             *((known_before,) if known_before is not None else ()), clean_limit),
        )
        return list(reversed(rows))

    async def upsert_market_quote(self, quote: Dict[str, Any]) -> Dict[str, Any]:
        normalized = _normalize_quote_payload(quote)
        stamp = quote_event_time(quote)
        normalized["quote_timestamp"] = stamp.isoformat() if stamp else None
        payload_json = {
            key: value for key, value in normalized.items()
            if value not in (None, "", [])
        }
        if stamp:
            payload_json["_quote_session"] = quote_session(normalized["ticker"], stamp)
            payload_json["_quote_event_us"] = round(stamp.timestamp() * 1_000_000)

        # Keep the compare-and-merge atomic for competing REST and WS writers.
        # Event time in JSON retains microseconds even on legacy DATETIME columns.
        inc, row = "`incoming`", "`market_quotes_latest`"
        def event_us(alias):
            return (
                f"COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT({alias}.`payload_json`, "
                f"'$._quote_event_us')) AS SIGNED), "
                f"TIMESTAMPDIFF(MICROSECOND, '1970-01-01', {alias}.`quote_timestamp`))"
            )

        latest = (
            f"({row}.`quote_timestamp` IS NULL OR "
            f"({inc}.`quote_timestamp` IS NOT NULL AND {event_us(inc)} >= {event_us(row)}))"
        )
        same_session = (
            f"(JSON_EXTRACT({inc}.`payload_json`, '$._quote_session') = "
            f"JSON_EXTRACT({row}.`payload_json`, '$._quote_session') AND "
            f"JSON_EXTRACT({inc}.`payload_json`, '$.source') = "
            f"JSON_EXTRACT({row}.`payload_json`, '$.source'))"
        )
        assignments = [
            f"`{key}`=IF({latest}, {inc}.`{key}`, {row}.`{key}`)"
            for key in ("source", "quote_type", "is_delayed")
        ]
        assignments.extend((
            f"`name`=IF({latest}, COALESCE(NULLIF({inc}.`name`, {inc}.`ticker`), "
            f"{row}.`name`, {inc}.`name`), {row}.`name`)",
            f"`currency`=IF({latest}, COALESCE({inc}.`currency`, {row}.`currency`), {row}.`currency`)",
        ))
        for key in ("price", "open", "prev_close", "change_amount", "change_pct", "volume", "market_cap"):
            new, old = f"{inc}.`{key}`", f"{row}.`{key}`"
            assignments.append(f"`{key}`=IF({latest}, IF({same_session}, COALESCE({new}, {old}), {new}), {old})")
        for key, extreme in (("high", "GREATEST"), ("low", "LEAST")):
            new, old = f"{inc}.`{key}`", f"{row}.`{key}`"
            assignments.append(
                f"`{key}`=CASE WHEN {same_session} THEN "
                f"COALESCE({extreme}({old}, {new}), {new}, {old}) "
                f"WHEN {latest} THEN {new} ELSE {old} END"
            )
        assignments.append(
            f"`payload_json`=IF({latest}, IF({same_session}, "
            f"JSON_MERGE_PATCH({row}.`payload_json`, {inc}.`payload_json`), {inc}.`payload_json`), "
            f"{row}.`payload_json`)"
        )
        # Must be last so the guards above evaluate against the previous event.
        assignments.append(
            f"`quote_timestamp`=COALESCE(GREATEST({row}.`quote_timestamp`, {inc}.`quote_timestamp`), "
            f"{inc}.`quote_timestamp`, {row}.`quote_timestamp`)"
        )
        await self._execute(
            f"""
            INSERT INTO `market_quotes_latest`
                (`ticker`, `source`, `quote_type`, `is_delayed`, `name`, `currency`, `price`,
                 `open`, `high`, `low`, `prev_close`, `change_amount`, `change_pct`,
                 `volume`, `market_cap`, `quote_timestamp`, `payload_json`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            AS `incoming`
            ON DUPLICATE KEY UPDATE {", ".join(assignments)}
            """,
            (
                normalized["ticker"],
                normalized["source"],
                normalized["quote_type"],
                1 if normalized["is_delayed"] else 0,
                normalized["name"],
                normalized["currency"],
                normalized["price"],
                normalized["open"],
                normalized["high"],
                normalized["low"],
                normalized["prev_close"],
                normalized["change"],
                normalized["change_pct"],
                normalized["volume"],
                normalized["market_cap"],
                _parse_datetime_value(normalized.get("quote_timestamp")),
                _json_dumps(payload_json),
            ),
        )
        return normalized

    async def get_market_quote(self, ticker: str) -> Optional[Dict[str, Any]]:
        row = await self._fetchone(
            """
            SELECT *
            FROM `market_quotes_latest`
            WHERE `ticker`=%s
            LIMIT 1
            """,
            (ticker,),
        )
        return _deserialize_market_quote(row)

    async def get_market_quotes(self, tickers) -> Dict[str, Dict[str, Any]]:
        normalized = self._normalized_tickers(tickers)
        if not normalized:
            return {}
        placeholders = ", ".join(["%s"] * len(normalized))
        rows = await self._fetchall(
            f"SELECT * FROM `market_quotes_latest` WHERE `ticker` IN ({placeholders})",
            tuple(normalized),
        )
        return {
            str(row["ticker"]).upper(): _deserialize_market_quote(row)
            for row in rows
        }

