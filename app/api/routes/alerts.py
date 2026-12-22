"""Cảnh báo nghi rò rỉ: danh sách, chi tiết, giao, ưu tiên, kết luận, đóng. Đặc tả: API.md mục 4.

Mọi lệnh: một giao dịch, khoá dòng cảnh báo, ghi app.history, đẩy alert_changed, trả AlertDetail mới.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import Principal, current_principal, require_operator
from app.api.scope import VN
from app.core.errors import AppError
from app.db.pool import fetch_all, transaction
from app.schemas.common import CloseReason, ConclusionCode, Priority
from app.services import labels
from app.services.alerts import SUMMARY_SQL, alert_detail, lock_for_edit, lock_reports, summary_out
from app.services.history import add_history
from app.services.notify import notification_text, notify, publish_alert_changed
from app.services.shared_sql import OVERDUE_EXPR

router = APIRouter(tags=["alerts"])

_FILTER = {
    "open": "a.state <> 'closed'",
    "closed": "a.state = 'closed'",
    "overdue": OVERDUE_EXPR,
    "all": "true",
}


class AssignIn(BaseModel):
    team_id: UUID
    due_date: date
    updated_at: datetime | None = None


class PriorityIn(BaseModel):
    priority: Priority
    updated_at: datetime | None = None


class ConclusionIn(BaseModel):
    code: ConclusionCode
    note: str = Field(default="", max_length=4000)
    updated_at: datetime | None = None


class CloseIn(BaseModel):
    reason: CloseReason
    note: str = Field(default="", max_length=4000)
    confirm_ai_open: bool = False
    updated_at: datetime | None = None


@router.get("/alerts")
def list_alerts(
    filter: Literal["open", "overdue", "closed", "all"] = "open",
    dma_id: UUID | None = None,
    p: Principal = Depends(current_principal),
) -> list[dict]:
    if p.is_field and p.team_id is None:
        return []
    # Hiện trường: bỏ qua filter, chỉ việc chưa đóng của đội mình.
    cond = _FILTER["open" if p.is_field else filter]
    rows = fetch_all(
        SUMMARY_SQL + f""" AND {cond}
          AND (%(dma)s::uuid IS NULL OR a.dma_id = %(dma)s::uuid)
          AND (%(team)s::uuid IS NULL OR a.team_id = %(team)s::uuid)
        ORDER BY array_position(ARRAY['reported', 'unassigned', 'assigned', 'concluded', 'closed'], a.state),
                 (a.state <> 'closed' AND a.flag_urgent) DESC, a.alerted_at DESC""",
        {"cid": p.company_id, "dma": dma_id, "team": None if p.is_operator else p.team_id},
    )
    return [summary_out(r) for r in rows]


@router.get("/alerts/{alert_id}")
def get_alert(alert_id: UUID, p: Principal = Depends(current_principal)) -> dict:
    with transaction() as conn:
        return alert_detail(conn, p, alert_id)


def _done(conn, p: Principal, alert_id: UUID, action: str, text: str, data: dict) -> None:
    """Ghi lịch sử của người làm và báo màn đang mở tải lại."""
    add_history(conn, company_id=p.company_id, entity_type="alert", entity_id=alert_id, action=action, text=text,
                actor_user_id=p.user_id, data=data)
    publish_alert_changed(conn, p.company_id, alert_id)


@router.post("/alerts/{alert_id}/assign")
def assign(alert_id: UUID, body: AssignIn, p: Principal = Depends(require_operator)) -> dict:
    cid = p.company_id
    with transaction() as conn:
        a = lock_for_edit(conn, cid, alert_id, body.updated_at)
        # FOR SHARE: đội không bị xoá giữa lúc đang giao.
        team = conn.execute(
            "SELECT name FROM app.teams WHERE company_id = %s AND team_id = %s AND deleted_at IS NULL FOR SHARE",
            (cid, body.team_id),
        ).fetchone()
        if team is None:
            raise AppError(404, "team_not_found")
        if body.due_date < datetime.now(VN).date():
            raise AppError(422, "due_date_past")

        working = a["state"] == "assigned"
        same_team = working and a["team_id"] == body.team_id
        unchanged = same_team and a["due_date"] == body.due_date
        due = f"{body.due_date:%d/%m}"
        if same_team:
            action, text, kind = "due_changed", f"Đổi hạn {due}", "due_changed"
        elif working:
            action, text, kind = "reassigned", f"Giao lại {team['name']}, hạn {due}", "assigned"
        elif a["state"] == "unassigned":
            action, text, kind = "assigned", f"Giao {team['name']}, hạn {due}", "assigned"
        else:  # reported, concluded: giao lại; kết quả cũ khoá, kết luận bỏ (còn trong lịch sử)
            action, text, kind = "reassigned", f"Giao lại {team['name']}, hạn {due}", "reassigned"
            lock_reports(conn, alert_id)

        conn.execute(
            """UPDATE app.alerts SET state = 'assigned', team_id = %(team)s, due_date = %(due)s,
                   assigned_at = CASE WHEN %(same)s THEN assigned_at ELSE now() END,
                   assigned_by = CASE WHEN %(same)s THEN assigned_by ELSE %(uid)s END,
                   overdue_notified_at = CASE WHEN %(unchanged)s THEN overdue_notified_at END,
                   flag_new_event = false, flag_not_reduced = false,
                   conclusion_code = NULL, conclusion_note = NULL, concluded_at = NULL, concluded_by = NULL
               WHERE alert_id = %(id)s""",
            {"team": body.team_id, "due": body.due_date, "same": same_team, "unchanged": unchanged,
             "uid": p.user_id, "id": alert_id},
        )
        if unchanged:  # cùng đội, cùng hạn: chỉ bỏ nhãn, không báo lại đội
            publish_alert_changed(conn, cid, alert_id)
        else:
            if working and not same_team:
                notify(conn, company_id=cid, kind="task_cancelled", alert_id=alert_id, team_id=a["team_id"],
                       text=notification_text("task_cancelled", a["no"], a["dma_name"]))
            notify(conn, company_id=cid, kind=kind, alert_id=alert_id, team_id=body.team_id,
                   text=notification_text(kind, a["no"], a["dma_name"], due=body.due_date))
            _done(conn, p, alert_id, action, text,
                  {"team_id": str(body.team_id), "due_date": body.due_date.isoformat(), "from_state": a["state"]})
        return alert_detail(conn, p, alert_id)


@router.patch("/alerts/{alert_id}/priority")
def set_priority(alert_id: UUID, body: PriorityIn, p: Principal = Depends(require_operator)) -> dict:
    cid = p.company_id
    with transaction() as conn:
        a = lock_for_edit(conn, cid, alert_id, body.updated_at)
        if a["priority"] != body.priority:
            conn.execute("UPDATE app.alerts SET priority = %s WHERE alert_id = %s", (body.priority, alert_id))
            if body.priority == "high":
                notify(conn, company_id=cid, kind="priority_high", alert_id=alert_id, operators=True,
                       exclude_user_id=p.user_id, text=notification_text("priority_high", a["no"], a["dma_name"]))
            _done(conn, p, alert_id, "priority", f"Đổi ưu tiên: {labels.PRIORITY[body.priority]}",
                  {"from": a["priority"], "to": body.priority})
        return alert_detail(conn, p, alert_id)


@router.post("/alerts/{alert_id}/conclusion")
def save_conclusion(alert_id: UUID, body: ConclusionIn, p: Principal = Depends(require_operator)) -> dict:
    with transaction() as conn:
        a = lock_for_edit(conn, p.company_id, alert_id, body.updated_at)
        if a["state"] not in ("reported", "concluded"):
            raise AppError(409, "invalid_state")
        note = body.note.strip()
        conn.execute(
            """UPDATE app.alerts SET state = 'concluded', conclusion_code = %s, conclusion_note = %s,
                   concluded_at = now(), concluded_by = %s WHERE alert_id = %s""",
            (body.code, note, p.user_id, alert_id),
        )
        lock_reports(conn, alert_id)
        _done(conn, p, alert_id, "concluded", f"Kết luận: {labels.CONCLUSION[body.code]}",
              {"code": body.code, "note": note})
        return alert_detail(conn, p, alert_id)


@router.post("/alerts/{alert_id}/close")
def close(alert_id: UUID, body: CloseIn, p: Principal = Depends(require_operator)) -> dict:
    cid = p.company_id
    with transaction() as conn:
        a = lock_for_edit(conn, cid, alert_id, body.updated_at)
        ai_open = conn.execute(
            """SELECT EXISTS (SELECT 1 FROM app.events WHERE company_id = %s AND alert_id = %s
                                AND kind = 'LEAK' AND status = 'ONGOING') AS x""",
            (cid, alert_id),
        ).fetchone()["x"]
        if ai_open and not body.confirm_ai_open:
            raise AppError(409, "ai_still_open")
        note = body.note.strip()
        conn.execute(
            """UPDATE app.alerts SET state = 'closed', close_reason = %s, close_note = %s, closed_at = now(),
                   closed_by = %s, closed_while_ai_open = %s, flag_close_suggested = false, flag_new_event = false,
                   flag_not_reduced = false, flag_urgent = false
               WHERE alert_id = %s""",
            (body.reason, note, p.user_id, ai_open, alert_id),
        )
        lock_reports(conn, alert_id)
        if a["state"] == "assigned":
            notify(conn, company_id=cid, kind="task_cancelled", alert_id=alert_id, team_id=a["team_id"],
                   text=notification_text("task_cancelled", a["no"], a["dma_name"]))
        _done(conn, p, alert_id, "closed", f"Đóng cảnh báo: {labels.CLOSE_REASON[body.reason]}",
              {"reason": body.reason, "note": note, "closed_while_ai_open": ai_open})
        return alert_detail(conn, p, alert_id)
