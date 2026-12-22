"""Đánh dấu và báo cảnh báo vừa quá hạn: một lần cho mỗi hạn, cho điều hành viên và đội được giao.

overdue_notified_at là dấu "đã báo"; giao lại, đổi hạn thì API cảnh báo xoá dấu này."""

from app.db.pool import transaction
from app.schemas.common import alert_no
from app.services.history import add_history
from app.services.notify import notification_text, notify, publish_alert_changed
from app.services.shared_sql import OVERDUE_EXPR

# SKIP LOCKED: cảnh báo đang có người sửa thì để vòng sau.
_MARK = f"""
WITH due AS (
    SELECT a.alert_id FROM app.alerts a
    WHERE {OVERDUE_EXPR} AND a.overdue_notified_at IS NULL
    FOR NO KEY UPDATE SKIP LOCKED
)
UPDATE app.alerts a SET overdue_notified_at = now()
FROM due, app.companies c
WHERE a.alert_id = due.alert_id AND c.company_id = a.company_id
RETURNING a.alert_id, a.company_id, a.alert_no, a.dma_name, a.team_id, a.due_date, c.alert_prefix
"""


def run_once() -> int:
    """Trả số cảnh báo vừa báo Quá hạn."""
    with transaction() as conn:
        rows = conn.execute(_MARK).fetchall()
        for a in rows:
            add_history(conn, company_id=a["company_id"], entity_type="alert", entity_id=a["alert_id"],
                        action="overdue", text="Quá hạn", data={"due_date": a["due_date"].isoformat()})
            notify(conn, company_id=a["company_id"], kind="overdue", alert_id=a["alert_id"], operators=True,
                   team_id=a["team_id"],
                   text=notification_text("overdue", alert_no(a["alert_prefix"], a["alert_no"]), a["dma_name"]))
            publish_alert_changed(conn, a["company_id"], a["alert_id"])
    return len(rows)
