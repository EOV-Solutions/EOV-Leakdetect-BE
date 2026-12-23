"""Đọc và khoá cảnh báo, dùng chung cho /alerts, /my-tasks, /field-reports, /op-logs. Đặc tả: API.md mục 4, 5, 6."""

from datetime import datetime
from uuid import UUID

import psycopg

from app.api.deps import Principal
from app.api.scope import vn_time
from app.core.errors import AppError
from app.schemas.common import alert_no
from app.services.history import list_history
from app.services.op_logs import read_op_logs
from app.services.photos import photo_url
from app.services.shared_sql import ALERT_FLAGS_EXPR, LINK_CURRENT

# Lần mới nhất của cảnh báo a: seq_no lớn nhất trong các lần nghi rò rỉ chưa rút lại; không có thì seq_no lớn nhất.
# Lần đã kết thúc: excess_m3h có thể âm nên không trả phần vượt, chỉ trả lượng nước mất (tài liệu AI 22/12, mục 2.3).
SUMMARY_SQL = f"""
SELECT a.*, c.alert_prefix, t.name AS team_name, {ALERT_FLAGS_EXPR} AS flags,
       CASE WHEN le.status IS DISTINCT FROM 'ENDED' THEN a.latest_excess_m3h END AS shown_excess_m3h,
       le.lost_m3 AS latest_lost_m3
FROM app.alerts a
JOIN app.companies c ON c.company_id = a.company_id
LEFT JOIN app.teams t ON t.team_id = a.team_id
LEFT JOIN ai.dma_status ds ON ds.company_id = a.company_id AND ds.dma_id = a.dma_id
LEFT JOIN LATERAL (
    SELECT e.status, e.lost_m3 FROM app.events e WHERE e.alert_id = a.alert_id
    ORDER BY (e.kind = 'LEAK' AND e.status <> 'RETRACTED') DESC, e.seq_no DESC LIMIT 1
) le ON true
WHERE a.company_id = %(cid)s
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
        "latest_excess_m3h": r["shown_excess_m3h"],
        "latest_lost_m3": r["latest_lost_m3"],
        "team_id": r["team_id"],
        "team_name": r["team_name"],
        "due_date": r["due_date"],
        "closed_at": r["closed_at"],
        "close_reason": r["close_reason"],
        "updated_at": r["updated_at"],
    }


_EVENTS_SQL = """
SELECT alert_id, event_code, seq_no, kind, stream, status, started_at_est, detected_at, close_suggested_at, ended_at,
       retracted_at, excess_m3h, lost_m3, trend, urgent, severity_reasons, confidence, confidence_reasons,
       detected_by, op_log_overlap, note, data_basis, meter_codes
FROM app.events WHERE company_id = %s AND alert_id = ANY(%s) ORDER BY alert_id, seq_no
"""


def _rule_names(conn: psycopg.Connection, company_id: UUID) -> dict[str, str]:
    rows = conn.execute(
        """SELECT r->>'code' AS code, coalesce(r->>'name_vi', r->>'name') AS name
           FROM ai.method m CROSS JOIN LATERAL jsonb_array_elements(m.rules) r
           WHERE m.company_id = %s AND m.is_current AND jsonb_typeof(m.rules) = 'array'""",
        (company_id,),
    ).fetchall()
    return {r["code"]: r["name"] for r in rows if r["code"] and r["name"]}


def events_of(conn: psycopg.Connection, company_id: UUID, alert_ids: list[UUID]) -> dict[UUID, list[dict]]:
    """Các lần (LeakEvent) theo từng cảnh báo, theo seq_no."""
    names = _rule_names(conn, company_id)
    out: dict[UUID, list[dict]] = {i: [] for i in alert_ids}
    for e in conn.execute(_EVENTS_SQL, (company_id, alert_ids)).fetchall():
        aid = e.pop("alert_id")
        e["detected_by"] = [{"code": c, "name": names.get(c, c)} for c in e["detected_by"]]
        out[aid].append(e)
    return out


def meters_of(conn: psycopg.Connection, company_id: UUID, dma_ids: list[UUID]) -> dict[UUID, list[dict]]:
    """Đồng hồ đang gắn với từng vùng, kèm chiều."""
    out: dict[UUID, list[dict]] = {i: [] for i in dma_ids}
    for m in conn.execute(
        f"""SELECT l.dma_id, l.meter_code, l.name, l.sign FROM app.meters l
            WHERE l.company_id = %s AND l.dma_id = ANY(%s) AND {LINK_CURRENT}
            ORDER BY l.sign DESC, l.meter_code""",
        (company_id, dma_ids),
    ).fetchall():
        out[m.pop("dma_id")].append(m)
    return out


REPORT_SQL = """
SELECT r.*, u.full_name AS submitted_by_name, t.name AS team_name
FROM app.field_reports r
JOIN app.users u ON u.user_id = r.submitted_by
JOIN app.teams t ON t.team_id = r.team_id
WHERE r.company_id = %(cid)s
"""


def _num(v) -> float | None:
    return None if v is None else float(v)


def report_out(r: dict) -> dict:
    return {
        "report_id": r["report_id"],
        "alert_id": r["alert_id"],
        "submitted_at": r["submitted_at"],
        "submitted_by": r["submitted_by_name"],
        "team_name": r["team_name"],
        "result": r["result"],
        "item_code": r["item_code"],
        "cause_code": r["cause_code"],
        "diameter_mm": _num(r["diameter_mm"]),
        "material": r["material"],
        "loss_lpm": _num(r["loss_lpm"]),
        "started_at": r["started_at"],
        "ended_at": r["ended_at"],
        "note": r["note"],
        "photos": [{"url": photo_url(k)} for k in r["photo_urls"]],
        "locked": r["locked_at"] is not None,
    }


def alert_detail(conn: psycopg.Connection, p: Principal, alert_id: UUID) -> dict:
    """AlertDetail. Hiện trường chỉ thấy cảnh báo chưa đóng đang giao cho đội mình; còn lại 404."""
    cid = p.company_id
    a = conn.execute(SUMMARY_SQL + " AND a.alert_id = %(id)s", {"cid": cid, "id": alert_id}).fetchone()
    if a is None or (p.is_field and (p.team_id is None or a["team_id"] != p.team_id or a["state"] == "closed")):
        raise AppError(404, "alert_not_found")
    names = {
        r["user_id"]: r["full_name"]
        for r in conn.execute(
            "SELECT user_id, full_name FROM app.users WHERE company_id = %s AND user_id = ANY(%s)",
            (cid, [u for u in (a["concluded_by"], a["closed_by"]) if u]),
        ).fetchall()
    }
    reports = conn.execute(
        REPORT_SQL + " AND r.alert_id = %(id)s ORDER BY r.submitted_at, r.report_id", {"cid": cid, "id": alert_id}
    ).fetchall()
    return {
        **summary_out(a),
        "events": events_of(conn, cid, [alert_id])[alert_id],
        "meters": meters_of(conn, cid, [a["dma_id"]])[a["dma_id"]],
        "op_logs": read_op_logs(conn, cid, overlap_alert_id=alert_id),
        "field_reports": [report_out(r) for r in reports],
        "conclusion": {
            "code": a["conclusion_code"],
            "note": a["conclusion_note"] or "",
            "saved_at": a["concluded_at"],
            "saved_by": names.get(a["concluded_by"], ""),
        } if a["conclusion_code"] else None,
        "closure": {
            "reason": a["close_reason"],
            "note": a["close_note"] or "",
            "closed_at": a["closed_at"],
            "closed_by": names.get(a["closed_by"], ""),
            "closed_while_ai_open": a["closed_while_ai_open"],
        } if a["state"] == "closed" else None,
        "history": list_history(conn, cid, "alert", alert_id),
    }


def lock_alert(conn: psycopg.Connection, company_id: UUID, alert_id: UUID) -> dict:
    """Khoá dòng cảnh báo tới hết giao dịch (gom và người khác phải chờ). Kèm `no` = số để hiện."""
    a = conn.execute(
        """SELECT a.*, c.alert_prefix FROM app.alerts a JOIN app.companies c ON c.company_id = a.company_id
           WHERE a.company_id = %s AND a.alert_id = %s FOR UPDATE OF a""",
        (company_id, alert_id),
    ).fetchone()
    if a is None:
        raise AppError(404, "alert_not_found")
    return {**a, "no": alert_no(a["alert_prefix"], a["alert_no"])}


def lock_for_edit(conn: psycopg.Connection, company_id: UUID, alert_id: UUID, updated_at: datetime | None) -> dict:
    """Khoá cảnh báo để điều hành viên sửa: đã đóng hoặc người khác vừa sửa thì 409."""
    a = lock_alert(conn, company_id, alert_id)
    if a["state"] == "closed":
        raise AppError(409, "alert_closed")
    if updated_at is not None and vn_time(updated_at) != a["updated_at"]:
        raise AppError(409, "alert_updated")
    return a


def lock_reports(conn: psycopg.Connection, alert_id: UUID) -> None:
    """Khoá mọi kết quả hiện trường của cảnh báo (kết luận, giao lại, đóng)."""
    conn.execute("UPDATE app.field_reports SET locked_at = now() WHERE alert_id = %s AND locked_at IS NULL", (alert_id,))
