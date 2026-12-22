"""Hiện trường: /my-tasks, gửi và sửa kết quả, ảnh (API.md mục 5)."""

import re
from datetime import UTC, date, datetime
from uuid import uuid4

import httpx
import pytest

from app.core.config import get_settings
from app.db.seed_hanoi import DMA_34, DMA_44_GOP, DMA_442
from app.services import photos
from tests.factories import ev, insert_alert, login, make_company, make_team, make_user, t

API = "/v1/leakdetect"
JPG = b"\xff\xd8\xff\xe0" + b"0" * 50
FULL = {"result": "fixed", "item_code": "ONHANH", "cause_code": "NUTO", "diameter_mm": "110", "material": "HDPE",
        "loss_lpm": "35.5", "started_at": "2026-12-16T08:00:00+07:00", "ended_at": "2026-12-16T11:30:00+07:00",
        "note": "Đã thay đoạn ống"}


def _send(c, a, data=None, files=None):
    return c.post(f"{API}/alerts/{a['alert_id']}/field-reports", data=data or {"result": "no_leak"}, files=files)


def _edit(c, rid, data=None, files=None):
    return c.put(f"{API}/field-reports/{rid}", data=data or {"result": "no_leak"}, files=files)


def _is(r, status, code):
    assert r.status_code == status and r.json()["detail"] == code and r.json()["message"], r.text


def _count(db):
    return db.execute("SELECT count(*) AS n FROM app.field_reports").fetchone()["n"]


@pytest.fixture
def task(db, team):
    return insert_alert(db, state="assigned", team_id=team["team_id"])


# ---------------------------------------------------------------- /my-tasks


def test_my_tasks(db, field_client, team, team2):
    tid = team["team_id"]
    late = insert_alert(db, DMA_34, state="assigned", team_id=tid, due_date=date(2027, 1, 9))
    rep = insert_alert(db, DMA_442, state="reported", team_id=tid, due_date=date(2027, 1, 1))
    soon = insert_alert(db, DMA_44_GOP, state="assigned", team_id=tid, due_date=date(2027, 1, 5))
    insert_alert(db, DMA_44_GOP, state="closed", team_id=tid, closed={"reason": "REPAIRED"})
    rows = field_client.get(f"{API}/my-tasks").json()
    assert [r["alert"]["alert_id"] for r in rows] == [str(x["alert_id"]) for x in (soon, late, rep)]
    assert [r["active"] for r in rows] == [True, True, False]
    assert rows[0]["events"][0]["seq_no"] == 1 and rows[0]["my_report"] is None
    assert [m["meter_code"] for m in rows[0]["meters"]] == ["70101", "70201"]


def test_my_tasks_latest_own_report(db, field_client, field_client2, task, team2, op_client):
    _send(field_client, task, {"result": "leak_not_fixed", "note": "một"})
    body = {"team_id": str(task["team_id"]), "due_date": "2030-01-01"}
    op_client.post(f"{API}/alerts/{task['alert_id']}/assign", json=body)
    row = field_client.get(f"{API}/my-tasks").json()[0]
    assert row["active"] is True and row["my_report"]["note"] == "một" and row["my_report"]["locked"] is True
    _send(field_client, task, {"result": "fixed", "note": "hai"})
    assert field_client.get(f"{API}/my-tasks").json()[0]["my_report"]["note"] == "hai"
    op_client.post(f"{API}/alerts/{task['alert_id']}/assign", json={**body, "team_id": str(team2["team_id"])})
    assert field_client.get(f"{API}/my-tasks").json() == []
    assert field_client2.get(f"{API}/my-tasks").json()[0]["my_report"] is None


def test_my_tasks_roles(db, app, client, op_client):
    from fastapi.testclient import TestClient

    _is(client.get(f"{API}/my-tasks"), 401, "not_authenticated")
    _is(op_client.get(f"{API}/my-tasks"), 403, "forbidden")
    alone = login(TestClient(app), make_user(db, role="field"))
    insert_alert(db)
    assert alone.get(f"{API}/my-tasks").json() == []


# ---------------------------------------------------------------- gửi kết quả


def test_submit(db, field_client, op_client, operator, task):
    r = _send(field_client, task, FULL)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["result"], d["diameter_mm"], d["loss_lpm"], d["material"]) == ("fixed", 110, 35.5, "HDPE")
    assert d["ended_at"] == "2026-12-16T11:30:00+07:00" and d["photos"] == [] and d["locked"] is False
    a = op_client.get(f"{API}/alerts/{task['alert_id']}").json()
    assert a["state"] == "reported" and a["field_reports"] == [d]
    assert a["history"][-1]["text"] == "Hiện trường gửi kết quả: Có rò rỉ, đã sửa xong"
    assert a["history"][-1]["by"] == "Phạm Quốc Bảo"
    n = db.execute("SELECT * FROM app.notifications").fetchall()
    assert [(x["kind"], x["user_id"]) for x in n] == [("field_report", operator["user_id"])]
    v = db.execute("SELECT * FROM app.v_ai_closures").fetchone()
    assert v["inspected"] and v["leak_found"] and v["cause"] == "NUTO" and v["repaired_at"] == t("2026-12-16 11:30")


def test_fixed_without_end_uses_submit_time(db, field_client, task):
    d = _send(field_client, task, {"result": "fixed"}).json()
    v = db.execute("SELECT repaired_at FROM app.v_ai_closures").fetchone()
    assert v["repaired_at"].isoformat() == d["submitted_at"]


def test_no_leak_drops_leak_fields(db, field_client, task):
    d = _send(field_client, task, {**FULL, "result": "no_leak"}).json()
    assert [d[k] for k in ("item_code", "cause_code", "diameter_mm", "material", "loss_lpm")] == [None] * 5
    v = db.execute("SELECT leak_found, cause, repaired_at FROM app.v_ai_closures").fetchone()
    assert v == {"leak_found": False, "cause": None, "repaired_at": None}


def test_submit_idempotent(db, field_client, op_client, operator, task):
    data = {**FULL, "client_ref": str(uuid4())}
    first = _send(field_client, task, data)
    again = _send(field_client, task, data)
    assert (first.status_code, again.status_code) == (201, 200) and first.json() == again.json()
    # Gửi lại vẫn nhận bản cũ sau khi cảnh báo đã đi tiếp
    op_client.post(f"{API}/alerts/{task['alert_id']}/close", json={"reason": "REPAIRED", "confirm_ai_open": True})
    later = _send(field_client, task, data)
    assert later.status_code == 200 and later.json()["report_id"] == first.json()["report_id"]
    assert _count(db) == 1
    assert db.execute("SELECT count(*) AS n FROM app.notifications WHERE kind = 'field_report'").fetchone()["n"] == 1


def test_client_ref_of_another_alert(db, field_client, team, task):
    ref = str(uuid4())
    _send(field_client, task, {"result": "no_leak", "client_ref": ref})
    b = insert_alert(db, DMA_34, state="assigned", team_id=team["team_id"])
    _is(_send(field_client, b, {"result": "no_leak", "client_ref": ref}), 422, "invalid_input")


def test_submit_errors(db, app, field_client, field_client2, op_client, client, task, team):
    from fastapi.testclient import TestClient

    _is(_send(client, task), 401, "not_authenticated")
    _is(_send(op_client, task), 403, "forbidden")
    _is(_send(field_client2, task), 403, "not_your_task")
    _is(_send(field_client, {"alert_id": uuid4()}), 404, "alert_not_found")
    c2 = make_company(db)
    team_x = make_team(db, company_id=c2["company_id"])
    x = login(TestClient(app), make_user(db, role="field", team_id=team_x["team_id"], company_id=c2["company_id"]))
    _is(_send(x, task), 404, "alert_not_found")
    _is(_send(field_client, task, {"result": "khac"}), 422, "invalid_input")
    _is(_send(field_client, task, {"result": "fixed", "diameter_mm": "nan"}), 422, "invalid_input")
    _is(_send(field_client, task, {**FULL, "ended_at": "2026-12-16T07:00:00+07:00"}), 422, "end_before_start")
    assert _count(db) == 0
    assert _send(field_client, task).status_code == 201
    _is(_send(field_client, task), 409, "invalid_state")
    b = insert_alert(db, DMA_34, state="closed", team_id=team["team_id"], closed={"reason": "REPAIRED"})
    _is(_send(field_client, b), 409, "alert_closed")


# ---------------------------------------------------------------- sửa kết quả


def test_edit_until_locked(db, field_client, op_client, task):
    rid = _send(field_client, task, FULL).json()["report_id"]
    r = _edit(field_client, rid, {"result": "leak_not_fixed", "cause_code": "TRO_NC", "note": "sửa"})
    assert r.status_code == 200 and r.json()["result"] == "leak_not_fixed" and r.json()["diameter_mm"] is None
    a = op_client.get(f"{API}/alerts/{task['alert_id']}").json()
    assert a["state"] == "reported" and a["history"][-1]["text"] == "Hiện trường sửa kết quả: Có rò rỉ, chưa sửa xong"
    op_client.post(f"{API}/alerts/{task['alert_id']}/conclusion", json={"code": "confirmed_leak"})
    _is(_edit(field_client, rid), 409, "report_locked")
    op_client.post(f"{API}/alerts/{task['alert_id']}/close", json={"reason": "REPAIRED", "confirm_ai_open": True})
    _is(_edit(field_client, rid), 409, "alert_closed")


def test_edit_permissions(db, app, field_client, field_client2, op_client, task, team2):
    from fastapi.testclient import TestClient

    rid = _send(field_client, task).json()["report_id"]
    _is(_edit(op_client, rid), 403, "forbidden")
    _is(_edit(field_client2, rid), 403, "not_your_task")
    _is(_edit(field_client, uuid4()), 404, "report_not_found")
    c2 = make_company(db)
    x = login(TestClient(app), make_user(db, role="field", company_id=c2["company_id"]))
    _is(_edit(x, rid), 404, "report_not_found")
    op_client.post(f"{API}/alerts/{task['alert_id']}/assign",
                   json={"team_id": str(team2["team_id"]), "due_date": "2030-01-01"})
    _is(_edit(field_client, rid), 403, "not_your_task")


# ---------------------------------------------------------------- ảnh


def _files(*contents):
    return [("photos", (f"a{i}.jpg", c, "image/jpeg")) for i, c in enumerate(contents)]


@pytest.fixture
def minio(monkeypatch):
    """MinIO giả ở tầng HTTP: ghi lại lời gọi; đặt `fail_at` để lỗi ở lần PUT thứ n."""
    s = get_settings()
    for k, v in dict(MINIO_ENDPOINT="minio.test:9000", MINIO_ACCESS_KEY="ak", MINIO_SECRET_KEY="sk").items():
        monkeypatch.setattr(s, k, v)
    box = {"calls": [], "fail_at": None, "store": {}}

    def handler(req):
        box["calls"].append((req.method, str(req.url)))
        puts = sum(m == "PUT" for m, _ in box["calls"])
        if req.method == "PUT" and puts == box["fail_at"]:
            return httpx.Response(500)
        if req.method == "PUT":
            box["store"][str(req.url)] = req.content
        if req.method == "GET":
            body = box["store"].get(str(req.url))
            return httpx.Response(404) if body is None else httpx.Response(200, content=body)
        return httpx.Response(200)

    monkeypatch.setattr(photos, "_transport", httpx.MockTransport(handler))
    return box


@pytest.fixture
def no_minio(monkeypatch):
    monkeypatch.setattr(get_settings(), "MINIO_ENDPOINT", "")


def test_photo_without_storage_saves_nothing(db, no_minio, field_client, task):
    _is(_send(field_client, task, FULL, _files(JPG)), 503, "photo_storage_unavailable")
    assert _count(db) == 0
    assert db.execute("SELECT state FROM app.alerts").fetchone()["state"] == "assigned"
    assert db.execute("SELECT count(*) AS n FROM app.history").fetchone()["n"] == 0
    rid = _send(field_client, task, FULL).json()["report_id"]
    _is(_edit(field_client, rid, {"result": "no_leak"}, _files(JPG)), 503, "photo_storage_unavailable")
    assert db.execute("SELECT result FROM app.field_reports").fetchone()["result"] == "fixed"


def test_photo_checks(db, field_client, task, monkeypatch):
    _is(_send(field_client, task, FULL, _files(b"GIF89a....")), 415, "photo_type")
    _is(_send(field_client, task, FULL, _files(*[JPG] * 11)), 422, "too_many_photos")
    monkeypatch.setattr(get_settings(), "PHOTO_MAX_BYTES", 20)
    _is(_send(field_client, task, FULL, _files(JPG)), 413, "photo_too_large")
    assert _count(db) == 0


BUCKET = "https://minio.test:9000/report/"


def _keys(db):
    return db.execute("SELECT photo_urls FROM app.field_reports").fetchone()["photo_urls"]


def test_photo_upload_edit_remove(db, minio, field_client, task):
    """Xếp report / {report_id} / ảnh; DB giữ khoá, API trả đường dẫn của BE."""
    d = _send(field_client, task, FULL, _files(JPG, JPG)).json()
    rid, urls, keys = d["report_id"], [p["url"] for p in d["photos"]], _keys(db)
    assert len(keys) == 2 and all(re.fullmatch(rf"{rid}/\d{{8}}-\d{{6}}-0[12]-[0-9a-f]{{4}}\.jpg", k) for k in keys)
    assert urls == [f"{API}/field-reports/{rid}/photos/{k.split('/')[1]}" for k in keys]
    assert minio["calls"] == [("PUT", BUCKET + k) for k in keys]
    minio["calls"].clear()
    d = _edit(field_client, rid, {**FULL, "remove_photo_urls": [urls[0], "https://la.example/x.jpg"]},
              _files(JPG)).json()
    now = _keys(db)
    assert now[0] == keys[1] and len(now) == 2 and now[1].startswith(f"{rid}/")
    assert minio["calls"] == [("PUT", BUCKET + now[1]), ("DELETE", BUCKET + keys[0])]  # không đụng URL lạ


def test_photo_view(db, app, minio, client, op_client, field_client, field_client2, task):
    from fastapi.testclient import TestClient

    url = _send(field_client, task, FULL, _files(JPG)).json()["photos"][0]["url"]
    for c in (op_client, field_client):
        r = c.get(url)
        assert r.status_code == 200 and r.content == JPG and r.headers["content-type"] == "image/jpeg"
        assert r.headers["cache-control"].startswith("private")
    assert TestClient(app).get(url).status_code == 401
    _is(field_client2.get(url), 404, "photo_not_found")
    c2 = make_company(db)
    x = login(TestClient(app), make_user(db, role="operator", company_id=c2["company_id"]))
    _is(x.get(url), 404, "photo_not_found")
    _is(op_client.get(url[:-8] + "0000.jpg"), 404, "photo_not_found")  # không có trong DB
    minio["store"].clear()
    _is(op_client.get(url), 404, "photo_not_found")  # có trong DB, mất trong kho


def test_photo_upload_failure_rolls_back(db, minio, field_client, task):
    minio["fail_at"] = 2
    _is(_send(field_client, task, FULL, _files(JPG, JPG)), 503, "photo_storage_unavailable")
    assert _count(db) == 0 and [m for m, _ in minio["calls"]] == ["PUT", "PUT", "DELETE"]


def test_photo_types_by_signature():
    assert photos._ext(JPG) == "jpg" and photos._ext(b"\x89PNG\r\n\x1a\n") == "png"
    assert photos._ext(b"RIFF0000WEBP") == "webp" and photos._ext(b"0000ftypheic") == "heic"
    assert photos._ext(b"0000ftypisom") is None


def test_sigv4_matches_aws_example():
    """Ví dụ "PUT Object" trong tài liệu Amazon S3 (Signature Calculations for the Authorization Header)."""
    h = photos.sign_v4(
        "PUT", "https://examplebucket.s3.amazonaws.com/test%24file.text",
        {"Date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"},
        b"Welcome to Amazon S3.", "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        datetime(2013, 5, 24, tzinfo=UTC))
    assert h["authorization"].endswith("Signature=98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd")


def test_new_event_shows_in_running_task(db, field_client, task):
    e = ev("E-NEW")
    db.execute(
        """INSERT INTO app.events (company_id, event_code, alert_id, seq_no, version, run_id, changed_at, change_reason,
               dma_id, kind, stream, status, started_at_est, detected_at, confidence)
           VALUES (%s, 'E-NEW', %s, 2, 1, 0, now(), 'NEW', %s, 'LEAK', 'NIGHT', 'ONGOING', %s, %s, 'LOW')""",
        (task["company_id"], task["alert_id"], task["dma_id"], e["started_at_est"], e["detected_at"]))
    assert [x["seq_no"] for x in field_client.get(f"{API}/my-tasks").json()[0]["events"]] == [1, 2]
