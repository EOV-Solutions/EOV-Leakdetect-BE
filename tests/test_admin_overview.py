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
    ("GET", "/overview", None), ("GET", "/overview/compare", None), ("GET", "/overview/dma-nights", None),
    ("GET", "/overview/usual?of=dma_flow", None),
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


def _compare(op_client, *, days=1, dmas=(), meters=()):
    q = [("days", days), *[("dma_id", str(x)) for x in dmas], *[("meter_code", x) for x in meters]]
    return op_client.get(f"{API}/overview/compare", params=q)


def test_compare_flow_in_minus_out(db, op_client):
    _fill(db, "70101", "2026-12-10", 30.0)
    _fill(db, "70201", "2026-12-10", 12.0, range(90))
    _fill(db, "70101", "2026-12-10", 21.0, parameter="pressure")
    _until(db, "2026-12-10 23:49")
    r = _compare(op_client, dmas=(DMA_44_GOP, DMA_442, DMA_34), meters=("70101", "70201")).json()
    assert r["from"] == "2026-12-10T00:00:00+07:00" and r["to"] == "2026-12-11T00:00:00+07:00"
    flow = {d["dma_id"]: d["flow"] for d in r["dmas"]}
    assert flow[str(DMA_44_GOP)] == [18.0] * 90 + [None] * 6  # đồng hồ ra thiếu số: để trống, không lấy số đồng hồ vào
    assert flow[str(DMA_442)] == [12.0] * 90 + [None] * 6
    assert flow[str(DMA_34)] == [None] * 96
    m = {x["meter_code"]: x for x in r["meters"]}
    assert m["70101"]["pressure"] == [21.0] * 96 and m["70201"]["pressure"] == [None] * 96


def test_compare_only_what_is_asked(db, op_client, other):
    """Chỉ trả những cái được hỏi; của công ty khác thì bỏ qua; quá 8 cái thì từ chối."""
    _fill(db, "70201", "2026-12-10", 12.0)
    _until(db, "2026-12-10 23:49")
    r = _compare(op_client, dmas=(DMA_442, other["dma_id"]), meters=("khong-co",)).json()
    assert [d["dma_id"] for d in r["dmas"]] == [str(DMA_442)] and r["meters"] == []
    r = _compare(op_client).json()
    assert r["dmas"] == r["meters"] == [] and r["to"] == "2026-12-11T00:00:00+07:00"
    assert _compare(op_client, days=5).status_code == 422
    assert _compare(op_client, dmas=[DMA_442] * 9).status_code == 422
    assert _compare(op_client, meters=["70201"] * 9).status_code == 422


def test_compare_subtracts_reverse_flow(db, op_client):
    _fill(db, "70201", "2026-12-10", 12.0)
    _fill(db, "70201", "2026-12-10", 5.0, range(4), parameter="flow_rev")
    _until(db, "2026-12-10 23:49")
    r = _compare(op_client, dmas=(DMA_442,), meters=("70201",)).json()
    assert r["meters"][0]["flow"] == r["dmas"][0]["flow"] == [7.0] * 4 + [12.0] * 92


def test_compare_only_while_linked(db, op_client):
    """Trước khi đồng hồ gắn với DMA thì DMA không có lưu lượng; đồng hồ vẫn có số của nó."""
    db.execute("UPDATE app.meters SET valid_from = %s WHERE dma_id = %s", (t("2026-12-10 09:00"), DMA_442))
    _fill(db, "70201", "2026-12-10", 12.0)
    _until(db, "2026-12-10 23:49")
    r = _compare(op_client, dmas=(DMA_442,), meters=("70201",)).json()
    assert r["dmas"][0]["flow"] == [None] * 36 + [12.0] * 60
    assert r["meters"][0]["flow"] == [12.0] * 96


def _nights(op_client, dma_id, nights=8) -> tuple[str, dict]:
    r = op_client.get(f"{API}/overview/dma-nights", params={"nights": nights}).json()
    assert len(r["dmas"]) == 3
    return r["night"], next(x for x in r["dmas"] if x["dma_id"] == str(dma_id))


def test_dma_nights(db, op_client):
    for i in range(1, 10):  # đêm 01–09/12, mỗi đêm thêm 1 m³/h; ban ngày số khác hẳn, không được lẫn vào
        _fill(db, "81087", f"2026-12-0{i}", float(i), range(4, 20))
        _fill(db, "81087", f"2026-12-0{i}", 99.0, [*range(4), *range(20, 96)])
    _fill(db, "81087", "2026-12-10", 30.0, range(4, 20))
    _until(db, "2026-12-10 04:49")
    night, d = _nights(op_client, DMA_34, 9)
    assert night == "2026-12-10" and d["nights"] == [float(i) for i in range(2, 10)] + [30.0]
    assert d["lower"] is None and d["upper"] is None  # AI chưa có khoảng bình thường của đêm này
    assert _nights(op_client, DMA_442)[1] | {"name": ""} == {
        "dma_id": str(DMA_442), "name": "", "nights": [None] * 8, "lower": None, "upper": None}


def test_dma_nights_normal_band_from_ai(db, op_client):
    """Đúng đêm gần nhất; DMA một đồng hồ lấy theo meter_code, nhiều đồng hồ lấy theo dma_id; dưới 0 thì cắt ở 0."""
    _until(db, "2026-12-10 05:49")
    run = ai_run(db)["run_id"]
    for code, dma, day, low, up in (("81087", None, "09", 1, 2), ("81087", None, "10", -0.5, 7.02),
                                    ("70101", None, "10", 13, 21), (None, DMA_44_GOP, "10", 0.46, 0.82)):
        db.execute("""INSERT INTO ai.series (company_id, meter_code, dma_id, quantity, grain, ts, lower, upper, is_anomaly, run_id)
                      VALUES (%s, %s, %s, 'flow', 'night', %s, %s, %s, false, %s)""",
                   (COMPANY_ID, code, dma, t(f"2026-12-{day} 00:00"), low, up, run))
    band = {k: (x["lower"], x["upper"]) for k in (DMA_34, DMA_44_GOP, DMA_442) for x in [_nights(op_client, k)[1]]}
    assert band == {DMA_34: (0.0, 7.02), DMA_44_GOP: (0.46, 0.82), DMA_442: (None, None)}


def test_dma_nights_not_enough_readings(db, op_client):
    _fill(db, "81087", "2026-12-08", 5.0, range(4, 19))  # 15 trong 16 khung: đủ 90%
    _fill(db, "81087", "2026-12-09", 5.0, range(4, 18))  # 14 khung: thiếu
    _until(db, "2026-12-10 03:00")  # đêm chưa hết: đêm gần nhất vẫn là đêm 09
    night, d = _nights(op_client, DMA_34)
    assert night == "2026-12-09" and d["nights"] == [None] * 6 + [5.0, None]


def _ai(db, run, key, day: str, values: dict[int, tuple], quantity: str = "flow"):
    """values: khung trong ngày → (số đo, dưới, trên, bất thường)."""
    code, dma = (key, None) if isinstance(key, str) else (None, key)
    for i, (v, lo, up, bad) in values.items():
        db.execute(
            """INSERT INTO ai.series (company_id, meter_code, dma_id, quantity, grain, ts, value, normal, lower, upper, is_anomaly, run_id)
               VALUES (%s, %s, %s, %s, '15m', %s, %s, %s, %s, %s, %s, %s)""",
            (COMPANY_ID, code, dma, quantity, t(f"{day} 00:00") + timedelta(minutes=15 * i), v,
             None if lo is None else (lo + up) / 2, lo, up, bad, run))


def _dma_days(op_client, days=3) -> tuple[str, dict]:
    r = op_client.get(f"{API}/overview/dma-days", params={"days": days}).json()
    return r["day"], {x["dma_id"]: (x["abnormal"], x["missing"]) for x in r["dmas"]}


def test_dma_days_counts_ai_points_and_missing_time(db, op_client):
    """Ngày gần nhất là ngày AI đã phân tích hết. DMA một đồng hồ đọc theo meter_code, nhiều đồng hồ theo dma_id."""
    run = ai_run(db, data_until=t("2026-12-11 00:30"))["run_id"]
    for code in ("81087", "70101"):
        _fill(db, code, "2026-12-09", 5.0)  # số đo đầu tiên: 09/12
    ok, bad, new = (5.0, 4.0, 6.0, False), (9.0, 4.0, 6.0, True), (5.0, None, None, False)
    _ai(db, run, "81087", "2026-12-09", {i: new for i in range(96)})  # chưa đủ lịch sử: AI chưa đánh giá
    _ai(db, run, "81087", "2026-12-10", {i: bad if i in (3, 50) else ok for i in range(80)})  # thiếu 16 khung cuối
    _ai(db, run, "81087", "2026-12-11", {0: bad, 1: bad})  # ngày chưa hết: chưa tính
    _ai(db, run, "70101", "2026-12-10", {i: bad for i in range(96)})  # một đồng hồ của DMA: không phải số của DMA
    _ai(db, run, DMA_44_GOP, "2026-12-10", {i: ok for i in range(96)})
    day, got = _dma_days(op_client)
    assert day == "2026-12-10"
    assert got[str(DMA_34)] == ([None, None, 30], [None, 0, 240])
    assert got[str(DMA_44_GOP)] == ([None, None, 0], [None, 1440, 0])
    assert got[str(DMA_442)] == ([None] * 3, [None] * 3)  # chưa từng có số đo


def test_dma_days_follows_meter_links(db, op_client):
    """Đồng hồ gắn vào DMA giữa ngày: trước đó không tính là thiếu dữ liệu."""
    run = ai_run(db, data_until=t("2026-12-10 23:45"))["run_id"]
    _fill(db, "70201", "2026-12-09", 5.0)
    db.execute("UPDATE app.meters SET valid_from = %s WHERE dma_id = %s", (t("2026-12-10 09:00"), DMA_442))
    _ai(db, run, "70201", "2026-12-10", {i: (9.0, 4.0, 6.0, True) for i in range(30, 40)})
    assert _dma_days(op_client, 2)[1][str(DMA_442)] == ([None, 60], [None, 840])


def test_meter_pressure_days(db, op_client):
    run = ai_run(db, data_until=t("2026-12-10 23:45"))["run_id"]
    _ai(db, run, "70101", "2026-12-09", {0: (18.0, None, None, False), 1: (17.0, None, None, False)}, "pressure")
    # Thấp nhất lúc 17:30 vẫn trong khoảng; 10:00 và 10:15 mới thấp hơn khoảng; 12:00 cao hơn khoảng thì không tính.
    _ai(db, run, "70101", "2026-12-10", {40: (19.0, 19.5, 22.0, True), 41: (19.1, 19.5, 22.0, True),
                                         48: (25.0, 19.5, 22.0, True), 70: (18.0, 17.0, 20.0, False)}, "pressure")
    _ai(db, run, "70101", "2026-12-10", {5: (1.0, 2.0, 3.0, True)})  # lưu lượng: không lẫn vào
    r = op_client.get(f"{API}/overview/meter-pressure", params={"days": 3}).json()
    m = {x["meter_code"]: x for x in r["meters"]}
    assert r["day"] == "2026-12-10" and set(m) == {"70101", "70201", "81087"}
    assert m["70101"]["lowest"] == [None, 17.0, 18.0] and m["70101"]["below"] == [None, None, 30]
    assert (m["70101"]["lowest_at"], m["70101"]["lower"], m["70101"]["upper"]) == ("2026-12-10T17:30:00+07:00", 17.0, 20.0)
    assert m["81087"] | {"name": ""} == {"meter_code": "81087", "name": "", "lowest": [None] * 3, "below": [None] * 3,
                                         "lowest_at": None, "lower": None, "upper": None}


def test_daily_tables_before_first_ai_run(op_client, field_client):
    assert op_client.get(f"{API}/overview/dma-days").json() == {"day": None, "dmas": []}
    assert op_client.get(f"{API}/overview/meter-pressure").json() == {"day": None, "meters": []}
    assert field_client.get(f"{API}/overview/dma-days").status_code == 403


def test_compare_without_readings(op_client):
    assert _compare(op_client, dmas=(DMA_442,)).json() == {"from": None, "to": None, "dmas": [], "meters": []}
    assert op_client.get(f"{API}/overview/dma-nights").json() == {"night": None, "dmas": []}


def _usual(op_client, of, days=1) -> dict:
    r = op_client.get(f"{API}/overview/usual", params={"of": of, "days": days})
    assert r.status_code == 200, r.text
    return r.json()


def test_against_usual(db, op_client):
    """Mọi khi = mức giữa cùng giờ của 7 ngày trước: một ngày sự cố không kéo lệch."""
    for i in range(3, 10):
        _fill(db, "70201", f"2026-12-0{i}", 0.0 if i == 5 else 10.0)
        _fill(db, "70201", f"2026-12-0{i}", 20.0, parameter="pressure")
    _fill(db, "70201", "2026-12-10", 14.0)
    _fill(db, "70201", "2026-12-10", 9.0, range(88, 96), parameter="pressure")
    _until(db, "2026-12-10 23:49")
    r = _usual(op_client, "dma_flow")
    assert (r["from"], r["to"], r["step_minutes"]) == ("2026-12-10T00:00:00+07:00", "2026-12-11T00:00:00+07:00", 30)
    d = next(x for x in r["rows"] if x["id"] == str(DMA_442))
    assert d["values"] == [14.0] * 48 and d["usual"] == [10.0] * 48
    m = {x["id"]: x for x in _usual(op_client, "meter_pressure")["rows"]}
    assert set(m) == {"70101", "70201", "81087"} and m["70101"]["values"] == [None] * 48
    assert m["70201"]["values"] == [None] * 44 + [9.0] * 4 and m["70201"]["usual"] == [20.0] * 48
    week = next(x for x in _usual(op_client, "meter_flow", 7)["rows"] if x["id"] == "70201")
    assert week["values"][-25:] == [10.0] + [14.0] * 24 and week["usual"][-24:] == [10.0] * 24
    assert week["usual"][:24] == [None] * 24  # mới có 0 ngày trước đó
    assert op_client.get(f"{API}/overview/usual", params={"of": "khac"}).status_code == 422


def test_against_usual_whole_cells_only(db, op_client):
    """Ô chưa trọn thì chưa hiện; ô thiếu quá nửa số khung, ô mà đồng hồ đổi DMA giữa chừng thì trống."""
    _fill(db, "70201", "2026-12-10", 12.0, [*range(0, 40), 40, *range(44, 62)])
    db.execute("UPDATE app.meters SET valid_from = %s WHERE dma_id = %s", (t("2026-12-10 05:30"), DMA_442))
    _until(db, "2026-12-10 15:20")
    r = _usual(op_client, "dma_flow", 7)
    assert r["to"] == "2026-12-10T15:00:00+07:00" and r["step_minutes"] == 60
    v = next(x for x in r["rows"] if x["id"] == str(DMA_442))["values"][-15:]
    assert v == [None] * 6 + [12.0] * 4 + [None] + [12.0] * 4


def test_against_usual_without_readings(op_client):
    assert _usual(op_client, "meter_flow", 30) == {"from": None, "to": None, "step_minutes": 240, "rows": []}
