"""Official security lifecycle evidence, retained independently of quote snapshots."""
import hashlib
import json
from datetime import date, datetime, time


class TradingStatusMixin:
    async def store_security_status_batch(self, source, source_url, events, raw_payload, *, error=None):
        payload = json.dumps(raw_payload, ensure_ascii=False, default=str)
        # Keep each fetched document as audit evidence, including successful empty
        # results. Failed/empty fetches never delete existing lifecycle events.
        async with self._lock:
            async with self._pool.acquire() as conn:
                await conn.begin()
                try:
                    async with conn.cursor() as cur:
                        await cur.execute('''INSERT INTO tw_security_status_runs
                            (source,source_url,status,event_count,error,payload_json)
                            VALUES (%s,%s,%s,%s,%s,%s)''',
                            (source, source_url, 'error' if error else 'ok', len(events), error, payload))
                        if not error:
                            for e in events:
                                key = hashlib.sha256(f"{source}|{e['ticker']}|{e['kind']}|{e['effective_from']}".encode()).hexdigest()
                                await cur.execute('''INSERT INTO tw_security_events
                                    (event_key,ticker,kind,effective_from,effective_to,source,source_url,verified,evidence_json)
                                    VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s) AS incoming
                                    ON DUPLICATE KEY UPDATE effective_to=incoming.effective_to,
                                    evidence_json=incoming.evidence_json, source_url=incoming.source_url,
                                    verified=1, checked_at=CURRENT_TIMESTAMP''',
                                    (key,e['ticker'],e['kind'],e['effective_from'],e.get('effective_to'),
                                     source,source_url,json.dumps(e.get('evidence', {}),ensure_ascii=False,default=str)))
                    await conn.commit()
                except Exception:
                    await conn.rollback()
                    raise

    async def get_security_status_events(self):
        # Keep full documents in the audit tables; denominator reads need only
        # dates and provenance, not company contacts or large source payloads.
        return await self._fetchall('''SELECT event_key,ticker,kind,effective_from,effective_to,
            source,source_url,verified FROM tw_security_events WHERE verified=1''', ())

    async def get_security_status_events_for_day(self, target_date):
        # Keep every listing (including future listings and the other market)
        # for lifecycle comparisons. Other events can only affect the denominator
        # if they cover the full session. The classifier still checks conflicts.
        day = date.fromisoformat(target_date)
        return await self._fetchall('''SELECT event_key,ticker,kind,effective_from,effective_to,
            source,source_url,verified FROM tw_security_events FORCE INDEX (idx_security_event_kind)
            WHERE verified=1 AND (kind='listed' OR (
                kind IN ('delisted','suspended','listed_observed','emerging_traded')
                AND effective_from<=%s AND (effective_to IS NULL OR effective_to>=%s)))
            ORDER BY event_key''', (datetime.combine(day, time(9)), datetime.combine(day, time(13, 30))))

    async def get_security_status_health(self):
        return await self._fetchall('''SELECT source,source_url,status,event_count,error,checked_at,
            UNIX_TIMESTAMP(checked_at) AS checked_at_epoch
            FROM tw_security_status_runs WHERE id IN
            (SELECT MAX(id) FROM tw_security_status_runs GROUP BY source) ORDER BY source''', ())
