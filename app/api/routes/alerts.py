"""Cảnh báo nghi rò: danh sách, chi tiết, giao, ưu tiên, kết luận, đóng. Đặc tả: API.md mục 4.

Đã có: GET /alerts (danh sách, cho màn Bản đồ). Phần còn lại làm sau phase 1.
"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.deps import Principal, current_principal
from app.db.pool import fetch_all
from app.schemas.common import alert_no
from app.services.shared_sql import ALERT_FLAGS_EXPR, OVERDUE_EXPR

router = APIRouter(tags=["alerts"])

_FILTER = {
    "open": "a.state <> 'closed'",
    "closed": "a.state = 'closed'",
    "overdue": OVERDUE_EXPR,
    "all": "true",
}

_LIST_SQL = """
SELECT a.*, c.alert_prefix, t.name AS team_name, {flags} AS flags
FROM app.alerts a
JOIN app.companies c ON c.company_id = a.company_id
LEFT JOIN app.teams t ON t.team_id = a.team_id
LEFT JOIN ai.dma_status ds ON ds.company_id = a.company_id AND ds.dma_id = a.dma_id
WHERE a.company_id = %(cid)s AND {filter}
  AND (%(dma)s::uuid IS NULL OR a.dma_id = %(dma)s::uuid)
  AND (%(team)s::uuid IS NULL OR a.team_id = %(team)s::uuid)
ORDER BY (a.state <> 'closed' AND a.flag_urgent) DESC, a.alerted_at DESC
"""


def summary_out(r: dict) -> dict:
    return {
        "alert_id": r["alert_id"],
        "alert_no": alert_no(r["alert_prefix"], r["alert_no"]),
        "dma_id": r["dma_id"],
        "dma_name": r["dma_name"],
        "state": r["state"],
        "flags": r["flags"],
        "priority": r["priority"],
        "alerted_at": r["alerted_at"],
        "leak_started_at": r["leak_started_at"],
        "event_count": r["event_count"],
        "latest_excess_m3h": r["latest_excess_m3h"],
        "team_id": r["team_id"],
        "team_name": r["team_name"],
        "due_date": r["due_date"],
        "closed_at": r["closed_at"],
        "close_reason": r["close_reason"],
        "updated_at": r["updated_at"],
    }


@router.get("/alerts")
def list_alerts(
    filter: Literal["open", "overdue", "closed", "all"] = "open",
    dma_id: UUID | None = None,
    p: Principal = Depends(current_principal),
) -> list[dict]:
    if p.is_field and p.team_id is None:
        return []
    sql = _LIST_SQL.format(flags=ALERT_FLAGS_EXPR, filter=_FILTER[filter])
    rows = fetch_all(sql, {"cid": p.company_id, "dma": dma_id, "team": None if p.is_operator else p.team_id})
    return [summary_out(r) for r in rows]
