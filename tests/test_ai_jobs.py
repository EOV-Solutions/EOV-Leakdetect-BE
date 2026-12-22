"""Cổng run-finished, báo AI, việc nền đọc bù, quá hạn. Dịch vụ AI thay bằng httpx.MockTransport, chỉ trong test."""

import json
import logging
from datetime import date, datetime, timedelta

import httpx
import pytest

from app.core.config import get_settings
from app.db.seed_hanoi import COMPANY_ID, DMA_34, DMA_442
from app.integrations import ai_notify
from app.integrations.ai_notify import AiNotifyError, notify_new_data
from app.jobs import ai_catchup, ingest, overdue
from app.worker import main as worker
from tests import factories
from tests.factories import VN, ai_run, ev, insert_alert, t

URL = "/api/ai/run-finished"
KEY = {"X-API-KEY": "test-ai-callback-key"}


def _body(r, **kw):
    return {"company_id": str(COMPANY_ID), "run_id": r["run_id"], "seq": r["seq"], "status": "SUCCEEDED",
            "data_until": "2026-12-21T14:00:00+07:00", **kw}


def _company(db):
    return db.execute("SELECT * FROM app.companies WHERE company_id = %s", (COMPANY_ID,)).fetchone()


# ---------------------------------------------------------------- cổng nhận tin


def test_callback_groups_and_is_repeatable(db, client, operator):
    r = ai_run(db, [ev("E1")])
    for _ in range(2):
        res = client.post(URL, json=_body(r), headers=KEY)
        assert res.status_code == 200 and res.json() == {"received": True}
    assert db.execute("SELECT count(*) AS n FROM app.alerts").fetchone()["n"] == 1
    assert _company(db)["ai_read_seq"] == r["seq"]


def test_callback_key(db, client, monkeypatch):
    r = ai_run(db, [ev("E1")])
    for h in ({}, {"X-API-KEY": "sai"}, {"X-API-KEY": ""}):
        res = client.post(URL, json=_body(r), headers=h)
        assert res.status_code == 401 and res.json()["detail"] == "invalid_api_key"
    monkeypatch.setattr(get_settings(), "AI_CALLBACK_KEY", "")  # chưa cấu hình: không nhận ai
    assert client.post(URL, json=_body(r), headers={"X-API-KEY": ""}).status_code == 401
    assert _company(db)["ai_read_seq"] == 0


def test_callback_errors_and_failed_run(db, client):
    r = ai_run(db, [ev("E1")])
    res = client.post(URL, json=_body(r, company_id="00000000-0000-0000-0000-000000000000"), headers=KEY)
    assert res.status_code == 404 and res.json()["detail"] == "company_not_found"
    assert client.post(URL, json=_body(r, status="LA"), headers=KEY).status_code == 422
    assert client.post(URL, json=_body(r, status="FAILED"), headers=KEY).status_code == 200
    assert _company(db)["ai_read_seq"] == 0  # FAILED: chỉ ghi nhận
    assert client.post("/v1/leakdetect" + URL, json=_body(r), headers=KEY).status_code == 404


# ---------------------------------------------------------------- báo AI


@pytest.fixture
def ai_cfg(monkeypatch):
    monkeypatch.setattr(get_settings(), "AI_SERVICE_URL", "http://ai.test/")
    monkeypatch.setattr(get_settings(), "AI_API_KEY", "khoa-bi-mat")


def test_notify_sends_and_marks(db, ai_cfg):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(202, json={"run_id": 1, "accepted": True})

    until = datetime.fromisoformat("2026-12-16T17:45:00+00:00")
    assert notify_new_data(COMPANY_ID, until, transport=httpx.MockTransport(handler)) is True
    [req] = seen
    assert req.method == "POST" and str(req.url) == "http://ai.test/ai/v1/notify"
    assert req.headers["x-api-key"] == "khoa-bi-mat"
    assert json.loads(req.content) == {"company_id": str(COMPANY_ID), "data_until": "2026-12-17T00:45:00+07:00"}
    assert _company(db)["ai_notified_until"] == until
    notify_new_data(COMPANY_ID, until - timedelta(hours=1), transport=httpx.MockTransport(handler))
    assert _company(db)["ai_notified_until"] == until  # mốc không lùi


def test_notify_failures_keep_mark_and_hide_key(db, ai_cfg, caplog):
    caplog.set_level(logging.DEBUG)
    now = datetime.now(VN)
    assert notify_new_data(COMPANY_ID, now, transport=httpx.MockTransport(lambda r: httpx.Response(503))) is False

    def down(req):
        raise httpx.ConnectError("không nối được", request=req)

    for h in (lambda r: httpx.Response(401), lambda r: httpx.Response(500), down):
        with pytest.raises(AiNotifyError) as e:
            notify_new_data(COMPANY_ID, now, transport=httpx.MockTransport(h))
        assert "khoa-bi-mat" not in str(e.value)
    assert _company(db)["ai_notified_until"] is None
    assert "khoa-bi-mat" not in caplog.text


def test_notify_without_config_is_an_error(monkeypatch):
    monkeypatch.setattr(get_settings(), "AI_SERVICE_URL", "")
    monkeypatch.setattr(get_settings(), "AI_API_KEY", "")
    with pytest.raises(AiNotifyError, match="AI_SERVICE_URL, AI_API_KEY"):
        notify_new_data(COMPANY_ID, datetime.now(VN))


def test_worker_retries_until_ai_accepts(db, monkeypatch, caplog):
    """Vòng 1 báo hỏng; vòng 2 không có số mới vẫn báo lại; AI nhận rồi thì thôi."""
    db.execute("UPDATE app.companies SET readings_until = %s WHERE company_id = %s", (t("2026-12-17 00:56"), COMPANY_ID))
    monkeypatch.setattr(ingest, "run_all", lambda: [])
    calls, fail = [], [True]

    def fake(company_id, data_until):
        calls.append((company_id, data_until))
        if fail[0]:
            raise AiNotifyError("Dịch vụ AI trả mã 500")
        db.execute("UPDATE app.companies SET ai_notified_until = %s WHERE company_id = %s", (data_until, company_id))
        return True

    monkeypatch.setattr(ai_notify, "notify_new_data", fake)
    worker.run_cycle()
    assert "Dịch vụ AI trả mã 500" in caplog.text
    fail[0] = False
    worker.run_cycle()
    worker.run_cycle()
    assert calls == [(COMPANY_ID, t("2026-12-17 00:45"))] * 2


def test_pending_ai_when_frame_finishes_later(db):
    now = datetime.now(VN)
    frame = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    db.execute("UPDATE app.companies SET readings_until = %s, ai_notified_until = %s WHERE company_id = %s",
               (frame - timedelta(minutes=5), frame - timedelta(minutes=30), COMPANY_ID))
    assert ingest.pending_ai() == [(COMPANY_ID, frame - timedelta(minutes=15))]
    db.execute("UPDATE app.companies SET is_active = false")
    assert ingest.pending_ai() == []


def test_data_until_never_in_an_unfinished_frame():
    # Đồng hồ lệch giờ, điểm cuối sau hiện tại: mốc vẫn là khung đã kết thúc.
    assert ingest.data_until_of(t("2026-12-17 10:16"), t("2026-12-17 10:07")) == t("2026-12-17 09:45")


# ---------------------------------------------------------------- đọc bù


def test_catchup_all_companies_one_failing(db, operator, monkeypatch, caplog):
    other = factories.make_company(db)
    ai_run(db, [ev("X1", dma_id=other["dma_id"])], company_id=other["company_id"])
    ai_run(db, [ev("E1")])
    real = ai_catchup.gom_company
    monkeypatch.setattr(ai_catchup, "gom_company",
                        lambda cid: real(cid) if cid == other["company_id"] else (_ for _ in ()).throw(RuntimeError("hỏng")))
    ai_catchup.run_all()
    assert [a["company_id"] for a in db.execute("SELECT company_id FROM app.alerts").fetchall()] == [other["company_id"]]
    assert "hỏng" in caplog.text


def test_catchup_warns_when_ai_is_late(db, caplog):
    ai_run(db, data_until=t("2026-12-17 00:45"))
    db.execute("UPDATE app.companies SET ai_notified_until = %s WHERE company_id = %s", (t("2026-12-17 01:45"), COMPANY_ID))
    ai_catchup.run_all()
    assert "AI chậm" not in caplog.text
    db.execute("UPDATE app.companies SET ai_notified_until = %s WHERE company_id = %s", (t("2026-12-17 02:00"), COMPANY_ID))
    ai_catchup.run_all()
    assert "AI chậm" in caplog.text


# ---------------------------------------------------------------- quá hạn


def test_overdue_once_per_due_date(db, operator, field_user, field_user2, team, team2):
    vn_today = datetime.now(VN).date()
    a = insert_alert(db, state="assigned", team_id=team["team_id"], due_date=vn_today - timedelta(days=1))
    insert_alert(db, dma_id=DMA_442, state="assigned", team_id=team2["team_id"], due_date=vn_today)
    insert_alert(db, dma_id=DMA_34, state="reported", team_id=team2["team_id"], due_date=vn_today - timedelta(days=9))
    assert overdue.run_once() == 1 and overdue.run_once() == 0
    got = db.execute("SELECT user_id, kind, text, alert_id FROM app.notifications").fetchall()
    assert {n["user_id"] for n in got} == {operator["user_id"], field_user["user_id"]} and len(got) == 2
    assert all(n["kind"] == "overdue" and n["alert_id"] == a["alert_id"] for n in got)
    assert got[0]["text"] == "Quá hạn: C-0001 · DMA 44.1 + 44.3 + 44.4"
    h = db.execute("SELECT text, actor_user_id FROM app.history WHERE entity_id = %s", (str(a["alert_id"]),)).fetchall()
    assert [(x["text"], x["actor_user_id"]) for x in h] == [("Quá hạn", None)]
    # Gia hạn (API cảnh báo xoá dấu) rồi lại quá hạn: báo lần nữa.
    db.execute("UPDATE app.alerts SET due_date = %s, overdue_notified_at = NULL WHERE alert_id = %s",
               (vn_today - timedelta(days=1), a["alert_id"]))
    assert overdue.run_once() == 1


def test_overdue_skips_closed(db, operator):
    insert_alert(db, state="closed", closed={"reason": "REPAIRED"}, due_date=date(2026, 12, 1))
    assert overdue.run_once() == 0


def test_ai_sync_off_only_ingests(db, client, monkeypatch):
    """AI_SYNC_ENABLED=false: vẫn lấy số đo, quá hạn; không báo AI, không gom (cả khi AI gọi run-finished)."""
    from app.api.routes import ai_callback

    calls = []
    monkeypatch.setattr(get_settings(), "AI_SYNC_ENABLED", False)
    monkeypatch.setattr(worker.ingest, "run_all", lambda: calls.append("ingest"))
    monkeypatch.setattr(worker.ingest, "pending_ai", lambda: calls.append("pending"))
    monkeypatch.setattr(worker.ai_catchup, "run_all", lambda: calls.append("gom"))
    monkeypatch.setattr(worker.overdue, "run_once", lambda: calls.append("overdue"))
    monkeypatch.setattr(ai_callback, "gom_company", lambda *_: calls.append("gom"))
    worker.run_cycle()
    r = client.post("/api/ai/run-finished", headers={"X-API-KEY": get_settings().AI_CALLBACK_KEY},
                    json={"company_id": str(COMPANY_ID), "run_id": 1, "seq": 1, "status": "SUCCEEDED",
                          "data_until": "2026-12-16T00:00:00+07:00"})
    assert r.status_code == 200 and calls == ["ingest", "overdue"]
