from typing import Any, Dict, List, Optional
from database.helpers import *
from database.core import DEFAULT_OWNER_ID
# Import common serialization helpers here if needed

class NotificationMixin:
    async def create_operational_notification(
        self,
        payload: Dict[str, Any],
        owner_id: int = DEFAULT_OWNER_ID,
    ) -> None:
        """Persist an incident transition once, including after a lost DB response."""
        row = _normalize_notification_payload(payload)
        entity_type, entity_id = row["related_entity_type"], row["related_entity_id"]
        if entity_type != "operational_incident" or entity_id is None or entity_id <= 0:
            raise ValueError("a durable incident transition identity is required")
        # The application has one incident writer. Keep the existence test and
        # write in one statement so retries do not duplicate a committed notice.
        await self._execute(
            """
            INSERT INTO `notifications`
                (`owner_id`, `category`, `level`, `title`, `message`,
                 `related_entity_type`, `related_entity_id`, `link_url`, `payload_json`)
            SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s
            WHERE NOT EXISTS (
                SELECT 1 FROM `notifications`
                WHERE `owner_id`=%s AND `related_entity_type`=%s AND `related_entity_id`=%s
            )
            """,
            (owner_id, row["category"], row["level"], row["title"], row["message"],
             entity_type, entity_id, row["link_url"], _json_dumps(row["payload"]),
             owner_id, entity_type, entity_id),
        )

    async def create_notification(
        self,
        payload: Dict[str, Any],
        owner_id: int = DEFAULT_OWNER_ID,
    ) -> Dict[str, Any]:
        normalized = _normalize_notification_payload(payload)
        notification_id = await self._execute_insert(
            """
            INSERT INTO `notifications`
                (`owner_id`, `category`, `level`, `title`, `message`,
                 `related_entity_type`, `related_entity_id`, `link_url`, `payload_json`, `read_at`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                owner_id,
                normalized["category"],
                normalized["level"],
                normalized["title"],
                normalized["message"],
                normalized["related_entity_type"],
                normalized["related_entity_id"],
                normalized["link_url"],
                _json_dumps(normalized["payload"]),
                _parse_datetime_value(normalized.get("read_at")),
            ),
        )
        notification = await self.get_notification(notification_id, owner_id=owner_id)
        if not notification:
            raise RuntimeError("Notification was not persisted")
        return notification

    async def get_notification(
        self,
        notification_id: int,
        owner_id: int = DEFAULT_OWNER_ID,
    ) -> Optional[Dict[str, Any]]:
        row = await self._fetchone(
            """
            SELECT *
            FROM `notifications`
            WHERE `id`=%s AND `owner_id`=%s
            LIMIT 1
            """,
            (notification_id, owner_id),
        )
        return _deserialize_notification(row)

    async def list_notifications(
        self,
        owner_id: int = DEFAULT_OWNER_ID,
        unread_only: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clean_limit = max(1, min(limit, 200))
        filters = ["`owner_id`=%s"]
        params: List[Any] = [owner_id]
        if unread_only:
            filters.append("`read_at` IS NULL")

        rows = await self._fetchall(
            f"""
            SELECT *
            FROM `notifications`
            WHERE {' AND '.join(filters)}
            ORDER BY `created_at` DESC, `id` DESC
            LIMIT %s
            """,
            tuple(params + [clean_limit]),
        )
        return [_deserialize_notification(row) for row in rows]

    async def mark_notification_read(
        self,
        notification_id: int,
        owner_id: int = DEFAULT_OWNER_ID,
    ) -> Optional[Dict[str, Any]]:
        return await self.set_notification_read_state(notification_id, True, owner_id=owner_id)

    async def set_notification_read_state(
        self,
        notification_id: int,
        read: bool,
        owner_id: int = DEFAULT_OWNER_ID,
    ) -> Optional[Dict[str, Any]]:
        updated = await self._execute(
            """
            UPDATE `notifications`
            SET `read_at`=%s
            WHERE `id`=%s AND `owner_id`=%s
            """,
            (
                datetime.now(timezone.utc).replace(tzinfo=None) if read else None,
                notification_id,
                owner_id,
            ),
        )
        if not updated:
            return None
        return await self.get_notification(notification_id, owner_id=owner_id)

