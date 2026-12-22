"""Bảng lịch sử chung (app.history): ai làm gì, lúc nào, với cảnh báo / nhật ký / danh mục nào.

Ghi trong cùng giao dịch với thay đổi. `actor_user_id=None` = hệ thống (AI, việc nền).
`text` là câu tiếng Việt viết sẵn để FE hiện nguyên văn (HistoryEntry.text).
"""

from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

ENTITY_TYPES = ("alert", "op_log", "user", "team", "meter", "dma", "company")


def add_history(
    conn: psycopg.Connection,
    *,
    company_id: UUID,
    entity_type: str,
    entity_id: UUID | str,
    action: str,
    text: str,
    actor_user_id: UUID | None = None,
    data: dict | None = None,
    at: datetime | None = None,
) -> None:
    """at: lúc xảy ra, khi ghi muộn hơn lúc xảy ra (bộ gom đọc bù); trống = bây giờ. Không ghi giờ tương lai."""
    if entity_type not in ENTITY_TYPES:
        raise ValueError(f"entity_type không hợp lệ: {entity_type}")
    conn.execute(
        """INSERT INTO app.history (company_id, actor_user_id, entity_type, entity_id, action, text, data, at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, least(%s::timestamptz, now()))""",
        (company_id, actor_user_id, entity_type, str(entity_id), action, text, Jsonb(data or {}), at),
    )


def list_history(conn: psycopg.Connection, company_id: UUID, entity_type: str, entity_id: UUID | str) -> list[dict]:
    """Dạng HistoryEntry của FE: {at, text, system, by}, cũ trước."""
    return conn.execute(
        """SELECT h.at, h.text, (h.actor_user_id IS NULL) AS system, u.full_name AS by
           FROM app.history h LEFT JOIN app.users u ON u.user_id = h.actor_user_id
           WHERE h.company_id = %s AND h.entity_type = %s AND h.entity_id = %s
           ORDER BY h.at, h.history_id""",
        (company_id, entity_type, str(entity_id)),
    ).fetchall()
