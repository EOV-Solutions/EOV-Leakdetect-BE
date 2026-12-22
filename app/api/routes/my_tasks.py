"""Việc của tôi (chỉ hiện trường): GET /my-tasks. Đặc tả: API.md mục 5."""

from fastapi import APIRouter, Depends

from app.api.deps import Principal, require_field
from app.db.pool import transaction
from app.services.alerts import REPORT_SQL, SUMMARY_SQL, events_of, meters_of, report_out, summary_out

router = APIRouter(tags=["my_tasks"])


@router.get("/my-tasks")
def my_tasks(p: Principal = Depends(require_field)) -> list[dict]:
    if p.team_id is None:
        return []
    cid, params = p.company_id, {"cid": p.company_id, "team": p.team_id}
    with transaction() as conn:
        alerts = conn.execute(
            SUMMARY_SQL + """ AND a.team_id = %(team)s AND a.state <> 'closed'
            ORDER BY (a.state = 'assigned') DESC, a.due_date, a.alerted_at DESC""",
            params,
        ).fetchall()
        ids = [a["alert_id"] for a in alerts]
        events = events_of(conn, cid, ids)
        meters = meters_of(conn, cid, list({a["dma_id"] for a in alerts}))
        reports = {  # cũ trước nên bản mới nhất ghi đè
            r["alert_id"]: r for r in conn.execute(
                REPORT_SQL + """ AND r.team_id = %(team)s AND r.alert_id = ANY(%(ids)s)
                ORDER BY r.submitted_at, r.report_id""",
                {**params, "ids": ids},
            ).fetchall()
        }
    return [
        {
            "alert": summary_out(a),
            "events": events[a["alert_id"]],
            "meters": meters[a["dma_id"]],
            "my_report": report_out(reports[a["alert_id"]]) if a["alert_id"] in reports else None,
            "active": a["state"] == "assigned",
        }
        for a in alerts
    ]
