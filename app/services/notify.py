"""Thông báo trong app + đẩy tin qua kênh SSE.

Gọi trong giao dịch của thay đổi: dòng thông báo và tín hiệu pg_notify cùng commit hoặc cùng huỷ.
Postgres chỉ phát pg_notify khi giao dịch commit, nên tiến trình nào (API hay việc nền) tạo thông báo
thì mọi tiến trình API đang giữ kết nối SSE đều nhận được (xem app/services/broker.py).

Người nhận theo bảng "Ai nhận thông báo gì" (thiết kế Phần 7):
  | Khi nào                                   | Điều hành viên | Đội được giao     |
  | Cảnh báo mới                              | ✓              |                   |
  | Nghi rò rỉ lần N · Nghi rò rỉ trở lại           | ✓              | ✓ nếu đang giao   |
  | Chưa giảm sau sửa · Đề xuất đóng          | ✓              |                   |
  | Khẩn cấp                             | ✓              | ✓ nếu đang giao   |
  | Ưu tiên tăng lên Cao                      | ✓              |                   |
  | Hiện trường gửi kết quả                   | ✓              |                   |
  | Được giao, giao lại, đổi hạn, huỷ việc    |                | ✓                 |
  | Quá hạn                                   | ✓              | ✓                 |
"Đang giao" = cảnh báo ở trạng thái 'assigned' (đội đang đi làm). Người làm thao tác không tự nhận thông báo của mình.
"""

import json
from uuid import UUID

import psycopg

CHANNEL = "ld_events"

KINDS = (
    "new_alert",  # Cảnh báo mới
    "leak_event_n",  # Nghi rò rỉ lần N
    "leak_resumed",  # Nghi rò rỉ trở lại
    "not_reduced_after_repair",  # Chưa giảm sau sửa
    "close_suggested",  # Đề xuất đóng
    "urgent",  # Khẩn cấp
    "event_retracted",  # Lần N đã rút lại khi đội đang làm: điều hành viên quyết có huỷ việc không
    "priority_high",  # Ưu tiên tăng lên Cao
    "field_report",  # Hiện trường gửi kết quả
    "assigned",  # Được giao
    "reassigned",  # Giao lại (đội mới nhận)
    "due_changed",  # Đổi hạn
    "task_cancelled",  # Huỷ việc (đội cũ khi giao đội khác, hoặc khi đóng lúc đội đang làm)
    "overdue",  # Quá hạn
)


def _publish(conn: psycopg.Connection, payload: dict) -> None:
    conn.execute("SELECT pg_notify(%s, %s)", (CHANNEL, json.dumps(payload, default=str)))


def notify(
    conn: psycopg.Connection,
    *,
    company_id: UUID,
    kind: str,
    text: str,
    alert_id: UUID | None = None,
    operators: bool = False,
    team_id: UUID | None = None,
    user_ids: tuple | list = (),
    exclude_user_id: UUID | None = None,
) -> list[UUID]:
    """Tạo thông báo cho người nhận và đẩy tin. Trả danh sách user_id đã nhận.

    operators=True: mọi điều hành viên đang hoạt động của công ty.
    team_id: mọi người hiện trường đang hoạt động của đội đó.
    """
    if kind not in KINDS:
        raise ValueError(f"kind không hợp lệ: {kind}")
    rows = conn.execute(
        """SELECT user_id FROM app.users
           WHERE company_id = %(cid)s AND is_active AND deleted_at IS NULL
             AND ((%(ops)s AND role = 'operator')
                  OR (%(team)s::uuid IS NOT NULL AND role = 'field' AND team_id = %(team)s::uuid)
                  OR user_id = ANY(%(uids)s::uuid[]))
             AND user_id IS DISTINCT FROM %(ex)s::uuid""",
        {"cid": company_id, "ops": operators, "team": team_id, "uids": list(user_ids), "ex": exclude_user_id},
    ).fetchall()
    recipients = [r["user_id"] for r in rows]
    for uid in recipients:
        n = conn.execute(
            """INSERT INTO app.notifications (company_id, user_id, kind, text, alert_id)
               VALUES (%s, %s, %s, %s, %s) RETURNING notification_id, created_at""",
            (company_id, uid, kind, text, alert_id),
        ).fetchone()
        _publish(
            conn,
            {
                "type": "notification",
                "company_id": str(company_id),
                "user_id": str(uid),
                "notification": {
                    "notification_id": str(n["notification_id"]),
                    "kind": kind,
                    "text": text,
                    "alert_id": str(alert_id) if alert_id else None,
                    "created_at": n["created_at"].isoformat(),
                    "read": False,
                },
            },
        )
    return recipients


def publish_alert_changed(conn: psycopg.Connection, company_id: UUID, alert_id: UUID) -> None:
    """Báo mọi màn đang mở của công ty: cảnh báo này vừa đổi, tải lại nếu đang xem.
    Không chứa nội dung; FE gọi lại API (API tự kiểm quyền)."""
    _publish(conn, {"type": "alert_changed", "company_id": str(company_id), "alert_id": str(alert_id)})


_LABEL = {
    "new_alert": "Cảnh báo mới",
    "leak_event_n": "Nghi rò rỉ lần {n}",
    "leak_resumed": "Nghi rò rỉ trở lại",
    "not_reduced_after_repair": "Chưa giảm sau sửa",
    "close_suggested": "Đề xuất đóng",
    "urgent": "Khẩn cấp",
    "event_retracted": "Lần {n} đã rút lại",
    "priority_high": "Ưu tiên tăng lên Cao",
    "field_report": "Hiện trường gửi kết quả",
    "assigned": "Được giao",
    "reassigned": "Giao lại",
    "due_changed": "Đổi hạn",
    "task_cancelled": "Huỷ việc",
    "overdue": "Quá hạn",
}


def notification_text(kind: str, alert_no: str, dma_name: str, n: int | None = None, due=None) -> str:
    """Câu thông báo thống nhất: "Nghi rò rỉ lần 2: C-0007 · DMA 44.1", "Được giao: C-0007 · DMA 44.1, hạn 20/12"."""
    label = _LABEL[kind].format(n=n)
    text = f"{label}: {alert_no} · {dma_name}"
    if due is not None and kind in ("assigned", "reassigned", "due_changed"):
        text += f", hạn {due:%d/%m}"
    return text
