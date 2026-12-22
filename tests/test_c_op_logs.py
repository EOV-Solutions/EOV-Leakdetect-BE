"""Nhật ký vận hành (API.md mục 6) và bản xem AI đọc app.v_ai_op_logs."""

from uuid import uuid4

import pytest

from app.db.seed_hanoi import DMA_34, DMA_44_GOP, DMA_442
from tests.factories import ev, insert_alert, login, make_company, make_user, t

API = "/v1/leakdetect/op-logs"


def _body(**kw):
    return {"op_type": "flushing", "start_at": "2026-12-06T08:00:00+07:00", "end_at": "2026-12-06T10:00:00+07:00",
            "dma_ids": [str(DMA_44_GOP)], "meter_codes": [], "note": "", **kw}


def _add(c, **kw):
    r = c.post(API, json=_body(**kw))
    assert r.status_code == 201, r.text
    return r.json()


def _is(r, status, code):
    assert r.status_code == status and r.json()["detail"] == code and r.json()["message"], r.text


def _ai(db, op_log_id=None):
    return db.execute("SELECT * FROM app.v_ai_op_logs WHERE op_log_id = coalesce(%s, op_log_id) ORDER BY dma_name",
                      (op_log_id,)).fetchall()


def _alert(db, **kw):
    """Cảnh báo có lần bắt đầu 05/12."""
    return insert_alert(db, events=[ev(f"E-{uuid4().hex[:6]}", started_at_est=t("2026-12-05 01:00"))], **kw)


def _alert_history(db, a):
    return [r["text"] for r in db.execute(
        "SELECT text FROM app.history WHERE entity_type = 'alert' AND entity_id = %s ORDER BY history_id",
        (str(a["alert_id"]),))]


# ---------------------------------------------------------------- thêm


def test_create_and_ai_view(db, op_client):
    o = _add(op_client, dma_ids=[str(DMA_44_GOP), str(DMA_442), str(DMA_442)], meter_codes=["70201"], note=" Xả cuối tuyến ")
    assert o["version"] == 1 and o["recorded_by"] == "Nguyễn Văn An" and o["note"] == "Xả cuối tuyến"
    assert [d["name"] for d in o["dmas"]] == ["DMA 44.1 + 44.3 + 44.4", "DMA 44.2"]
    assert (o["locked"], o["cancelled"], o["overlap_alerts"]) == (False, False, [])
    v = _ai(db)
    assert [r["dma_id"] for r in v] == [DMA_44_GOP, DMA_442]
    for r in v:
        assert r["meter_code"] == "70201" and r["meter_codes"] == ["70201"] and r["op_type"] == "flushing"
        assert (r["start_at"], r["end_at"]) == (t("2026-12-06 08:00"), t("2026-12-06 10:00"))
        assert r["version"] == 1 and r["cancelled"] is False and r["recorded_at"]


def test_create_future_and_naive_time(db, op_client):
    o = _add(op_client, start_at="2030-01-01T08:00:00", end_at="2030-01-01T09:00:00")
    assert o["start_at"] == "2030-01-01T08:00:00+07:00"
    assert _ai(db)[0]["meter_code"] is None


@pytest.mark.parametrize("change,status,code", [
    ({"end_at": "2026-12-06T08:00:00+07:00"}, 422, "end_before_start"),
    ({"dma_ids": []}, 422, "dma_required"),
    ({"dma_ids": [str(uuid4())]}, 404, "dma_not_found"),
    ({"meter_codes": ["khong-co"]}, 404, "meter_not_found"),
    ({"meter_codes": ["81087"]}, 422, "meter_not_in_dma"),
    ({"op_type": "khac"}, 422, "invalid_input"),
])
def test_input_errors_on_create_and_update(db, op_client, change, status, code):
    _is(op_client.post(API, json=_body(**change)), status, code)
    assert _ai(db) == []
    o = _add(op_client)
    _is(op_client.put(f"{API}/{o['op_log_id']}", json={**_body(**change), "version": 1}), status, code)
    assert _ai(db)[0]["version"] == 1


def test_meter_link_must_be_valid_then(op_client):
    # Liên kết có hiệu lực từ 01/10/2026
    _is(op_client.post(API, json=_body(start_at="2026-09-01T08:00:00+07:00", end_at="2026-09-01T09:00:00+07:00",
                                       meter_codes=["70101"])), 422, "meter_not_in_dma")


# ---------------------------------------------------------------- sửa, huỷ


def test_update_versions(db, op_client, app, operator2):
    from fastapi.testclient import TestClient

    o = _add(op_client, note="v1")
    url = f"{API}/{o['op_log_id']}"
    other = login(TestClient(app), operator2)
    r = other.put(url, json={**_body(op_type="valve", dma_ids=[str(DMA_442)], note="v2"), "version": 1})
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["recorded_by"] == "Trần Thị Bình"
    _is(op_client.put(url, json={**_body(), "version": 1}), 409, "op_log_updated")
    v = _ai(db)
    assert len(v) == 1 and (v[0]["version"], v[0]["op_type"], v[0]["dma_id"]) == (2, "valve", DMA_442)
    assert v[0]["recorded_at"].isoformat() == r.json()["recorded_at"] > o["recorded_at"]
    d = op_client.get(url).json()
    assert [(x["version"], x["op_type"], x["note"], x["recorded_by"], x["dmas"][0]["dma_id"]) for x in d["versions"]] == [
        (1, "flushing", "v1", "Nguyễn Văn An", str(DMA_44_GOP)), (2, "valve", "v2", "Trần Thị Bình", str(DMA_442))]
    assert d["versions"][0].keys() == d["versions"][1].keys()
    assert [h["text"] for h in d["history"]] == ["Thêm nhật ký vận hành", "Sửa nhật ký vận hành, bản 2"]
    _is(op_client.put(url, json=_body()), 422, "invalid_input")  # thiếu version


def test_cancel(db, op_client):
    o = _add(op_client)
    url = f"{API}/{o['op_log_id']}"
    _is(op_client.post(f"{url}/cancel", json={"reason": "  "}), 422, "reason_required")
    d = op_client.post(f"{url}/cancel", json={"reason": "Nhập nhầm"}).json()
    assert d["cancelled"] and d["cancel_reason"] == "Nhập nhầm" and d["cancelled_at"] and d["version"] == 1
    v = _ai(db)[0]
    assert v["cancelled"] and v["cancel_reason"] == "Nhập nhầm" and v["cancelled_at"]
    _is(op_client.post(f"{url}/cancel", json={"reason": "x"}), 409, "op_log_cancelled")
    _is(op_client.put(url, json={**_body(), "version": 1}), 409, "op_log_cancelled")


def test_list_filters(op_client):
    a = _add(op_client)
    b = _add(op_client, op_type="valve", dma_ids=[str(DMA_34)], start_at="2026-12-08T08:00:00+07:00",
             end_at="2026-12-08T10:00:00+07:00")
    op_client.post(f"{API}/{a['op_log_id']}/cancel", json={"reason": "x"})

    def ids(**q):
        return [o["op_log_id"] for o in op_client.get(API, params=q).json()]

    a, b = a["op_log_id"], b["op_log_id"]
    assert ids() == [b] and ids(include_cancelled=True) == [b, a]
    assert ids(include_cancelled=True, dma_id=str(DMA_44_GOP)) == [a]
    assert ids(op_type="valve") == [b] and ids(op_type="repair") == []
    q = {"include_cancelled": True}
    assert ids(**q, **{"from": "2026-12-06T09:00:00+07:00", "to": "2026-12-08T08:00:00+07:00"}) == [a]
    assert ids(**q, **{"from": "2026-12-06T10:00:00+07:00"}) == [b]


# ---------------------------------------------------------------- trùng cảnh báo


def test_overlap_open_alert(db, op_client):
    a, other = _alert(db), _alert(db, dma_id=DMA_34)
    before = db.execute("SELECT updated_at FROM app.alerts WHERE alert_id = %s", (a["alert_id"],)).fetchone()
    o = _add(op_client)
    assert o["locked"] is False and o["overlap_alerts"] == [{"alert_id": str(a["alert_id"]), "alert_no": "C-0001"}]
    url = f"{API}/{o['op_log_id']}"
    # Dời ra trước cảnh báo: bản cũ còn trùng nên vẫn ghi lịch sử; sau đó không trùng nữa thì thôi.
    away = _body(start_at="2026-12-01T08:00:00+07:00", end_at="2026-12-01T10:00:00+07:00")
    op_client.put(url, json={**away, "version": 1})
    op_client.put(url, json={**away, "version": 2, "note": "x"})
    op_client.put(url, json={**_body(), "version": 3})
    op_client.post(f"{url}/cancel", json={"reason": "Nhầm"})
    assert _alert_history(db, a) == [
        "Thêm nhật ký vận hành trùng giờ: Súc xả 06/12 08:00–06/12 10:00",
        "Sửa nhật ký vận hành trùng giờ: Súc xả 01/12 08:00–01/12 10:00",
        "Sửa nhật ký vận hành trùng giờ: Súc xả 06/12 08:00–06/12 10:00",
        "Huỷ nhật ký vận hành trùng giờ: Súc xả 06/12 08:00–06/12 10:00"]
    assert _alert_history(db, other) == []
    assert db.execute("SELECT updated_at FROM app.alerts WHERE alert_id = %s", (a["alert_id"],)).fetchone() == before


def test_closed_alert_locks(db, op_client):
    o = _add(op_client)
    free = _add(op_client, start_at="2026-12-01T08:00:00+07:00", end_at="2026-12-01T10:00:00+07:00")
    a = _alert(db, state="closed", closed={"reason": "REPAIRED", "at": t("2026-12-10 10:00")})
    url = f"{API}/{o['op_log_id']}"
    got = op_client.get(url).json()
    assert got["locked"] is True and got["overlap_alerts"][0]["alert_id"] == str(a["alert_id"])
    _is(op_client.put(url, json={**_body(note="x"), "version": 1}), 409, "op_log_locked")
    _is(op_client.post(f"{url}/cancel", json={"reason": "x"}), 409, "op_log_locked")
    _is(op_client.post(API, json=_body()), 409, "op_log_overlaps_closed_alert")
    _is(op_client.put(f"{API}/{free['op_log_id']}", json={**_body(), "version": 1}), 409, "op_log_overlaps_closed_alert")
    # Sau lúc đóng, hoặc vùng khác: ghi được
    _add(op_client, start_at="2026-12-10T10:00:00+07:00", end_at="2026-12-10T12:00:00+07:00")
    _add(op_client, dma_ids=[str(DMA_34)])


# ---------------------------------------------------------------- quyền, công ty


def test_permissions_and_company(db, app, op_client, field_client, client):
    from fastapi.testclient import TestClient

    o = _add(op_client)
    url = f"{API}/{o['op_log_id']}"
    for c, status, code in ((field_client, 403, "forbidden"), (client, 401, "not_authenticated")):
        _is(c.get(API), status, code)
        _is(c.get(url), status, code)
        _is(c.post(API, json=_body()), status, code)
        _is(c.put(url, json={**_body(), "version": 1}), status, code)
        _is(c.post(f"{url}/cancel", json={"reason": "x"}), status, code)
    c2 = make_company(db)
    boss = login(TestClient(app), make_user(db, company_id=c2["company_id"]))
    assert boss.get(API, params={"include_cancelled": True}).json() == []
    _is(boss.get(url), 404, "op_log_not_found")
    _is(boss.put(url, json={**_body(dma_ids=[str(c2["dma_id"])]), "version": 1}), 404, "op_log_not_found")
    _is(boss.post(f"{url}/cancel", json={"reason": "x"}), 404, "op_log_not_found")
    _is(boss.post(API, json=_body()), 404, "dma_not_found")
    _is(op_client.post(API, json=_body(meter_codes=["X-01"])), 404, "meter_not_found")
