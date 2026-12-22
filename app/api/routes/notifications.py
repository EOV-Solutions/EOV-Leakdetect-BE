"""Thông báo của chính người gọi: danh sách, đánh dấu đã đọc. Đặc tả: API.md mục 8."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps import Principal, current_principal
from app.core.errors import AppError
from app.db.pool import fetch_all, transaction

router = APIRouter(tags=["notifications"])


@router.get("/notifications")
def list_notifications(
    unread_only: bool = False,
    limit: int = Query(50, ge=1, le=200),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    return fetch_all(
        """SELECT notification_id, kind, text, alert_id, created_at, read_at IS NOT NULL AS read
           FROM app.notifications
           WHERE company_id = %(cid)s AND user_id = %(uid)s AND (NOT %(unread)s OR read_at IS NULL)
           ORDER BY created_at DESC, notification_id LIMIT %(limit)s""",
        {"cid": p.company_id, "uid": p.user_id, "unread": unread_only, "limit": limit},
    )


@router.post("/notifications/read-all", status_code=204)
def read_all(p: Principal = Depends(current_principal)) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE app.notifications SET read_at = now() WHERE company_id = %s AND user_id = %s AND read_at IS NULL",
            (p.company_id, p.user_id),
        )


@router.post("/notifications/{notification_id}/read", status_code=204)
def read_one(notification_id: UUID, p: Principal = Depends(current_principal)) -> None:
    with transaction() as conn:
        n = conn.execute(
            """UPDATE app.notifications SET read_at = coalesce(read_at, now())
               WHERE company_id = %s AND user_id = %s AND notification_id = %s""",
            (p.company_id, p.user_id, notification_id),
        ).rowcount
    if not n:
        raise AppError(404, "not_found")
