"""Nền: đăng nhập, phiên, dạng lỗi. (Trưởng nhóm)"""

from fastapi.testclient import TestClient

from tests import factories

P = "/v1/leakdetect"


def test_login_me_logout(client, operator):
    r = client.post(f"{P}/auth/login", json={"email": "DieuHanh@Test.Local", "password": operator["password"]})
    assert r.status_code == 200
    me = r.json()
    assert me["role"] == "operator" and me["team_id"] is None and me["email"] == "dieuhanh@test.local"
    assert me["company"] == {"company_id": "ce7b4808-94b8-4d04-80ba-d88a01f82c87", "name": "Nước sạch Hà Nội"}
    set_cookie = r.headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=strict" in set_cookie
    assert client.get(f"{P}/auth/me").json()["user_id"] == str(operator["user_id"])
    assert client.post(f"{P}/auth/logout").status_code == 204
    assert client.get(f"{P}/auth/me").status_code == 401


def test_login_wrong_password_error_format(client, operator):
    r = client.post(f"{P}/auth/login", json={"email": "dieuhanh@test.local", "password": "sai-mat-khau"})
    assert r.status_code == 401
    assert r.json() == {"detail": "invalid_credentials", "message": "Sai email hoặc mật khẩu."}
    r = client.post(f"{P}/auth/login", json={"email": "khongco@test.local", "password": "x"})
    assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials"


def test_field_user_me_has_team(field_client, team):
    me = field_client.get(f"{P}/auth/me").json()
    assert me["role"] == "field" and me["team_id"] == str(team["team_id"]) and me["team_name"] == "Đội dò rò 1"


def test_inactive_or_deleted_user_cannot_login(client, db):
    u = factories.make_user(db, email="nghi@test.local", active=False)
    r = client.post(f"{P}/auth/login", json={"email": "nghi@test.local", "password": u["password"]})
    assert r.status_code == 401


def test_token_revoked_when_user_locked_or_version_bumped(op_client, db, operator):
    assert op_client.get(f"{P}/auth/me").status_code == 200
    db.execute("UPDATE app.users SET token_version = token_version + 1 WHERE user_id = %s", (operator["user_id"],))
    assert op_client.get(f"{P}/auth/me").status_code == 401


def test_token_revoked_when_user_deactivated(op_client, db, operator):
    db.execute("UPDATE app.users SET is_active = false WHERE user_id = %s", (operator["user_id"],))
    r = op_client.get(f"{P}/auth/me")
    assert r.status_code == 401 and r.json()["detail"] == "not_authenticated"


def test_bearer_token_and_garbage_token(app, operator):
    from app.core.security import make_token

    c = TestClient(app)
    tok = make_token(operator["user_id"], operator["company_id"], 0)
    assert c.get(f"{P}/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert c.get(f"{P}/auth/me", headers={"Authorization": "Bearer abc"}).status_code == 401


def test_token_for_other_company_rejected(app, db, operator):
    """Token mang company_id khác công ty của người dùng: từ chối."""
    from app.core.security import make_token

    other = factories.make_company(db)
    tok = make_token(operator["user_id"], other["company_id"], 0)
    assert TestClient(app).get(f"{P}/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def test_validation_and_unknown_route_error_format(client):
    r = client.post(f"{P}/auth/login", json={"email": ""})
    assert r.status_code == 422 and r.json()["detail"] == "invalid_input" and r.json()["errors"]
    r = client.get(f"{P}/khong-co")
    assert r.status_code == 404 and r.json()["detail"] == "not_found"


def test_health(client):
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ok"}


def test_password_over_72_bytes_fails_login_without_error(client, operator):
    r = client.post(f"{P}/auth/login", json={"email": operator["email"], "password": "ạ" * 30})  # 90 byte
    assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials"
