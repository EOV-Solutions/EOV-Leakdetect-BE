"""Quản trị hệ thống: tài khoản system_admin, /system/companies, /system/companies/{id}/users."""

import pytest
from fastapi.testclient import TestClient

from app.db.create_system_admin import create_system_admin
from app.db.seed_hanoi import COMPANY_ID
from tests import factories

P = "/v1/leakdetect"
S = f"{P}/system"
ADMIN_PW = "quan-tri-he-thong-1"


@pytest.fixture
def sys_admin(db):
    return create_system_admin(db, "Admin@Test.Local", ADMIN_PW, "Quản trị hệ thống")


@pytest.fixture
def sys_client(app, sys_admin):
    c = TestClient(app)
    r = c.post(f"{P}/auth/login", json={"email": "admin@test.local", "password": ADMIN_PW})
    assert r.status_code == 200, r.text
    return c


# ---------------------------------------------------------------- tài khoản


def test_system_admin_login_me_has_no_company(sys_client):
    me = sys_client.get(f"{P}/auth/me").json()
    assert me["role"] == "system_admin" and me["company"] is None and me["team_id"] is None


def test_system_admin_role_requires_no_company(db):
    with pytest.raises(Exception):
        db.execute("""INSERT INTO app.users (company_id, email, password_hash, full_name, role)
                      VALUES (%s, 'x1', 'h', 'X', 'system_admin')""", (COMPANY_ID,))
    with pytest.raises(Exception):
        db.execute("""INSERT INTO app.users (company_id, email, password_hash, full_name, role)
                      VALUES (NULL, 'x2', 'h', 'X', 'operator')""")


def test_create_system_admin_checks(db, sys_admin):
    assert sys_admin["email"] == "admin@test.local" and sys_admin["role"] == "system_admin"
    for email, pw in (("ADMIN@test.local", ADMIN_PW), ("khac@test.local", "ngan"), ("khac@test.local", "ạ" * 30),
                      ("khong-phai-email", ADMIN_PW)):
        with pytest.raises(ValueError):
            create_system_admin(db, email, pw, "X")


def test_system_admin_cannot_use_business_api(sys_client):
    for path in ("/dmas", "/map/geo", "/meters", "/alerts"):
        r = sys_client.get(P + path)
        assert r.status_code == 403 and r.json()["detail"] == "forbidden", path


def test_company_users_cannot_use_system_api(op_client, field_client, client):
    for c in (op_client, field_client):
        assert c.get(f"{S}/companies").status_code == 403
    assert client.get(f"{S}/companies").status_code == 401


# ---------------------------------------------------------------- công ty


def test_list_and_get_company(sys_client, operator):
    rows = sys_client.get(f"{S}/companies").json()
    assert [r["company_id"] for r in rows] == [str(COMPANY_ID)]
    c = rows[0]
    assert c["code"] == "hanoi" and c["ekmap_api_key_env"] == "EKMAP_KEY_HANOI"
    assert c["ekmap_key_present"] is True  # conftest đặt biến môi trường
    assert c["ekmap_params"]["flow_fwd"] == {"key": "Flow 1", "alt": ["Foward Flow"], "factor": 1}
    assert c["user_count"] == 1
    assert "ekmap_api_key" not in c
    assert sys_client.get(f"{S}/companies/{COMPANY_ID}").json()["name"] == "Nước sạch Hà Nội"
    r = sys_client.get(f"{S}/companies/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404 and r.json()["detail"] == "company_not_found"


def test_rename_company_keeps_uuid_and_writes_history(db, sys_client):
    r = sys_client.patch(f"{S}/companies/{COMPANY_ID}", json={"name": "Cty hanoi"})
    assert r.status_code == 200 and r.json()["name"] == "Cty hanoi" and r.json()["company_id"] == str(COMPANY_ID)
    h = db.execute("SELECT * FROM app.history WHERE entity_type = 'company'").fetchall()
    assert len(h) == 1 and h[0]["data"] == {"name": "Cty hanoi"} and h[0]["actor_user_id"] is not None


def test_update_company_ekmap_and_null_checks(sys_client):
    body = {"ekmap_project_id": None, "ekmap_time_is_local": False,
            "ekmap_params": {"flow_fwd": {"key": "Q1", "factor": 3.6}, "flow_rev": {"key": "Q2", "alt": ["Q-"], "factor": 1},
                             "pressure": None}}
    c = sys_client.patch(f"{S}/companies/{COMPANY_ID}", json=body).json()
    assert c["ekmap_project_id"] is None and c["ekmap_time_is_local"] is False
    assert c["ekmap_params"] == body["ekmap_params"]
    assert sys_client.patch(f"{S}/companies/{COMPANY_ID}", json={"name": None}).status_code == 422
    assert sys_client.patch(f"{S}/companies/{COMPANY_ID}", json={"ekmap_params": {"lạ": None}}).status_code == 422
    assert sys_client.patch(f"{S}/companies/{COMPANY_ID}", json={"ekmap_api_key_env": "chu-thuong"}).status_code == 422


def test_create_company_and_code_taken(sys_client, monkeypatch):
    monkeypatch.delenv("EKMAP_KEY_HUE", raising=False)  # máy chạy test có thể đã có khoá này trong .env
    r = sys_client.post(f"{S}/companies", json={"code": "hue", "name": "Cty Huế", "ekmap_api_key_env": "EKMAP_KEY_HUE"})
    assert r.status_code == 201
    c = r.json()
    assert c["is_active"] is True and c["alert_prefix"] == "C" and c["ekmap_key_present"] is False
    assert c["user_count"] == 0
    r = sys_client.post(f"{S}/companies", json={"code": "hue", "name": "Trùng"})
    assert r.status_code == 409 and r.json()["detail"] == "company_code_taken"
    r = sys_client.patch(f"{S}/companies/{c['company_id']}", json={"code": "hanoi"})
    assert r.status_code == 409 and r.json()["detail"] == "company_code_taken"
    assert sys_client.post(f"{S}/companies", json={"code": "Có Dấu", "name": "X"}).status_code == 422


def test_inactive_company_users_cannot_login(app, sys_client, operator):
    sys_client.patch(f"{S}/companies/{COMPANY_ID}", json={"is_active": False})
    r = TestClient(app).post(f"{P}/auth/login", json={"email": operator["email"], "password": operator["password"]})
    assert r.status_code == 401


# ---------------------------------------------------------------- người dùng


def test_create_users_and_login(app, sys_client):
    for u in ({"email": "dieuhanh_hn@test.local", "password": "matkhau-dh-1", "full_name": "Điều hành", "role": "operator"},
              {"email": "HienTruong_HN@test.local", "password": "matkhau-ht-1", "full_name": "Hiện trường", "role": "field"}):
        r = sys_client.post(f"{S}/companies/{COMPANY_ID}/users", json=u)
        assert r.status_code == 201, r.text
        assert r.json()["role"] == u["role"] and r.json()["team_id"] is None and "password_hash" not in r.json()
        assert r.json()["email"] == u["email"].lower()
        c = TestClient(app)
        me = c.post(f"{P}/auth/login", json={"email": u["email"], "password": u["password"]}).json()
        assert me["role"] == u["role"] and me["company"]["company_id"] == str(COMPANY_ID)
        assert c.get(f"{P}/dmas").status_code == 200
    rows = sys_client.get(f"{S}/companies/{COMPANY_ID}/users").json()
    assert [r["email"] for r in rows] == ["dieuhanh_hn@test.local", "hientruong_hn@test.local"]


def test_create_user_errors(sys_client, operator):
    base = {"password": "matkhau-123", "full_name": "X", "role": "operator"}
    url = f"{S}/companies/{COMPANY_ID}/users"
    r = sys_client.post(url, json={**base, "email": operator["email"].upper()})
    assert r.status_code == 409 and r.json()["detail"] == "email_taken"
    assert sys_client.post(url, json={**base, "email": "ok@test.local", "password": "ngan"}).status_code == 422
    assert sys_client.post(url, json={**base, "email": "khong-phai-email"}).status_code == 422
    r = sys_client.post(url, json={**base, "email": "ok@test.local", "password": "ạ" * 30})
    assert r.status_code == 422 and r.json()["detail"] == "password_too_long"
    assert sys_client.post(url, json={**base, "email": "ok2@test.local", "role": "system_admin"}).status_code == 422
    r = sys_client.post(f"{S}/companies/00000000-0000-0000-0000-000000000000/users", json={**base, "email": "ok3@test.local"})
    assert r.status_code == 404 and r.json()["detail"] == "company_not_found"


def test_update_user_lock_reset_password_role(app, db, sys_client, field_user):
    uid = field_user["user_id"]
    fc = factories.login(TestClient(app), field_user)
    url = f"{S}/companies/{COMPANY_ID}/users/{uid}"
    r = sys_client.patch(url, json={"role": "operator", "full_name": "Người mới"})
    assert r.status_code == 200 and r.json()["role"] == "operator" and r.json()["team_id"] is None
    assert fc.get(f"{P}/auth/me").status_code == 401  # đổi vai: phiên cũ hết hiệu lực
    sys_client.patch(url, json={"is_active": False})
    r = TestClient(app).post(f"{P}/auth/login", json={"email": field_user["email"], "password": field_user["password"]})
    assert r.status_code == 401
    r = sys_client.patch(url, json={"password": "ạ" * 30})
    assert r.status_code == 422 and r.json()["detail"] == "password_too_long"
    sys_client.patch(url, json={"is_active": True, "password": "mat-khau-moi-1"})
    r = TestClient(app).post(f"{P}/auth/login", json={"email": field_user["email"], "password": "mat-khau-moi-1"})
    assert r.status_code == 200
    texts = [h["text"] for h in db.execute(
        "SELECT text FROM app.history WHERE entity_type='user' AND entity_id=%s ORDER BY history_id", (str(uid),)).fetchall()]
    assert texts == ["Sửa tài khoản", "Khoá tài khoản", "Mở khoá tài khoản, Đặt lại mật khẩu"]
    assert all("password" not in h["data"] for h in db.execute("SELECT data FROM app.history").fetchall())


def test_update_user_wrong_company_or_null(db, sys_client, operator):
    other = factories.make_company(db)
    r = sys_client.patch(f"{S}/companies/{other['company_id']}/users/{operator['user_id']}", json={"full_name": "X"})
    assert r.status_code == 404 and r.json()["detail"] == "user_not_found"
    r = sys_client.patch(f"{S}/companies/{COMPANY_ID}/users/{operator['user_id']}", json={"is_active": None})
    assert r.status_code == 422
