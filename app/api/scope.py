"""Phạm vi dữ liệu theo vai và kiểm khoảng thời gian, dùng chung cho các API đọc.

- operator: mọi vùng, đồng hồ của công ty.
- field: chỉ vùng có cảnh báo đang mở giao cho đội mình, và đồng hồ đang gắn với các vùng đó.
"""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from app.api.deps import Principal
from app.core.config import TZ
from app.core.errors import AppError
from app.db.pool import fetch_all

VN = ZoneInfo(TZ)


def visible_dma_ids(p: Principal) -> list[UUID] | None:
    """None = không giới hạn (operator). field: danh sách vùng được xem (có thể rỗng)."""
    if p.is_operator:
        return None
    rows = fetch_all(
        """SELECT DISTINCT dma_id FROM app.alerts
           WHERE company_id = %s AND team_id = %s AND state <> 'closed'""",
        (p.company_id, p.team_id),
    )
    return [r["dma_id"] for r in rows]


def vn_time(t: datetime) -> datetime:
    """Giờ không kèm múi giờ coi là giờ VN."""
    return t if t.tzinfo else t.replace(tzinfo=VN)


EARLIEST = datetime(2000, 1, 1, tzinfo=VN)


def open_range(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    """Khoảng tra cứu không giới hạn độ dài; sớm nhất 01/01/2000 (DB có gì trả nấy)."""
    start, end = vn_time(start), vn_time(end)
    if end <= start:
        raise AppError(422, "invalid_input")
    return max(start, EARLIEST).astimezone(VN), end.astimezone(VN)

