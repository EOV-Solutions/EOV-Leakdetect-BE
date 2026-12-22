"""Kết quả hiện trường: POST /alerts/{id}/field-reports, PUT /field-reports/{id} (multipart, chỉ hiện trường);
xem ảnh: GET /field-reports/{id}/photos/{tên}.

Đặc tả: API.md mục 5. Ảnh gửi lên MinIO ngoài giao dịch (không giữ khoá cảnh báo trong lúc gửi), nên điều kiện
được kiểm hai lần: trước khi gửi ảnh và lúc ghi; ghi hỏng thì gỡ ảnh vừa gửi.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, File, Form, Response, UploadFile

from app.api.deps import Principal, current_principal, require_field
from app.api.scope import vn_time
from app.core.errors import AppError
from app.db.pool import fetch_one, transaction
from app.schemas.common import FieldResult
from app.services import labels, photos as photo_store
from app.services.alerts import REPORT_SQL, lock_alert, report_out
from app.services.history import add_history
from app.services.notify import notification_text, notify, publish_alert_changed

router = APIRouter(tags=["field_reports"])

Code = Annotated[str | None, Form(max_length=50)]
Size = Annotated[float | None, Form(ge=0, le=1e6, allow_inf_nan=False)]


def report_fields(
    result: Annotated[FieldResult, Form()],
    item_code: Code = None,
    cause_code: Code = None,
    diameter_mm: Size = None,
    material: Code = None,
    loss_lpm: Size = None,
    started_at: Annotated[datetime | None, Form()] = None,
    ended_at: Annotated[datetime | None, Form()] = None,
    note: Annotated[str, Form(max_length=4000)] = "",
) -> dict:
    start, end = started_at and vn_time(started_at), ended_at and vn_time(ended_at)
    if start and end and end < start:
        raise AppError(422, "end_before_start")
    leak = result != "no_leak"  # không phát hiện rò: không có hạng mục, nguyên nhân…
    return {
        "result": result,
        "item_code": item_code if leak else None,
        "cause_code": cause_code if leak else None,
        "diameter_mm": diameter_mm if leak else None,
        "material": material if leak else None,
        "loss_lpm": loss_lpm if leak else None,
        "started_at": start,
        "ended_at": end,
        "note": note.strip(),
    }


def _report(conn: psycopg.Connection, company_id: UUID, where: str, params: dict) -> dict | None:
    return conn.execute(REPORT_SQL + where, {**params, "cid": company_id}).fetchone()


def _changed(conn, p: Principal, a: dict, action: str, verb: str, result: str) -> None:
    add_history(conn, company_id=p.company_id, entity_type="alert", entity_id=a["alert_id"], action=action,
                text=f"{verb}: {labels.FIELD_RESULT[result]}", actor_user_id=p.user_id,
                data={"result": result, "team_id": str(p.team_id)})
    publish_alert_changed(conn, p.company_id, a["alert_id"])


@router.post("/alerts/{alert_id}/field-reports", status_code=201)
def submit(
    alert_id: UUID,
    response: Response,
    fields: Annotated[dict, Depends(report_fields)],
    client_ref: Annotated[UUID | None, Form()] = None,
    photos: Annotated[list[UploadFile] | None, File()] = None,
    p: Principal = Depends(require_field),
) -> dict:
    cid = p.company_id

    def check(conn) -> tuple[dict, dict | None]:
        """(cảnh báo đã khoá, kết quả đã nhận trước đó của lần gửi này)."""
        a = lock_alert(conn, cid, alert_id)
        if client_ref:
            sent = _report(conn, cid, " AND r.client_ref = %(ref)s", {"ref": client_ref})
            if sent:
                if sent["alert_id"] != alert_id or sent["submitted_by"] != p.user_id:
                    raise AppError(422, "invalid_input")
                return a, sent
        if p.team_id is None or a["team_id"] != p.team_id:
            raise AppError(403, "not_your_task")
        if a["state"] == "closed":
            raise AppError(409, "alert_closed")
        if a["state"] != "assigned":
            raise AppError(409, "invalid_state")
        return a, None

    with transaction() as conn:
        _, sent = check(conn)
    if sent:
        response.status_code = 200
        return report_out(sent)

    rid = uuid4()  # có trước khi ghi: ảnh nằm trong thư mục mang mã kết quả
    keys = photo_store.upload(rid, photo_store.read_photos(photos or []))
    try:
        with transaction() as conn:
            a, sent = check(conn)
            if not sent:
                conn.execute(
                    """INSERT INTO app.field_reports (report_id, company_id, alert_id, team_id, client_ref, result, item_code,
                           cause_code, diameter_mm, material, loss_lpm, started_at, ended_at, note, photo_urls,
                           submitted_by)
                       VALUES (%(rid)s, %(cid)s, %(aid)s, %(team)s, %(ref)s, %(result)s, %(item_code)s, %(cause_code)s,
                           %(diameter_mm)s, %(material)s, %(loss_lpm)s, %(started_at)s, %(ended_at)s, %(note)s,
                           %(keys)s, %(uid)s)""",
                    {**fields, "rid": rid, "cid": cid, "aid": alert_id, "team": p.team_id, "ref": client_ref, "keys": keys,
                     "uid": p.user_id},
                )
                conn.execute("UPDATE app.alerts SET state = 'reported' WHERE alert_id = %s", (alert_id,))
                notify(conn, company_id=cid, kind="field_report", alert_id=alert_id, operators=True,
                       text=notification_text("field_report", a["no"], a["dma_name"]))
                _changed(conn, p, a, "field_report", "Hiện trường gửi kết quả", fields["result"])
                return report_out(_report(conn, cid, " AND r.report_id = %(id)s", {"id": rid}))
    except Exception:
        photo_store.remove(keys)
        raise
    # Hai lần gửi cùng client_ref chạy song song: lần kia đã ghi trước.
    photo_store.remove(keys)
    response.status_code = 200
    return report_out(sent)


@router.put("/field-reports/{report_id}")
def update(
    report_id: UUID,
    fields: Annotated[dict, Depends(report_fields)],
    photos: Annotated[list[UploadFile] | None, File()] = None,
    remove_photo_urls: Annotated[list[str] | None, Form()] = None,
    p: Principal = Depends(require_field),
) -> dict:
    cid, drop = p.company_id, set(remove_photo_urls or [])

    def check(conn) -> tuple[dict, dict]:
        r = _report(conn, cid, " AND r.report_id = %(id)s", {"id": report_id})
        if r is None:
            raise AppError(404, "report_not_found")
        a = lock_alert(conn, cid, r["alert_id"])  # khoá cảnh báo trước, rồi đọc lại kết quả
        r = _report(conn, cid, " AND r.report_id = %(id)s", {"id": report_id})
        if p.team_id is None or r["team_id"] != p.team_id or a["team_id"] != p.team_id:
            raise AppError(403, "not_your_task")
        if a["state"] == "closed":
            raise AppError(409, "alert_closed")
        if r["locked_at"] is not None:
            raise AppError(409, "report_locked")
        return a, r

    with transaction() as conn:
        check(conn)
    keys = photo_store.upload(report_id, photo_store.read_photos(photos or []))
    try:
        with transaction() as conn:
            a, r = check(conn)
            dropped = [k for k in r["photo_urls"] if photo_store.photo_url(k) in drop]
            conn.execute(
                """UPDATE app.field_reports SET result = %(result)s, item_code = %(item_code)s,
                       cause_code = %(cause_code)s, diameter_mm = %(diameter_mm)s, material = %(material)s,
                       loss_lpm = %(loss_lpm)s, started_at = %(started_at)s, ended_at = %(ended_at)s, note = %(note)s,
                       photo_urls = %(keys)s, updated_at = now(), updated_by = %(uid)s
                   WHERE report_id = %(id)s""",
                {**fields, "keys": [k for k in r["photo_urls"] if k not in dropped] + keys, "uid": p.user_id,
                 "id": report_id},
            )
            _changed(conn, p, a, "field_report_updated", "Hiện trường sửa kết quả", fields["result"])
            out = report_out(_report(conn, cid, " AND r.report_id = %(id)s", {"id": report_id}))
    except Exception:
        photo_store.remove(keys)
        raise
    photo_store.remove(dropped)
    return out


@router.get("/field-reports/{report_id}/photos/{name}")
def photo(report_id: UUID, name: str, p: Principal = Depends(current_principal)) -> Response:
    """Quyền như xem cảnh báo: hiện trường chỉ xem khi cảnh báo chưa đóng và đang giao cho đội mình."""
    key = f"{report_id}/{name}"
    r = fetch_one(
        """SELECT a.team_id, a.state FROM app.field_reports r JOIN app.alerts a ON a.alert_id = r.alert_id
           WHERE r.company_id = %s AND r.report_id = %s AND %s = ANY(r.photo_urls)""",
        (p.company_id, report_id, key),
    )
    if r is None or (p.is_field and (p.team_id is None or r["team_id"] != p.team_id or r["state"] == "closed")):
        raise AppError(404, "photo_not_found")
    data, mime = photo_store.read(key)
    # Tên ảnh không dùng lại nên trình duyệt giữ được lâu; chỉ giữ ở máy người xem.
    return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=86400, immutable",
                                                    "X-Content-Type-Options": "nosniff"})
