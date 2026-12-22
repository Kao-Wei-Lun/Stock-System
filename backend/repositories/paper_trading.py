"""
QuantVision Pro — Paper Trading Repository Mixin

資料庫 CRUD 方法，對應 paper_trading_* 資料表。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo


def paper_time(value):
    if not value:
        return None
    stamp = value if isinstance(value,datetime) else datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        stamp=stamp.astimezone(ZoneInfo('Asia/Taipei')).replace(tzinfo=None)
    return stamp.replace(microsecond=0)


class PaperTradingMixin:
    """Paper Trading 資料庫操作 mixin，混入 Database 類別"""

    async def get_paper_opening_rows(self, start_date, end_date, *, hourly=False):
        """近月別名逐根匹配實際合約。多取一根，以判斷最晚平倉棒是否已收完。"""
        through = "13:31" if hourly else "09:31"
        return await self._fetchall("""
            SELECT STRAIGHT_JOIN a.ticker, a.date, a.open, a.high, a.low, a.close, a.volume,
                   a.updated_at, o.ticker AS contract_symbol, c.expiry_date
            FROM ohlcv a
            JOIN (SELECT resolved_symbol, MIN(end_date) AS expiry_date
                  FROM paper_trading_contract_resolutions WHERE end_date IS NOT NULL
                  GROUP BY resolved_symbol HAVING COUNT(DISTINCT end_date)=1) c
              ON LEFT(c.resolved_symbol,3)=a.ticker
            JOIN ohlcv o ON o.ticker=c.resolved_symbol AND o.date=a.date AND o.`interval`='1m'
              AND o.open=a.open AND o.high=a.high AND o.low=a.low
              AND o.close=a.close AND o.volume=a.volume
            WHERE a.ticker IN ('TXF','TMF') AND a.`interval`='1m'
              AND a.date >= %s AND a.date <= %s AND SUBSTRING(a.date,12,5) BETWEEN '08:45' AND %s
            ORDER BY a.date, a.ticker
        """, (str(start_date), f"{end_date}T{through}:59.999+08:00", through))

    async def persist_paper_bot_batch(self, bot_id, account_id, owner_id, batch):
        async with self.transaction():
            # This row serializes periodic, stop, and recovery writers even
            # across connections. A successful checkpoint can safely be replayed.
            row=await self._fetchone('SELECT id FROM paper_trading_bots WHERE id=%s AND account_id=%s AND owner_id=%s FOR UPDATE',
                                     (bot_id,account_id,owner_id))
            if not row:
                raise ValueError('paper_bot_identity_changed')
            await self.save_paper_trading_fills(batch['fills'],account_id,owner_id,bot_id,dedupe=True)
            await self.save_paper_trading_equity_snapshots(batch['equity'],account_id,owner_id,bot_id,dedupe=True)
            await self.save_paper_trading_risk_events(batch['risk'],account_id,owner_id,bot_id,dedupe=True)

    async def get_replay_contract_rows(self, symbol: str, start_date: str, end_date: str) -> list[dict]:
        """Read exact dated-contract bars with an unambiguous stored expiry."""
        from paper_trading.replay_data import CONTRACT_ROWS_SQL
        prefix = str(symbol).upper()[:3]
        if prefix not in ("TMF", "TXF", "MXF", "MTX"):
            return []
        return await self._fetchall(CONTRACT_ROWS_SQL, (prefix + "%", start_date, end_date))

    # ─── Accounts ─────────────────────────────────────────────

    async def create_paper_trading_account(self, data: dict, owner_id: int = 1) -> dict:
        sql = """
            INSERT INTO `paper_trading_accounts`
            (`owner_id`, `name`, `product_symbol`, `starting_equity`,
             `initial_margin_per_contract`, `margin_source`, `margin_reference_symbol`,
             `margin_currency`, `margin_synced_at`, `margin_sync_error`,
             `margin_last_attempt_at`, `margin_last_success_at`, `margin_last_error`,
             `margin_error_category`, `margin_next_retry_at`,
             `risk_config_json`, `cost_model_json`, `strategy_config_json`, `is_active`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        row_id = await self._execute_insert(sql, (
            owner_id,
            data.get("name", "Default Account"),
            data.get("product_symbol", "TMF"),
            data.get("starting_equity", 100000),
            data.get("initial_margin_per_contract") or 28900,
            data.get("margin_source", "manual"),
            data.get("margin_reference_symbol"),
            data.get("margin_currency"),
            data.get("margin_synced_at"),
            data.get("margin_sync_error"),
            data.get("margin_last_attempt_at"),
            data.get("margin_last_success_at"),
            data.get("margin_last_error"),
            data.get("margin_error_category"),
            data.get("margin_next_retry_at"),
            json.dumps(data.get("risk_config", {}), ensure_ascii=False),
            json.dumps(data.get("cost_model", {}), ensure_ascii=False),
            json.dumps(data.get("strategy_config", {}), ensure_ascii=False) if data.get("strategy_config") else None,
            1,
        ))
        return await self.get_paper_trading_account(row_id, owner_id)

    async def update_paper_trading_account(self, account_id: int, data: dict, owner_id: int = 1) -> Optional[dict]:
        updates = []
        params = []
        for col in (
            "name",
            "product_symbol",
            "starting_equity",
            "initial_margin_per_contract",
            "margin_source",
            "margin_reference_symbol",
            "margin_currency",
            "margin_synced_at",
            "margin_sync_error",
            "margin_last_attempt_at",
            "margin_last_success_at",
            "margin_last_error",
            "margin_error_category",
            "margin_next_retry_at",
            "is_active",
        ):
            if col in data:
                updates.append(f"`{col}`=%s")
                params.append(data[col])
        if "risk_config" in data:
            updates.append("`risk_config_json`=%s")
            params.append(json.dumps(data["risk_config"], ensure_ascii=False))
        if "cost_model" in data:
            updates.append("`cost_model_json`=%s")
            params.append(json.dumps(data["cost_model"], ensure_ascii=False))
        if "strategy_config" in data:
            updates.append("`strategy_config_json`=%s")
            params.append(json.dumps(data["strategy_config"], ensure_ascii=False) if data["strategy_config"] else None)
        if not updates:
            return await self.get_paper_trading_account(account_id, owner_id)
        sql = f"UPDATE `paper_trading_accounts` SET {', '.join(updates)} WHERE `id`=%s AND `owner_id`=%s"
        params.extend([account_id, owner_id])
        await self._execute(sql, tuple(params))
        return await self.get_paper_trading_account(account_id, owner_id)

    async def get_paper_trading_account(self, account_id: int, owner_id: int = 1) -> Optional[dict]:
        row = await self._fetchone(
            "SELECT * FROM `paper_trading_accounts` WHERE `id`=%s AND `owner_id`=%s",
            (account_id, owner_id),
        )
        return self._decode_paper_trading_account(row) if row else None

    async def list_paper_trading_accounts(self, owner_id: int = 1) -> List[dict]:
        rows = await self._fetchall(
            "SELECT * FROM `paper_trading_accounts` WHERE `owner_id`=%s ORDER BY `id` DESC",
            (owner_id,),
        )
        return [self._decode_paper_trading_account(r) for r in rows]

    async def delete_paper_trading_account(self, account_id: int, owner_id: int = 1) -> bool:
        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT `id` FROM `paper_trading_accounts` WHERE `id`=%s AND `owner_id`=%s",
                        (account_id, owner_id),
                    )
                    if not await cur.fetchone():
                        return False

                    for table in (
                        "paper_trading_positions",
                        "paper_trading_orders",
                        "paper_trading_fills",
                        "paper_trading_equity_snapshots",
                        "paper_trading_risk_events",
                        "paper_trading_replay_runs",
                        "paper_trading_bots",
                    ):
                        await cur.execute(
                            f"DELETE FROM `{table}` WHERE `account_id`=%s AND `owner_id`=%s",
                            (account_id, owner_id),
                        )

                    await cur.execute(
                        "DELETE FROM `paper_trading_accounts` WHERE `id`=%s AND `owner_id`=%s",
                        (account_id, owner_id),
                    )
                    return cur.rowcount > 0

    @staticmethod
    def _decode_paper_trading_account(row: dict) -> dict:
        result = dict(row)
        for key in ("risk_config_json", "cost_model_json", "strategy_config_json"):
            raw = result.pop(key, None)
            decoded_key = key.replace("_json", "")
            if raw and isinstance(raw, str):
                try:
                    result[decoded_key] = json.loads(raw)
                except json.JSONDecodeError:
                    result[decoded_key] = {}
            else:
                result[decoded_key] = raw or {}
        return result

    # ─── Bots ─────────────────────────────────────────────────

    async def create_paper_trading_bot(self, data: dict, owner_id: int = 1) -> dict:
        sql = """
            INSERT INTO `paper_trading_bots`
            (`owner_id`, `account_id`, `name`, `mode`, `product_symbol`,
             `direction_symbol`, `session_mode`, `holding_policy`,
             `status`, `strategy_config_json`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        row_id = await self._execute_insert(sql, (
            owner_id,
            data["account_id"],
            data.get("name", "Untitled Bot"),
            data.get("mode", "realtime"),
            data.get("product_symbol", "TMF"),
            data.get("direction_symbol", "TXF"),
            data.get("session_mode", "day_session_only"),
            data.get("holding_policy", "day_only"),
            "idle",
            json.dumps(data.get("strategy_config", {}), ensure_ascii=False) if data.get("strategy_config") else None,
        ))
        return await self.get_paper_trading_bot(row_id, owner_id)

    async def get_paper_trading_bot(self, bot_id: int, owner_id: int = 1) -> Optional[dict]:
        row = await self._fetchone(
            "SELECT * FROM `paper_trading_bots` WHERE `id`=%s AND `owner_id`=%s",
            (bot_id, owner_id),
        )
        return self._decode_paper_trading_bot(row) if row else None

    async def list_paper_trading_bots(self, owner_id: int = 1, account_id: Optional[int] = None) -> List[dict]:
        if account_id:
            rows = await self._fetchall(
                "SELECT * FROM `paper_trading_bots` WHERE `owner_id`=%s AND `account_id`=%s ORDER BY `id` DESC",
                (owner_id, account_id),
            )
        else:
            rows = await self._fetchall(
                "SELECT * FROM `paper_trading_bots` WHERE `owner_id`=%s ORDER BY `id` DESC",
                (owner_id,),
            )
        return [self._decode_paper_trading_bot(r) for r in rows]

    async def update_paper_trading_bot(self, bot_id: int, data: dict, owner_id: int = 1) -> Optional[dict]:
        updates = []
        params = []
        for col in ("name", "mode", "status", "session_mode", "holding_policy",
                     "error_message", "bar_count"):
            if col in data:
                updates.append(f"`{col}`=%s")
                params.append(data[col])
        for col in ("started_at", "stopped_at", "last_signal_at"):
            if col in data:
                updates.append(f"`{col}`=%s")
                params.append(data[col])
        if "strategy_config" in data:
            updates.append("`strategy_config_json`=%s")
            params.append(json.dumps(data["strategy_config"], ensure_ascii=False) if data["strategy_config"] else None)
        if not updates:
            return await self.get_paper_trading_bot(bot_id, owner_id)
        sql = f"UPDATE `paper_trading_bots` SET {', '.join(updates)} WHERE `id`=%s AND `owner_id`=%s"
        params.extend([bot_id, owner_id])
        await self._execute(sql, tuple(params))
        return await self.get_paper_trading_bot(bot_id, owner_id)

    async def delete_paper_trading_bot(self, bot_id: int, owner_id: int = 1) -> bool:
        async with self._lock:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    for table in (
                        "paper_trading_positions",
                        "paper_trading_orders",
                        "paper_trading_fills",
                        "paper_trading_equity_snapshots",
                        "paper_trading_risk_events",
                        "paper_trading_replay_runs",
                    ):
                        await cur.execute(
                            f"DELETE FROM `{table}` WHERE `bot_id`=%s AND `owner_id`=%s",
                            (bot_id, owner_id),
                        )

                    await cur.execute(
                        "DELETE FROM `paper_trading_bots` WHERE `id`=%s AND `owner_id`=%s",
                        (bot_id, owner_id),
                    )
                    return cur.rowcount > 0

    @staticmethod
    def _decode_paper_trading_bot(row: dict) -> dict:
        result = dict(row)
        raw = result.pop("strategy_config_json", None)
        if raw and isinstance(raw, str):
            try:
                result["strategy_config"] = json.loads(raw)
            except json.JSONDecodeError:
                result["strategy_config"] = {}
        else:
            result["strategy_config"] = raw or {}
        return result

    # ─── Replay Runs ──────────────────────────────────────────

    async def save_paper_trading_replay_run(self, data: dict, owner_id: int = 1) -> dict:
        sql = """
            INSERT INTO `paper_trading_replay_runs`
            (`owner_id`, `account_id`, `bot_id`, `product_symbol`, `direction_symbol`,
             `start_date`, `end_date`, `bar_count`, `trade_count`,
             `starting_equity`, `final_equity`, `total_return_pct`,
             `max_drawdown_pct`, `win_rate_pct`, `profit_factor`,
             `total_pnl`, `total_fees`,
             `risk_config_json`, `strategy_config_json`, `cost_model_json`, `summary_json`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        summary = data.get("summary", {})
        row_id = await self._execute_insert(sql, (
            owner_id,
            data.get("account_id"),
            data.get("bot_id"),
            data.get("product_symbol", "TMF"),
            data.get("direction_symbol", "TXF"),
            data["start_date"],
            data["end_date"],
            data.get("bar_count", 0),
            summary.get("trade_count", 0),
            data.get("starting_equity", 100000),
            summary.get("total_pnl", 0) + data.get("starting_equity", 100000),
            summary.get("total_return_pct", 0),
            summary.get("max_drawdown_pct", 0),
            summary.get("win_rate", 0),
            summary.get("profit_factor", 0),
            summary.get("total_pnl", 0),
            data.get("total_fees", 0),
            json.dumps(data.get("risk_config", {}), ensure_ascii=False),
            json.dumps(data.get("strategy_config", {}), ensure_ascii=False),
            json.dumps(data.get("cost_model", {}), ensure_ascii=False),
            json.dumps(summary, ensure_ascii=False),
        ))
        return await self.get_paper_trading_replay_run(row_id, owner_id)

    async def get_paper_trading_replay_run(self, run_id: int, owner_id: int = 1) -> Optional[dict]:
        row = await self._fetchone(
            "SELECT * FROM `paper_trading_replay_runs` WHERE `id`=%s AND `owner_id`=%s",
            (run_id, owner_id),
        )
        return self._decode_replay_run(row) if row else None

    async def list_paper_trading_replay_runs(self, owner_id: int = 1, limit: int = 50) -> List[dict]:
        rows = await self._fetchall(
            "SELECT * FROM `paper_trading_replay_runs` WHERE `owner_id`=%s ORDER BY `id` DESC LIMIT %s",
            (owner_id, limit),
        )
        return [self._decode_replay_run(r) for r in rows]

    @staticmethod
    def _decode_replay_run(row: dict) -> dict:
        result = dict(row)
        for key in ("risk_config_json", "strategy_config_json", "cost_model_json", "summary_json"):
            raw = result.pop(key, None)
            decoded_key = key.replace("_json", "")
            if raw and isinstance(raw, str):
                try:
                    result[decoded_key] = json.loads(raw)
                except json.JSONDecodeError:
                    result[decoded_key] = {}
            else:
                result[decoded_key] = raw or {}
        return result

    # ─── Fills ────────────────────────────────────────────────

    async def save_paper_trading_fills(
        self,
        fills: List[dict],
        account_id: int,
        owner_id: int = 1,
        bot_id: Optional[int] = None,
        *, dedupe: bool = False,
    ) -> int:
        if not fills:
            return 0
        sql = """
            INSERT INTO `paper_trading_fills`
            (`owner_id`, `account_id`, `bot_id`, `order_id`, `fill_id`,
             `symbol`, `side`, `fill_qty`, `fill_price`,
             `slippage_ticks`, `fee_amount`, `fill_reason`,
             `session`, `bar_open`, `bar_high`, `bar_low`, `bar_close`, `fill_time`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        count = 0
        for f in fills:
            stamp=paper_time(f.get('fill_time')) if dedupe else f.get('fill_time')
            params=(
                owner_id, account_id, bot_id,
                f.get("order_id"), f.get("fill_id"),
                f.get("symbol", ""), f.get("side", ""),
                f.get("fill_qty", 0), f.get("fill_price", 0),
                f.get("slippage_ticks", 0), f.get("fee_amount", 0),
                f.get("fill_reason", ""), f.get("session", "day"),
                f.get("bar_open"), f.get("bar_high"), f.get("bar_low"), f.get("bar_close"),
                stamp,
            )
            if dedupe:
                count += await self._paper_insert_once(sql,params,'paper_trading_fills',
                    'fill_id=%s AND fill_time<=>%s AND symbol=%s AND fill_reason=%s',
                    (f.get('fill_id'),stamp,f.get('symbol',''),f.get('fill_reason','')))
            else:
                await self._execute_insert(sql,params); count+=1
        return count

    async def _paper_insert_once(self,sql,params,table,identity,keys):
        # Internal SQL fragments only. The caller holds the owning bot row lock.
        if not self.in_transaction or not params[2]:
            raise ValueError('paper_incremental_write_requires_bot_transaction')
        sql=sql.replace('VALUES (','SELECT ',1).rstrip()[:-1]
        return await self._execute(sql+f''' WHERE NOT EXISTS (
            SELECT 1 FROM {table} WHERE owner_id=%s AND account_id=%s AND bot_id=%s AND {identity})''',
            (*params,*params[:3],*keys))

    async def list_paper_trading_fills(
        self,
        account_id: int,
        owner_id: int = 1,
        bot_id: Optional[int] = None,
        limit: int = 200,
    ) -> List[dict]:
        if bot_id:
            return await self._fetchall(
                """SELECT * FROM `paper_trading_fills`
                   WHERE `account_id`=%s AND `owner_id`=%s AND `bot_id`=%s
                   ORDER BY `id` DESC LIMIT %s""",
                (account_id, owner_id, bot_id, limit),
            )
        return await self._fetchall(
            """SELECT * FROM `paper_trading_fills`
               WHERE `account_id`=%s AND `owner_id`=%s
               ORDER BY `id` DESC LIMIT %s""",
            (account_id, owner_id, limit),
        )

    # ─── Equity Snapshots ─────────────────────────────────────

    async def save_paper_trading_equity_snapshots(
        self,
        snapshots: List[dict],
        account_id: int,
        owner_id: int = 1,
        bot_id: Optional[int] = None,
        replay_run_id: Optional[int] = None,
        *, dedupe: bool = False,
    ) -> int:
        if not snapshots:
            return 0
        sql = """
            INSERT INTO `paper_trading_equity_snapshots`
            (`owner_id`, `account_id`, `bot_id`, `replay_run_id`,
             `snapshot_time`, `equity`, `cash`, `margin_used`,
             `unrealized_pnl`, `realized_pnl`, `position_qty`,
             `position_side`, `close_price`, `drawdown_pct`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        count = 0
        for s in snapshots:
            stamp=paper_time(s.get('timestamp')) if dedupe else s.get('timestamp')
            params=(
                owner_id, account_id, bot_id, replay_run_id,
                stamp, s.get("equity", 0), s.get("cash", 0),
                s.get("margin_used", 0), s.get("unrealized_pnl", 0),
                s.get("realized_pnl", 0), s.get("position_qty", 0),
                s.get("position_side"), s.get("close_price"),
                s.get("drawdown_pct", 0),
            )
            if dedupe:
                count+=await self._paper_insert_once(sql,params,'paper_trading_equity_snapshots',
                    'snapshot_time=%s AND equity=%s AND position_qty=%s',(stamp,s.get('equity',0),s.get('position_qty',0)))
            else:
                await self._execute_insert(sql,params); count+=1
        return count

    async def list_paper_trading_equity_snapshots(
        self,
        account_id: int,
        owner_id: int = 1,
        replay_run_id: Optional[int] = None,
        limit: int = 500,
    ) -> List[dict]:
        if replay_run_id:
            return await self._fetchall(
                """SELECT * FROM `paper_trading_equity_snapshots`
                   WHERE `replay_run_id`=%s AND `owner_id`=%s
                   ORDER BY `snapshot_time` ASC LIMIT %s""",
                (replay_run_id, owner_id, limit),
            )
        return await self._fetchall(
            """SELECT * FROM `paper_trading_equity_snapshots`
               WHERE `account_id`=%s AND `owner_id`=%s
               ORDER BY `snapshot_time` DESC LIMIT %s""",
            (account_id, owner_id, limit),
        )

    # ─── Risk Events ─────────────────────────────────────────

    async def save_paper_trading_risk_events(
        self,
        events: List[dict],
        account_id: int,
        owner_id: int = 1,
        bot_id: Optional[int] = None,
        replay_run_id: Optional[int] = None,
        *, dedupe: bool = False,
    ) -> int:
        if not events:
            return 0
        sql = """
            INSERT INTO `paper_trading_risk_events`
            (`owner_id`, `account_id`, `bot_id`, `replay_run_id`,
             `event_type`, `details_json`, `event_time`)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """
        count = 0
        for e in events:
            details = e.get("details", {})
            stamp=e.get('timestamp') or details.get('bar_time')
            if dedupe:stamp=paper_time(stamp)
            content=json.dumps(details,ensure_ascii=False) if details else None
            params=(
                owner_id, account_id, bot_id, replay_run_id,
                e.get("event_type", "unknown"),
                content, stamp,
            )
            if dedupe:
                count+=await self._paper_insert_once(sql,params,'paper_trading_risk_events',
                    'event_type=%s AND event_time<=>%s AND CAST(details_json AS JSON)<=>CAST(%s AS JSON)',
                    (e.get('event_type','unknown'),stamp,content))
            else:
                await self._execute_insert(sql,params); count+=1
        return count

    async def list_paper_trading_risk_events(
        self,
        account_id: int,
        owner_id: int = 1,
        limit: int = 100,
    ) -> List[dict]:
        rows = await self._fetchall(
            """SELECT * FROM `paper_trading_risk_events`
               WHERE `account_id`=%s AND `owner_id`=%s
               ORDER BY `id` DESC LIMIT %s""",
            (account_id, owner_id, limit),
        )
        for row in rows:
            raw = row.get("details_json")
            if raw and isinstance(raw, str):
                try:
                    row["details"] = json.loads(raw)
                except json.JSONDecodeError:
                    row["details"] = {}
            else:
                row["details"] = {}
        return rows

    # ─── Orders ───────────────────────────────────────────────

    async def save_paper_trading_orders(
        self,
        orders: List[dict],
        account_id: int,
        owner_id: int = 1,
        bot_id: Optional[int] = None,
    ) -> int:
        if not orders:
            return 0
        sql = """
            INSERT INTO `paper_trading_orders`
            (`owner_id`, `account_id`, `bot_id`, `order_id`,
             `symbol`, `requested_symbol`, `resolved_symbol`,
             `side`, `qty`, `order_type`, `price`, `stop_price`,
             `session`, `status`, `reason`, `signal_bar_time`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        count = 0
        for o in orders:
            await self._execute_insert(sql, (
                owner_id, account_id, bot_id,
                o.get("order_id", ""),
                o.get("symbol", ""), o.get("requested_symbol"), o.get("resolved_symbol"),
                o.get("side", ""), o.get("qty", 0),
                o.get("order_type", "market"),
                o.get("price"), o.get("stop_price"),
                o.get("session", "day"), o.get("status", "filled"),
                o.get("reason"), o.get("signal_bar_time"),
            ))
            count += 1
        return count

    async def list_paper_trading_orders(
        self,
        account_id: int,
        owner_id: int = 1,
        limit: int = 200,
    ) -> List[dict]:
        return await self._fetchall(
            """SELECT * FROM `paper_trading_orders`
               WHERE `account_id`=%s AND `owner_id`=%s
               ORDER BY `id` DESC LIMIT %s""",
            (account_id, owner_id, limit),
        )

    # ─── Positions ────────────────────────────────────────────

    async def save_paper_trading_position(
        self,
        data: dict,
        account_id: int,
        owner_id: int = 1,
        bot_id: Optional[int] = None,
    ) -> int:
        # Upsert: delete old position then insert
        await self._execute(
            "DELETE FROM `paper_trading_positions` WHERE `account_id`=%s AND `owner_id`=%s AND `symbol`=%s",
            (account_id, owner_id, data.get("symbol", "")),
        )
        if data.get("qty", 0) == 0:
            return 0
        sql = """
            INSERT INTO `paper_trading_positions`
            (`owner_id`, `account_id`, `bot_id`, `symbol`,
             `requested_symbol`, `resolved_symbol`,
             `side`, `qty`, `avg_entry_price`,
             `unrealized_pnl`, `realized_pnl`, `last_price`, `entry_time`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        return await self._execute_insert(sql, (
            owner_id, account_id, bot_id,
            data.get("symbol", ""), data.get("requested_symbol"), data.get("resolved_symbol"),
            data.get("side", ""), data.get("qty", 0), data.get("avg_entry_price", 0),
            data.get("unrealized_pnl", 0), data.get("realized_pnl", 0),
            data.get("last_price"), data.get("entry_time"),
        ))

    async def get_paper_trading_positions(
        self,
        account_id: int,
        owner_id: int = 1,
    ) -> List[dict]:
        return await self._fetchall(
            """SELECT * FROM `paper_trading_positions`
               WHERE `account_id`=%s AND `owner_id`=%s
               ORDER BY `id`""",
            (account_id, owner_id),
        )

    # ─── Contract Resolutions ────────────────────────────────

    async def save_paper_trading_contract_resolution(self, data: dict) -> int:
        sql = """
            INSERT INTO `paper_trading_contract_resolutions`
            (`requested_symbol`, `resolved_symbol`, `resolution_date`,
             `contract_type`, `end_date`, `instrument_type`, `source`)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            AS `incoming`
            ON DUPLICATE KEY UPDATE
                `resolved_symbol`=`incoming`.`resolved_symbol`,
                `contract_type`=`incoming`.`contract_type`,
                `end_date`=`incoming`.`end_date`,
                `instrument_type`=`incoming`.`instrument_type`,
                `source`=`incoming`.`source`
        """
        return await self._execute_insert(sql, (
            data.get("requested_symbol", ""),
            data.get("resolved_symbol", ""),
            data.get("resolution_date"),
            data.get("contract_type"),
            data.get("end_date"),
            data.get("instrument_type", "future"),
            data.get("source", "fubon_neo"),
        ))
