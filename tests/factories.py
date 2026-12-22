"""Hàm dựng dữ liệu cho test (tệp chung, trưởng nhóm giữ). Ghi thẳng DB bằng kết nối `db` của conftest.

- make_team / make_user / login: tài khoản.
- make_company: công ty thứ hai (kiểm tách công ty).
- ai_run + ev: giả AI ghi một lần chạy vào schema ai (đúng cam kết hợp đồng: seq cấp lúc kết thúc,
  sự kiện + seq + trạng thái trong một giao dịch).
- insert_alert: dựng sẵn một cảnh báo + sự kiện như bộ gom tạo ra (cho test của gói C, không phụ thuộc gom).
- add_points: điểm đo gốc vào app.bulk_meter_scada.
"""

from datetime import date, datetime, timedelta
from itertools import count
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from app.core.security import hash_password
from app.db.seed_hanoi import COMPANY_ID, DMA_44_GOP
from app.services.shared_sql import READING_COLUMNS, READING_UPSERT_SQL

VN = ZoneInfo("Asia/Ho_Chi_Minh")
PASSWORD = "matkhau-thu-123"
_PW_HASH = hash_password(PASSWORD)
_n = count(1)


def t(s: str) -> datetime:
    """'2026-12-15 05:10' → datetime giờ VN."""
    return datetime.fromisoformat(s).replace(tzinfo=VN)


# ------------------------------------------------------------------ tài khoản


def make_team(db, name: str | None = None, company_id: UUID = COMPANY_ID) -> dict:
    return db.execute(
        "INSERT INTO app.teams (company_id, name) VALUES (%s, %s) RETURNING *",
        (company_id, name or f"Đội {next(_n)}"),
    ).fetchone()


def make_user(
    db,
    email: str | None = None,
    role: str = "operator",
    team_id: UUID | None = None,
    full_name: str | None = None,
    company_id: UUID = COMPANY_ID,
    active: bool = True,
) -> dict:
    email = email or f"user{next(_n)}@test.local"
    row = db.execute(
        """INSERT INTO app.users (company_id, email, password_hash, full_name, role, team_id, is_active)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (company_id, email, _PW_HASH, full_name or email, role, team_id, active),
    ).fetchone()
    return {**row, "password": PASSWORD}


def login(client, user: dict):
    r = client.post("/v1/leakdetect/auth/login", json={"email": user["email"], "password": user["password"]})
    assert r.status_code == 200, r.text
    return client


def make_company(db, code: str = "other") -> dict:
    """Công ty thứ hai với 1 vùng, 1 đồng hồ."""
    c = db.execute(
        "INSERT INTO app.companies (code, name) VALUES (%s, %s) RETURNING *", (code, f"Công ty {code}")
    ).fetchone()
    d = db.execute(
        "INSERT INTO app.dmas (company_id, name) VALUES (%s, 'DMA X') RETURNING *", (c["company_id"],)
    ).fetchone()
    db.execute(
        """INSERT INTO app.meters (company_id, meter_code, name, dma_id, sign, valid_from)
           VALUES (%s, 'X-01', 'Đồng hồ X', %s, 1, '2026-10-01')""",
        (c["company_id"], d["dma_id"]),
    )
    return {**c, "dma_id": d["dma_id"], "meter_code": "X-01"}


# ------------------------------------------------------------------ AI giả


def ev(event_code: str, version: int = 1, **kw) -> dict:
    """Một phiên bản sự kiện (ai.event_version) với giá trị mặc định hợp lệ: nghi rò rỉ mới ở vùng gộp DMA 44.1 + 44.3 + 44.4."""
    base = {
        "event_code": event_code,
        "version": version,
        "change_reason": "NEW",
        "dma_id": DMA_44_GOP,
        "meter_codes": ["70101"],
        "kind": "LEAK",
        "stream": "NIGHT",
        "status": "ONGOING",
        "started_at_est": t("2026-12-13 01:00"),
        "detected_at": t("2026-12-15 05:10"),
        "close_suggested_at": None,
        "ended_at": None,
        "retracted_at": None,
        "excess_m3h": 6.4,
        "lost_m3": 333.0,
        "trend": "STABLE",
        "urgent": False,
        "severity_reasons": ["PERSISTENT"],
        "confidence": "MEDIUM",
        "confidence_reasons": [],
        "detected_by": ["NIGHT_COUNT"],
        "op_log_overlap": [],
        "note": "Lưu lượng đêm cao hơn bình thường",
        "data_basis": "FULL",
    }
    base.update(kw)
    return base


_EV_COLS = list(ev("x").keys())


def ai_run(
    db,
    versions: list[dict] = (),
    status: str = "SUCCEEDED",
    company_id: UUID = COMPANY_ID,
    kind: str = "DETECT",
    data_until: datetime | None = None,
    changed_at: datetime | None = None,
) -> dict:
    """Giả một lần chạy AI đã xong: ghi ai.run + ai.event_version trong một giao dịch. Trả {run_id, seq}."""
    data_until = data_until or datetime.now(VN).replace(second=0, microsecond=0) + timedelta(minutes=next(_n))
    with db.transaction():
        run_id = db.execute(
            """INSERT INTO ai.run (company_id, kind, data_until, status, started_at)
               VALUES (%s, %s, %s, 'RUNNING', now()) RETURNING run_id""",
            (company_id, kind, data_until),
        ).fetchone()["run_id"]
        for v in versions if status != "FAILED" else []:
            cols = _EV_COLS + ["company_id", "run_id", "changed_at"]
            vals = [v[c] for c in _EV_COLS] + [company_id, run_id, v.get("changed_at") or changed_at or datetime.now(VN)]
            db.execute(
                f"INSERT INTO ai.event_version ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                [Jsonb(x) if isinstance(x, dict) else x for x in vals],
            )
        seq = db.execute(
            """INSERT INTO ai.seq_counter (company_id, last_seq) VALUES (%s, 1)
               ON CONFLICT (company_id) DO UPDATE SET last_seq = ai.seq_counter.last_seq + 1
               RETURNING last_seq""",
            (company_id,),
        ).fetchone()["last_seq"]
        db.execute(
            "UPDATE ai.run SET status = %s, seq = %s, finished_at = now() WHERE run_id = %s", (status, seq, run_id)
        )
    return {"run_id": run_id, "seq": seq, "data_until": data_until}


# ------------------------------------------------------------------ cảnh báo dựng sẵn


def insert_alert(
    db,
    dma_id: UUID = DMA_44_GOP,
    state: str = "unassigned",
    events: list[dict] | None = None,
    team_id: UUID | None = None,
    due_date: date | None = None,
    company_id: UUID = COMPANY_ID,
    priority: str = "normal",
    alerted_at: datetime | None = None,
    closed: dict | None = None,
) -> dict:
    """Cảnh báo + sự kiện như bộ gom tạo ra. events: danh sách ev(...) (mặc định 1 lần nghi rò rỉ đang diễn ra).
    closed: {"reason": "REPAIRED", "at": datetime} khi state='closed'."""
    events = events if events is not None else [ev(f"E-T-{uuid4().hex[:8]}")]
    dma = db.execute("SELECT name FROM app.dmas WHERE dma_id = %s", (dma_id,)).fetchone()
    no = db.execute(
        "UPDATE app.companies SET alert_seq = alert_seq + 1 WHERE company_id = %s RETURNING alert_seq", (company_id,)
    ).fetchone()["alert_seq"]
    leak = [e for e in events if e["kind"] == "LEAK"]
    last = leak[-1] if leak else None
    if state in ("assigned", "reported", "concluded") and team_id is None:
        raise ValueError("state cần team_id")
    a = db.execute(
        """INSERT INTO app.alerts (company_id, alert_no, dma_id, dma_name, state, priority, alerted_at,
               leak_started_at, latest_excess_m3h, event_count, team_id, due_date, assigned_at,
               conclusion_code, concluded_at, close_reason, closed_at,
               flag_urgent, flag_close_suggested)
           VALUES (%(c)s, %(no)s, %(d)s, %(dn)s, %(st)s, %(pr)s, %(at)s, %(ls)s, %(ex)s, %(n)s, %(team)s, %(due)s,
                   CASE WHEN %(team)s::uuid IS NOT NULL THEN now() END,
                   CASE WHEN %(st)s = 'concluded' THEN 'confirmed_leak' END,
                   CASE WHEN %(st)s = 'concluded' THEN now() END,
                   %(cr)s, %(ca)s, %(urg)s, %(cs)s)
           RETURNING *""",
        {
            "c": company_id,
            "no": no,
            "d": dma_id,
            "dn": dma["name"],
            "st": state,
            "pr": priority,
            "at": alerted_at or (events[0]["detected_at"] if events else datetime.now(VN)),
            "ls": last["started_at_est"] if last else None,
            "ex": last["excess_m3h"] if last else None,
            "n": len(events),
            "team": team_id,
            "due": due_date or (date.today() + timedelta(days=3) if team_id else None),
            "cr": (closed or {}).get("reason") if state == "closed" else None,
            "ca": (closed or {}).get("at", datetime.now(VN)) if state == "closed" else None,
            "urg": any(e["urgent"] and e["status"] in ("ONGOING", "CLOSE_SUGGESTED") for e in leak),
            "cs": bool(leak) and not any(e["status"] == "ONGOING" for e in leak),
        },
    ).fetchone()
    for i, e in enumerate(events, start=1):
        cols = _EV_COLS + ["company_id", "alert_id", "seq_no", "run_id", "changed_at"]
        vals = [e[c] for c in _EV_COLS] + [company_id, a["alert_id"], i, 0, datetime.now(VN)]
        db.execute(
            f"INSERT INTO app.events ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", vals
        )
    return a


# ------------------------------------------------------------------ số đo


def add_points(db, meter_code: str, parameter: str, points: list[tuple[datetime, float]], received_at: datetime | None = None,
               company_id: UUID = COMPANY_ID) -> None:
    """Ghi số đo của một thông số như worker (READING_UPSERT_SQL)."""
    assert parameter in READING_COLUMNS
    for at, value in points:
        row = {c: None for c in READING_COLUMNS}
        row.update({parameter: value, "company_id": company_id, "meter_code": meter_code, "measured_at": at,
                    "received_at": received_at})
        db.execute(READING_UPSERT_SQL, row)
