"""Người dùng, đội, thông báo, tổng quan, tình trạng AI (API.md mục 7, 8)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.db.pool import transaction
from tests.catalog import COMPANY_ID, DMA_34, DMA_44_GOP, DMA_442
from app.services.gom import gom_company
from app.services.notify import notify
from tests import factories
from tests.factories import VN, add_points, ai_run, ev, insert_alert, t

API = "/v1/leakdetect"
NOWHERE = "00000000-0000-0000-0000-000000000000"
NEW = {"email": "moi@test.local", "full_name": "Người Mới", "role": "field", "team_id": None, "password": "matkhau123"}


def err(r, status, code):
    assert (r.status_code, r.json()["detail"]) == (status, code), r.text


@pytest.fixture
def other(db):
    """Công ty khác: có một đội, một người."""
    c = factories.make_company(db)
    c["team"] = factories.make_team(db, "Đội X", company_id=c["company_id"])
    c["user"] = factories.make_user(db, email="nguoi-x@test.local", role="field", team_id=c["team"]["team_id"],
                                    company_id=c["company_id"])
    return c


ADMIN_CALLS = [
    ("GET", "/users", None), ("POST", "/users", NEW), ("PUT", f"/users/{NOWHERE}", NEW), ("DELETE", f"/users/{NOWHERE}", None),
    ("PUT", f"/users/{NOWHERE}/team", {"team_id": None}), ("GET", "/teams", None), ("POST", "/teams", {"name": "A"}),
    ("PUT", f"/teams/{NOWHERE}", {"name": "A"}), ("DELETE", f"/teams/{NOWHERE}", None),
    ("GET", "/overview", None), ("GET", "/overview/compare", None), ("GET", "/overview/dma-days", None),
    ("GET", "/ai/status", None),
]


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_CALLS)
def test_operator_only(client, field_client, method, path, body):
    assert client.request(method, API + path, json=body).status_code == 401
    err(field_client.request(method, API + path, json=body), 403, "forbidden")


def test_system_admin_has_no_business_api(db, app):
    db.execute("INSERT INTO app.users (email, password_hash, full_name, role) VALUES ('sys@test.local', %s, 'S', 'system_admin')",
               (factories._PW_HASH,))
    c = factories.login(TestClient(app), {"email": "sys@test.local", "password": factories.PASSWORD})
    for path in ("/users", "/overview", "/notifications"):
        err(c.get(API + path), 403, "forbidden")


# ---------------------------------------------------------------- người dùng


def test_users_list_own_company(op_client, field_user, other):
    rows = op_client.get(f"{API}/users").json()
    assert {u["email"] for u in rows} == {"dieuhanh@test.local", "hientruong1@test.local"}
    u = next(x for x in rows if x["role"] == "field")
    assert set(u) == {"user_id", "email", "full_name", "role", "team_id", "team_name", "active", "last_login_at"}
    assert u["team_name"] == "Đội dò rò 1" and u["active"] is True


def test_user_create(db, app, op_client, team, other):
    r = op_client.post(f"{API}/users", json={**NEW, "email": " Moi@Test.Local ", "team_id": str(team["team_id"])})
    assert r.status_code == 201 and r.json()["email"] == "moi@test.local" and r.json()["team_name"] == "Đội dò rò 1"
    assert "password" not in r.text
    factories.login(TestClient(app), {"email": "moi@test.local", "password": "matkhau123"})
    err(op_client.post(f"{API}/users", json={**NEW, "email": "MOI@test.local"}), 409, "email_taken")
    err(op_client.post(f"{API}/users", json={**NEW, "email": "nguoi-x@test.local"}), 409, "email_taken")  # cả công ty khác
    for pw in ("ngan", None):
        err(op_client.post(f"{API}/users", json={**NEW, "email": "b@test.local", "password": pw}), 422, "password_too_short")
    err(op_client.post(f"{API}/users", json={**NEW, "email": "b@test.local", "password": "ă" * 60}), 422, "password_too_long")
    err(op_client.post(f"{API}/users", json={**NEW, "email": "khong-phai-email"}), 422, "invalid_input")
    err(op_client.post(f"{API}/users", json={**NEW, "email": "b@test.local", "full_name": "  "}), 422, "invalid_input")
    err(op_client.post(f"{API}/users", json={**NEW, "email": "b@test.local", "role": "system_admin"}), 422, "invalid_input")
    err(op_client.post(f"{API}/users", json={**NEW, "email": "b@test.local", "team_id": str(other["team"]["team_id"])}),
        404, "team_not_found")
    r = op_client.post(f"{API}/users", json={**NEW, "email": "op@test.local", "role": "operator", "team_id": str(team["team_id"])})
    assert r.json()["team_id"] is None  # điều hành viên không thuộc đội
    h = db.execute("SELECT text, data::text AS d FROM app.history WHERE entity_type = 'user' ORDER BY history_id").fetchall()
    assert h[0]["text"] == "Tạo tài khoản moi@test.local" and "matkhau" not in "".join(x["d"] for x in h)


def test_user_update_and_sessions(db, app, op_client, field_client, field_user, team, team2, other):
    url = f"{API}/users/{field_user['user_id']}"
    body = {"email": field_user["email"], "full_name": "Tên Mới", "role": "field", "team_id": str(team2["team_id"])}
    r = op_client.put(url, json=body)
    assert r.status_code == 200 and r.json()["full_name"] == "Tên Mới" and r.json()["team_id"] == str(team2["team_id"])
    assert field_client.get(f"{API}/auth/me").status_code == 200  # chỉ đổi tên, đội: phiên còn
    assert op_client.put(url, json={**body, "password": "matkhau-moi-1"}).status_code == 200
    assert field_client.get(f"{API}/auth/me").status_code == 401
    c = factories.login(TestClient(app), {"email": field_user["email"], "password": "matkhau-moi-1"})
    assert op_client.put(url, json={**body, "active": False}).json()["active"] is False
    assert c.get(f"{API}/auth/me").status_code == 401
    assert op_client.put(url, json={**body, "active": True}).json()["active"] is True
    assert op_client.put(url, json={**body, "role": "operator"}).json()["team_id"] is None
    err(op_client.put(url, json={**body, "email": "dieuhanh@test.local"}), 409, "email_taken")
    err(op_client.put(f"{API}/users/{other['user']['user_id']}", json={**body, "team_id": None}), 404, "user_not_found")
    err(op_client.put(url, json={**body, "team_id": str(other["team"]["team_id"])}), 404, "team_not_found")


def test_operator_cannot_lock_self_out(op_client, operator):
    url = f"{API}/users/{operator['user_id']}"
    body = {"email": operator["email"], "full_name": "Tên Khác", "role": "operator"}
    assert op_client.put(url, json=body).json()["full_name"] == "Tên Khác"
    err(op_client.put(url, json={**body, "role": "field"}), 409, "cannot_change_self")
    err(op_client.put(url, json={**body, "active": False}), 409, "cannot_change_self")
    err(op_client.delete(url), 409, "cannot_delete_self")


def test_user_delete_is_soft(db, op_client, field_client, field_user, other):
    url = f"{API}/users/{field_user['user_id']}"
    assert op_client.delete(url).status_code == 204
    assert field_client.get(f"{API}/auth/me").status_code == 401
    assert db.execute("SELECT deleted_at FROM app.users WHERE user_id = %s", (field_user["user_id"],)).fetchone()["deleted_at"]
    assert len(op_client.get(f"{API}/users").json()) == 1
    err(op_client.delete(url), 404, "user_not_found")
    err(op_client.delete(f"{API}/users/{other['user']['user_id']}"), 404, "user_not_found")
    assert op_client.post(f"{API}/users", json={**NEW, "email": field_user["email"]}).status_code == 201  # email dùng lại được


def test_user_team_change(op_client, operator, field_user, team2, other):
    url = f"{API}/users/{field_user['user_id']}/team"
    assert op_client.put(url, json={"team_id": str(team2["team_id"])}).json()["team_name"] == "Đội dò rò 2"
    assert op_client.put(url, json={"team_id": None}).json()["team_id"] is None
    err(op_client.put(url, json={}), 422, "invalid_input")
    err(op_client.put(url, json={"team_id": str(other["team"]["team_id"])}), 404, "team_not_found")
    err(op_client.put(f"{API}/users/{operator['user_id']}/team", json={"team_id": str(team2["team_id"])}), 422, "invalid_input")
    err(op_client.put(f"{API}/users/{NOWHERE}/team", json={"team_id": None}), 404, "user_not_found")


# ---------------------------------------------------------------- đội


def test_teams_counts(db, op_client, field_user, team, other):
    vn_today = datetime.now(VN).date()
    factories.make_user(db, role="field", team_id=team["team_id"], active=False)
    insert_alert(db, state="assigned", team_id=team["team_id"], due_date=vn_today - timedelta(days=1))
    a = insert_alert(db, dma_id=DMA_442, state="reported", team_id=team["team_id"])
    for _ in range(2):  # hai kết quả cho một cảnh báo: tính một
        db.execute("""INSERT INTO app.field_reports (company_id, alert_id, team_id, result, submitted_by)
                      VALUES (%s, %s, %s, 'fixed', %s)""", (COMPANY_ID, a["alert_id"], team["team_id"], field_user["user_id"]))
    assert op_client.get(f"{API}/teams").json() == [
        {"team_id": str(team["team_id"]), "name": "Đội dò rò 1", "member_ids": [str(field_user["user_id"])],
         "open_task_count": 1, "done_count": 1, "overdue_count": 1}]


def test_team_create_rename(op_client, team, other):
    r = op_client.post(f"{API}/teams", json={"name": " Đội mới "})
    assert r.status_code == 201 and r.json()["name"] == "Đội mới" and r.json()["member_ids"] == []
    err(op_client.post(f"{API}/teams", json={"name": "đội MỚI"}), 409, "team_name_taken")
    err(op_client.post(f"{API}/teams", json={"name": " "}), 422, "invalid_input")
    assert op_client.post(f"{API}/teams", json={"name": "Đội X"}).status_code == 201  # tên trùng công ty khác: được
    url = f"{API}/teams/{r.json()['team_id']}"
    assert op_client.put(url, json={"name": "Đội ba"}).json()["name"] == "Đội ba"
    err(op_client.put(url, json={"name": team["name"]}), 409, "team_name_taken")
    err(op_client.put(f"{API}/teams/{other['team']['team_id']}", json={"name": "Z"}), 404, "team_not_found")


def test_team_delete(db, op_client, field_user, team, other):
    url = f"{API}/teams/{team['team_id']}"
    a = insert_alert(db, state="reported", team_id=team["team_id"])
    err(op_client.delete(url), 409, "team_has_open_tasks")
    db.execute("UPDATE app.alerts SET state = 'closed', close_reason = 'REPAIRED', closed_at = now() WHERE alert_id = %s",
               (a["alert_id"],))
    assert op_client.delete(url).status_code == 204
    assert op_client.get(f"{API}/teams").json() == []
    assert [u["team_id"] for u in op_client.get(f"{API}/users").json()] == [None, None]
    err(op_client.delete(url), 404, "team_not_found")
    err(op_client.delete(f"{API}/teams/{other['team']['team_id']}"), 404, "team_not_found")


# ---------------------------------------------------------------- thông báo


def test_notifications_only_own(client, op_client, field_client, operator, field_user):
    assert client.get(f"{API}/notifications").status_code == 401
    for i in range(3):
        with transaction() as conn:
            notify(conn, company_id=COMPANY_ID, kind="new_alert", text=f"Cảnh báo mới {i}", operators=True)
    rows = op_client.get(f"{API}/notifications").json()
    assert [n["text"] for n in rows] == ["Cảnh báo mới 2", "Cảnh báo mới 1", "Cảnh báo mới 0"]
    assert set(rows[0]) == {"notification_id", "kind", "text", "alert_id", "created_at", "read"} and rows[0]["read"] is False
    assert field_client.get(f"{API}/notifications").json() == []
    one = f"{API}/notifications/{rows[0]['notification_id']}/read"
    err(field_client.post(one), 404, "not_found")
    assert op_client.post(one).status_code == 204
    assert len(op_client.get(f"{API}/notifications", params={"unread_only": True}).json()) == 2
    assert len(op_client.get(f"{API}/notifications", params={"limit": 1}).json()) == 1
    assert op_client.get(f"{API}/notifications", params={"limit": 201}).status_code == 422
    assert field_client.post(f"{API}/notifications/read-all").status_code == 204
    assert len(op_client.get(f"{API}/notifications", params={"unread_only": True}).json()) == 2
    assert op_client.post(f"{API}/notifications/read-all").status_code == 204
    assert op_client.get(f"{API}/notifications", params={"unread_only": True}).json() == []


# ---------------------------------------------------------------- tổng quan, tình trạng AI


def test_overview(db, op_client, team, other):
    now = datetime.now(VN)
    for code in ("70101", "70201"):
        add_points(db, code, "flow_fwd", [(now - timedelta(minutes=5), 10.0)])
    insert_alert(db, dma_id=DMA_442, state="assigned", team_id=team["team_id"], due_date=now.date() - timedelta(days=1),
                 alerted_at=now)
    insert_alert(db, dma_id=DMA_34, state="closed", closed={"reason": "REPAIRED", "at": now}, alerted_at=now - timedelta(days=62))
    insert_alert(db, dma_id=other["dma_id"], company_id=other["company_id"], alerted_at=now)
    o = op_client.get(f"{API}/overview").json()
    assert o["alerts"] == {"open": 1, "unassigned": 0, "assigned": 1, "close_suggested": 0, "overdue": 1, "closed": 1}
    assert o["dmas"] == {"total": 3, "leak": 1, "insufficient": 1, "normal": 1}
    assert o["meters"] == {"total": 3, "sending": 2, "leak": 1, "no_data": 1, "with_open_alert": 1}
    assert len(o["by_month"]) == 6 and o["by_month"][-1] == {"month": f"{now:%Y-%m}", "opened": 1, "closed": 1}
    assert sum(m["opened"] for m in o["by_month"]) == 2 and o["analysed_until"] is None
    assert len(op_client.get(f"{API}/overview", params={"months": 24}).json()["by_month"]) == 24
    assert op_client.get(f"{API}/overview", params={"months": 25}).status_code == 422


def test_ai_status_counts_only_read_runs(db, op_client):
    s = op_client.get(f"{API}/ai/status").json()
    assert s == {"analysed_until": None, "last_run_finished_at": None, "last_run_status": None, "lag_minutes": None,
                 "ai_read_seq": 0, "readings_until": None, "ai_notified_until": None}
    until = datetime.now(VN).replace(microsecond=0) - timedelta(minutes=90)
    r = ai_run(db, [ev("E1", dma_id=DMA_44_GOP)], data_until=until)
    gom_company(COMPANY_ID)
    ai_run(db, status="FAILED", data_until=t("2026-12-30 00:00"))
    s = op_client.get(f"{API}/ai/status").json()
    assert datetime.fromisoformat(s["analysed_until"]) == until and s["lag_minutes"] == 90
    assert s["ai_read_seq"] == r["seq"] and s["last_run_status"] == "FAILED" and s["last_run_finished_at"]
    assert datetime.fromisoformat(op_client.get(f"{API}/overview").json()["analysed_until"]) == until


# ---------------------------------------------------------------- nhiều DMA, nhiều đồng hồ đặt cạnh nhau


def _fill(db, code: str, day: str, q: float, frames=range(96), parameter: str = "flow_fwd"):
    start = t(f"{day} 00:00")
    add_points(db, code, parameter, [(start + timedelta(minutes=15 * i + 4), q) for i in frames])


def _until(db, at: str):
    db.execute("UPDATE app.companies SET readings_until = %s WHERE company_id = %s", (t(at), COMPANY_ID))


def test_compare_flow_in_minus_out(db, op_client):
    _fill(db, "70101", "2026-12-10", 30.0)
    _fill(db, "70201", "2026-12-10", 12.0, range(90))
    _fill(db, "70101", "2026-12-10", 21.0, parameter="pressure")
    _until(db, "2026-12-10 23:49")
    r = op_client.get(f"{API}/overview/compare", params={"days": 1}).json()
    assert r["from"] == "2026-12-10T00:00:00+07:00" and r["to"] == "2026-12-11T00:00:00+07:00"
    flow = {d["dma_id"]: d["flow"] for d in r["dmas"]}
    assert flow[str(DMA_44_GOP)] == [18.0] * 90 + [None] * 6  # đồng hồ ra thiếu số: để trống, không lấy số đồng hồ vào
    assert flow[str(DMA_442)] == [12.0] * 90 + [None] * 6
    assert flow[str(DMA_34)] == [None] * 96
    m = {x["meter_code"]: x for x in r["meters"]}
    assert [x["meter_code"] for x in r["meters"]] == ["81087", "70101", "70201"]  # theo DMA mà đồng hồ cấp vào
    assert m["70101"]["pressure"] == [21.0] * 96 and m["70201"]["pressure"] == [None] * 96
    assert op_client.get(f"{API}/overview/compare", params={"days": 5}).status_code == 422


def test_compare_subtracts_reverse_flow(db, op_client):
    _fill(db, "70201", "2026-12-10", 12.0)
    _fill(db, "70201", "2026-12-10", 5.0, range(4), parameter="flow_rev")
    _until(db, "2026-12-10 23:49")
    r = op_client.get(f"{API}/overview/compare", params={"days": 1}).json()
    want = [7.0] * 4 + [12.0] * 92
    assert next(x["flow"] for x in r["meters"] if x["meter_code"] == "70201") == want
    assert next(d["flow"] for d in r["dmas"] if d["dma_id"] == str(DMA_442)) == want


def test_compare_only_while_linked(db, op_client):
    """Trước khi đồng hồ gắn với DMA thì DMA không có lưu lượng; đồng hồ vẫn có số của nó."""
    db.execute("UPDATE app.meters SET valid_from = %s WHERE dma_id = %s", (t("2026-12-10 09:00"), DMA_442))
    _fill(db, "70201", "2026-12-10", 12.0)
    _until(db, "2026-12-10 23:49")
    r = op_client.get(f"{API}/overview/compare", params={"days": 1}).json()
    assert next(d["flow"] for d in r["dmas"] if d["dma_id"] == str(DMA_442)) == [None] * 36 + [12.0] * 60
    assert next(x["flow"] for x in r["meters"] if x["meter_code"] == "70201") == [12.0] * 96


def test_dma_days(db, op_client):
    for i in range(1, 9):  # 01–08/12, mỗi ngày thêm 1 m³/h
        _fill(db, "81087", f"2026-12-0{i}", float(i))
    _fill(db, "81087", "2026-12-09", 20.0, range(87))  # đủ 90%
    _fill(db, "81087", "2026-12-10", 30.0, range(20))  # tới 05:00
    _until(db, "2026-12-10 04:49")
    r = op_client.get(f"{API}/overview/dma-days", params={"days": 9}).json()
    assert r["day"] == "2026-12-09" and r["night"] == "2026-12-10"
    d = next(x for x in r["dmas"] if x["dma_id"] == str(DMA_34))
    assert d["volume"] == [24.0 * i for i in range(1, 9)] + [480.0]
    assert d["volume_last"] == {"value": 480.0, "before": 120.0}  # trung bình 02–08/12
    assert d["night"] == [float(i) for i in range(2, 9)] + [20.0, 30.0]
    empty = next(x for x in r["dmas"] if x["dma_id"] == str(DMA_442))
    assert empty["volume"] == [None] * 9 and empty["volume_last"] == {"value": None, "before": None}


def test_dma_days_not_enough_readings(db, op_client):
    _fill(db, "81087", "2026-12-08", 5.0)
    _fill(db, "81087", "2026-12-09", 5.0, range(86))  # dưới 90%
    _until(db, "2026-12-10 03:00")  # đêm chưa hết: đêm gần nhất vẫn là đêm 09
    r = op_client.get(f"{API}/overview/dma-days", params={"days": 8}).json()
    assert r["day"] == r["night"] == "2026-12-09"
    d = next(x for x in r["dmas"] if x["dma_id"] == str(DMA_34))
    assert d["volume"] == [None] * 6 + [120.0, None] and d["night"] == [None] * 6 + [5.0, 5.0]
    assert d["volume_last"] == {"value": None, "before": None}


def test_compare_without_readings(op_client):
    assert op_client.get(f"{API}/overview/compare").json() == {"from": None, "to": None, "dmas": [], "meters": []}
    assert op_client.get(f"{API}/overview/dma-days").json() == {"day": None, "night": None, "dmas": []}
