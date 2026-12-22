"""Nhật ký vận hành (chỉ điều hành viên): GET/POST /op-logs, GET/PUT /op-logs/{id}, POST /op-logs/{id}/cancel.

Đặc tả: API.md mục 6. Không xoá: chỉ huỷ có lý do. Sửa ghi đè dòng + tăng version, bản trước nằm trong
app.history (data.previous). AI đọc qua app.v_ai_op_logs.
"""

from datetime import datetime
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import Principal, require_operator
from app.api.scope import VN, vn_time
from app.core.errors import AppError
from app.db.pool import transaction
from app.schemas.common import OpType
from app.services import labels
from app.services.history import add_history, list_history
from app.services.notify import publish_alert_changed
from app.services.op_logs import overlaps, read_op_logs

router = APIRouter(tags=["op_logs"])


class OpLogIn(BaseModel):
    op_type: OpType
    start_at: datetime
    end_at: datetime
    dma_ids: list[UUID]
    meter_codes: list[str] = Field(default_factory=list)
    note: str = Field(default="", max_length=4000)


class OpLogUpdate(OpLogIn):
    version: int  # bản FE đang có


class CancelIn(BaseModel):
    reason: str = Field(default="", max_length=1000)


def _clean(conn: psycopg.Connection, company_id: UUID, body: OpLogIn) -> dict:
    """Kiểm đầu vào, trả các cột để ghi."""
    start, end = vn_time(body.start_at), vn_time(body.end_at)
    if end <= start:
        raise AppError(422, "end_before_start")
    dma_ids, codes = list(dict.fromkeys(body.dma_ids)), list(dict.fromkeys(body.meter_codes))
    if not dma_ids:
        raise AppError(422, "dma_required")
    n = conn.execute("SELECT count(*) AS n FROM app.dmas WHERE company_id = %s AND dma_id = ANY(%s)",
                     (company_id, dma_ids)).fetchone()["n"]
    if n != len(dma_ids):
        raise AppError(404, "dma_not_found")
    if codes:
        rows = conn.execute(
            """SELECT meter_code,
                      bool_or(dma_id = ANY(%s) AND valid_from < %s AND (valid_to IS NULL OR valid_to > %s)) AS linked
               FROM app.meters WHERE company_id = %s AND meter_code = ANY(%s) GROUP BY meter_code""",
            (dma_ids, end, start, company_id, codes),
        ).fetchall()
        if len(rows) != len(codes):
            raise AppError(404, "meter_not_found")
        if not all(r["linked"] for r in rows):
            raise AppError(422, "meter_not_in_dma")
    return {"op_type": body.op_type, "start_at": start, "end_at": end, "dma_ids": dma_ids, "meter_codes": codes,
            "note": body.note.strip()}


def _touching_alerts(conn: psycopg.Connection, company_id: UUID, spans: list[dict]) -> dict[UUID, bool]:
    """Cảnh báo của các vùng có khoảng giao với một trong các bản `spans` → {alert_id: đã đóng}.
    Khoá cảnh báo đang mở của các vùng trước, để không ai đóng cảnh báo trong lúc đang ghi nhật ký."""
    dmas = [d for s in spans for d in s["dma_ids"]]
    conn.execute(
        """SELECT 1 FROM app.alerts WHERE company_id = %s AND dma_id = ANY(%s) AND state <> 'closed'
           ORDER BY alert_id FOR SHARE""",
        (company_id, dmas),
    )
    out: dict[UUID, bool] = {}
    for s in spans:
        for r in conn.execute(
            f"""SELECT a.alert_id, a.state = 'closed' AS closed FROM app.alerts a
                WHERE a.company_id = %(cid)s AND a.dma_id = ANY(%(dmas)s)
                  AND {overlaps('%(start)s::timestamptz', '%(end)s::timestamptz')}""",
            {"cid": company_id, "dmas": s["dma_ids"], "start": s["start_at"], "end": s["end_at"]},
        ).fetchall():
            out[r["alert_id"]] = r["closed"]
    return out


def _note_alerts(conn, p: Principal, alerts: dict[UUID, bool], verb: str, op_log_id: UUID, row: dict) -> None:
    """Lịch sử của các cảnh báo đang mở trùng giờ: ai thêm, sửa, huỷ nhật ký nào."""
    a, b = row["start_at"].astimezone(VN), row["end_at"].astimezone(VN)
    text = (f"{verb} nhật ký vận hành trùng giờ: {labels.OP_TYPE[row['op_type']]} "
            f"{a:%d/%m %H:%M}–{b:%d/%m %H:%M}")
    for alert_id, closed in alerts.items():
        if not closed:
            add_history(conn, company_id=p.company_id, entity_type="alert", entity_id=alert_id, action="op_log",
                        text=text, actor_user_id=p.user_id, data={"op_log_id": str(op_log_id)})
            publish_alert_changed(conn, p.company_id, alert_id)


def _snapshot(o: dict) -> dict:
    return {
        "version": o["version"],
        "op_type": o["op_type"],
        "start_at": o["start_at"].isoformat(),
        "end_at": o["end_at"].isoformat(),
        "dma_ids": [str(d) for d in o["dma_ids"]],
        "meter_codes": o["meter_codes"],
        "note": o["note"],
        "recorded_by": str(o["recorded_by"]),
        "recorded_at": o["recorded_at"].isoformat(),
    }


def _one(conn, company_id: UUID, op_log_id: UUID) -> dict:
    rows = read_op_logs(conn, company_id, " AND o.op_log_id = %(id)s", {"id": op_log_id})
    if not rows:
        raise AppError(404, "op_log_not_found")
    return rows[0]


def _versions(conn, company_id: UUID, current: dict) -> list[dict]:
    """Mọi phiên bản, cũ trước; bản cuối là bản hiện tại."""
    prev = [r["v"] for r in conn.execute(
        """SELECT data->'previous' AS v FROM app.history
           WHERE company_id = %s AND entity_type = 'op_log' AND entity_id = %s AND data ? 'previous'
           ORDER BY history_id""",
        (company_id, str(current["op_log_id"])),
    ).fetchall()]
    dma = {str(r["dma_id"]): r["name"] for r in conn.execute(
        "SELECT dma_id, name FROM app.dmas WHERE company_id = %s", (company_id,)).fetchall()} if prev else {}
    who = {str(r["user_id"]): r["full_name"] for r in conn.execute(
        "SELECT user_id, full_name FROM app.users WHERE company_id = %s", (company_id,)).fetchall()} if prev else {}
    out = []
    for v in prev:
        ids = v.pop("dma_ids")
        out.append({**v, "dmas": [{"dma_id": i, "name": dma.get(i, "")} for i in ids],
                    "recorded_by": who.get(v["recorded_by"], "")})
    keys = ("version", "op_type", "start_at", "end_at", "dmas", "meter_codes", "note", "recorded_by", "recorded_at")
    return [*out, {k: current[k] for k in keys}]


def _lock(conn, company_id: UUID, op_log_id: UUID) -> dict:
    o = conn.execute("SELECT * FROM app.op_logs WHERE company_id = %s AND op_log_id = %s FOR UPDATE",
                     (company_id, op_log_id)).fetchone()
    if o is None:
        raise AppError(404, "op_log_not_found")
    if o["cancelled"]:
        raise AppError(409, "op_log_cancelled")
    return o


@router.get("/op-logs")
def list_op_logs(
    include_cancelled: bool = False,
    dma_id: UUID | None = None,
    op_type: OpType | None = None,
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = None,
    p: Principal = Depends(require_operator),
) -> list[dict]:
    """from, to: nhật ký có giờ giao với khoảng hỏi."""
    where = ""
    if not include_cancelled:
        where += " AND NOT o.cancelled"
    if dma_id:
        where += " AND o.dma_ids @> ARRAY[%(dma)s::uuid]"
    if op_type:
        where += " AND o.op_type = %(type)s"
    if from_:
        where += " AND o.end_at > %(from)s"
    if to:
        where += " AND o.start_at < %(to)s"
    params = {"dma": dma_id, "type": op_type, "from": from_ and vn_time(from_), "to": to and vn_time(to)}
    with transaction() as conn:
        return read_op_logs(conn, p.company_id, where, params)


@router.get("/op-logs/{op_log_id}")
def get_op_log(op_log_id: UUID, p: Principal = Depends(require_operator)) -> dict:
    with transaction() as conn:
        o = _one(conn, p.company_id, op_log_id)
        return {**o, "versions": _versions(conn, p.company_id, o),
                "history": list_history(conn, p.company_id, "op_log", op_log_id)}


@router.post("/op-logs", status_code=201)
def create_op_log(body: OpLogIn, p: Principal = Depends(require_operator)) -> dict:
    cid = p.company_id
    with transaction() as conn:
        new = _clean(conn, cid, body)
        alerts = _touching_alerts(conn, cid, [new])
        if any(alerts.values()):
            raise AppError(409, "op_log_overlaps_closed_alert")
        op_log_id = conn.execute(
            """INSERT INTO app.op_logs (company_id, op_type, start_at, end_at, dma_ids, meter_codes, note, recorded_by)
               VALUES (%(cid)s, %(op_type)s, %(start_at)s, %(end_at)s, %(dma_ids)s, %(meter_codes)s, %(note)s, %(uid)s)
               RETURNING op_log_id""",
            {**new, "cid": cid, "uid": p.user_id},
        ).fetchone()["op_log_id"]
        add_history(conn, company_id=cid, entity_type="op_log", entity_id=op_log_id, action="created",
                    text="Thêm nhật ký vận hành", actor_user_id=p.user_id)
        _note_alerts(conn, p, alerts, "Thêm", op_log_id, new)
        return _one(conn, cid, op_log_id)


@router.put("/op-logs/{op_log_id}")
def update_op_log(op_log_id: UUID, body: OpLogUpdate, p: Principal = Depends(require_operator)) -> dict:
    cid = p.company_id
    with transaction() as conn:
        old = _lock(conn, cid, op_log_id)
        if body.version != old["version"]:
            raise AppError(409, "op_log_updated")
        new = _clean(conn, cid, body)
        # Khoá cảnh báo của cả vùng cũ lẫn vùng mới một lượt, rồi xét riêng từng bản.
        alerts = _touching_alerts(conn, cid, [old, new])
        if any(_touching_alerts(conn, cid, [old]).values()):
            raise AppError(409, "op_log_locked")
        if any(alerts.values()):
            raise AppError(409, "op_log_overlaps_closed_alert")
        version = old["version"] + 1
        conn.execute(
            """UPDATE app.op_logs SET version = %(version)s, op_type = %(op_type)s, start_at = %(start_at)s,
                   end_at = %(end_at)s, dma_ids = %(dma_ids)s, meter_codes = %(meter_codes)s, note = %(note)s,
                   recorded_by = %(uid)s, recorded_at = now(), updated_at = now()
               WHERE op_log_id = %(id)s""",
            {**new, "version": version, "uid": p.user_id, "id": op_log_id},
        )
        add_history(conn, company_id=cid, entity_type="op_log", entity_id=op_log_id, action="updated",
                    text=f"Sửa nhật ký vận hành, bản {version}", actor_user_id=p.user_id,
                    data={"previous": _snapshot(old)})
        _note_alerts(conn, p, alerts, "Sửa", op_log_id, new)
        return _one(conn, cid, op_log_id)


@router.post("/op-logs/{op_log_id}/cancel")
def cancel_op_log(op_log_id: UUID, body: CancelIn, p: Principal = Depends(require_operator)) -> dict:
    cid, reason = p.company_id, body.reason.strip()
    with transaction() as conn:
        old = _lock(conn, cid, op_log_id)
        if not reason:
            raise AppError(422, "reason_required")
        alerts = _touching_alerts(conn, cid, [old])
        if any(alerts.values()):
            raise AppError(409, "op_log_locked")
        conn.execute(
            """UPDATE app.op_logs SET cancelled = true, cancel_reason = %s, cancelled_at = now(), cancelled_by = %s,
                   updated_at = now() WHERE op_log_id = %s""",
            (reason, p.user_id, op_log_id),
        )
        add_history(conn, company_id=cid, entity_type="op_log", entity_id=op_log_id, action="cancelled",
                    text=f"Huỷ nhật ký vận hành: {reason}", actor_user_id=p.user_id, data={"reason": reason})
        _note_alerts(conn, p, alerts, "Huỷ", op_log_id, old)
        return _one(conn, cid, op_log_id)
