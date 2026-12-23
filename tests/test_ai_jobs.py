"""Cổng run-finished, báo AI, việc nền đọc bù, quá hạn. Dịch vụ AI thay bằng httpx.MockTransport, chỉ trong test."""

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta

import httpx
import pytest

from app.core.config import get_settings
from app.db.seed_hanoi import COMPANY_ID, DMA_34, DMA_442
from app.integrations.ai_notify import AiNotifyError, notify_new_data
from app.jobs import ai_catchup, ai_sync, ingest, overdue
from app.worker import main as worker
from tests import factories
from tests.factories import VN, add_points, ai_run, ev, insert_alert, t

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
    assert notify_new_data(COMPANY_ID, until, transport=httpx.MockTransport(handler)) == 1
    [req] = seen
    assert req.method == "POST" and str(req.url) == "http://ai.test/ai/v1/notify"
    assert req.headers["x-api-key"] == "khoa-bi-mat"
    assert json.loads(req.content) == {"company_id": str(COMPANY_ID), "data_until": "2026-12-17T00:45:00+07:00"}
    assert _company(db)["ai_notified_until"] == until
    notify_new_data(COMPANY_ID, until - timedelta(hours=1), transport=httpx.MockTransport(handler))
    assert _company(db)["ai_notified_until"] == until - timedelta(hours=1)  # khung báo gần nhất


def test_notify_failures_keep_mark_and_hide_key(db, ai_cfg, caplog):
    caplog.set_level(logging.DEBUG)
    now = datetime.now(VN)
    assert notify_new_data(COMPANY_ID, now, transport=httpx.MockTransport(lambda r: httpx.Response(503))) is None

    def down(req):
        raise httpx.ConnectError("không nối được", request=req)

    # 202 mà không có run_id thì không biết chờ lần chạy nào: coi như chưa báo được.
    for h in (lambda r: httpx.Response(401), lambda r: httpx.Response(500), down,
              lambda r: httpx.Response(202, json={}), lambda r: httpx.Response(202, text="ok")):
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


def test_data_until_never_in_an_unfinished_frame():
    # Đồng hồ lệch giờ, điểm cuối sau hiện tại: mốc vẫn là khung đã kết thúc.
    assert ai_sync.data_until_of(t("2026-12-17 10:16"), t("2026-12-17 10:07")) == t("2026-12-17 09:45")


# ---------------------------------------------------------------- báo AI từng khung, chờ, gom


class FakeAi:
    """Dịch vụ AI giả: nhận một khung thì ghi luôn lần chạy vào schema ai (một dòng mỗi khung, như chỉ mục run_detect_once).

    `behave[khung]`: mã HTTP để từ chối; "FAILED"; "RUNNING" (nhận mà không bao giờ xong).
    `rerun`: gọi lại khung FAILED thì chạy lại trên dòng cũ, không thì trả run_id cũ như khung đã xong."""

    def __init__(self, db):
        self.db, self.sent, self.behave, self.events, self.default = db, [], {}, {}, None
        self.rerun, self.read_behind = False, 0

    def __call__(self, company_id, frame):
        self.sent.append(frame)
        # Gửi khung này thì các khung trước phải đã gom xong.
        done = self.db.execute("SELECT coalesce(max(seq), 0) AS n FROM ai.run WHERE status <> 'FAILED'").fetchone()["n"]
        self.read_behind = max(self.read_behind, done - _company(self.db)["ai_read_seq"])
        how = self.behave.get(frame, self.default)
        if how == 503:
            return None
        if isinstance(how, int):
            raise AiNotifyError(f"Dịch vụ AI trả mã {how}")
        old = self.db.execute("SELECT run_id, status FROM ai.run WHERE kind = 'DETECT' AND data_until = %s", (frame,)).fetchone()
        if old and old["status"] == "FAILED" and self.rerun:
            self._finish(old["run_id"], how or "SUCCEEDED")
        if old:
            return old["run_id"]
        if how == "RUNNING":
            return self.db.execute(
                """INSERT INTO ai.run (company_id, kind, data_until, status, started_at)
                   VALUES (%s, 'DETECT', %s, 'RUNNING', now()) RETURNING run_id""", (company_id, frame)).fetchone()["run_id"]
        return ai_run(self.db, self.events.get(frame, []), status=how or "PARTIAL", data_until=frame)["run_id"]

    def _finish(self, run_id, status):
        with self.db.transaction():
            seq = self.db.execute("UPDATE ai.seq_counter SET last_seq = last_seq + 1 RETURNING last_seq").fetchone()["last_seq"]
            self.db.execute("UPDATE ai.run SET status = %s, seq = %s, finished_at = clock_timestamp() WHERE run_id = %s",
                            (status, seq, run_id))


@pytest.fixture
def fake_ai(db, monkeypatch):
    f = FakeAi(db)
    monkeypatch.setattr(ai_sync, "notify_new_data", f)
    monkeypatch.setattr(ai_sync, "RUN_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(ai_sync, "RERUN_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(ai_sync, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(ingest, "run_all", lambda: set())
    ai_sync._tries.clear()
    ai_sync._held.clear()
    return f


F0 = t("2026-12-16 00:00")


def _frames(n, start=F0):
    return [start + timedelta(minutes=15 * k) for k in range(n)]


def _have(db, frames):
    add_points(db, "81087", "flow_fwd", [(f + timedelta(minutes=11), 5.0) for f in frames])


@pytest.fixture
def analysed(db, fake_ai):
    """AI đã phân tích tới 15/12 23:45."""
    ai_run(db, [ev("E1")], data_until=F0 - timedelta(minutes=15))


def test_sync_reports_each_missing_frame_in_order(db, operator, fake_ai, analysed, caplog):
    """Số có tới 16/12 02:15: báo đủ 10 khung, đúng thứ tự, xong và gom khung này mới sang khung sau."""
    caplog.set_level(logging.INFO)
    ai_run(db, kind="RECOMPUTE", data_until=t("2026-12-17 00:00"))  # không phải lần phân tích khung
    _have(db, _frames(10))
    fake_ai.events = {F0 + timedelta(minutes=30): [ev("E1", 2, change_reason="UPDATE", excess_m3h=9.9)]}
    worker.run_cycle()
    assert fake_ai.sent == _frames(10) and fake_ai.read_behind == 0
    assert _company(db)["ai_read_seq"] == 12
    assert [x["latest_excess_m3h"] for x in db.execute("SELECT latest_excess_m3h FROM app.alerts").fetchall()] == [9.9]
    for text in ("đã phân tích tới 15/12 23:45; còn 10 khung", "[3/10] đã báo AI khung 16/12 00:30, run_id 5",
                 "AI xong khung 16/12 00:30, run_id 5, PARTIAL", "đã gom, E1 v2 LEAK ONGOING", "xong 10/10 khung"):
        assert text in caplog.text
    worker.run_cycle()
    assert len(fake_ai.sent) == 10  # hết khung thì thôi


def test_sync_ignores_stale_app_marks(db, fake_ai, analysed):
    """Xoá số, AI quay mốc: mốc cũ của app còn ở 17/12 không ảnh hưởng, có số lại thì báo từ đúng chỗ."""
    db.execute("UPDATE app.companies SET readings_until = %s, ai_notified_until = %s",
               (t("2026-12-17 00:56"), t("2026-12-17 00:45")))
    _have(db, _frames(1, F0 - timedelta(minutes=15)))
    worker.run_cycle()
    assert fake_ai.sent == []  # chưa lấy bù được thì chưa có gì để báo
    _have(db, _frames(3))
    worker.run_cycle()
    assert fake_ai.sent == _frames(3)


def test_sync_company_without_any_run_sends_last_frame_only(db, fake_ai):
    _have(db, _frames(5))
    worker.run_cycle()
    worker.run_cycle()
    assert fake_ai.sent == _frames(5)[-1:]


def test_sync_reports_empty_frames_between(db, fake_ai, analysed):
    _have(db, [F0, _frames(9)[-1]])  # eKMap mất 7 khung ở giữa
    worker.run_cycle()
    assert fake_ai.sent == _frames(9)


@pytest.mark.parametrize("code", [503, 401, 500])
def test_sync_stops_when_ai_refuses_then_continues(db, fake_ai, analysed, caplog, code):
    _have(db, _frames(4))
    bad = _frames(4)[2]
    fake_ai.behave = {bad: code}
    for _ in range(4):  # AI chưa nhận: chờ mãi ở khung này, không bỏ qua
        worker.run_cycle()
    assert fake_ai.sent == _frames(2) + [bad] * 4
    assert str(code) in caplog.text
    fake_ai.behave = {}
    worker.run_cycle()
    assert fake_ai.sent[-2:] == _frames(4)[2:]


def test_sync_failed_run_stops_then_succeeds_when_ai_reruns(db, fake_ai, analysed, caplog):
    _have(db, _frames(4))
    bad = _frames(4)[1]
    fake_ai.rerun, fake_ai.behave = True, {bad: "FAILED"}
    worker.run_cycle()
    assert fake_ai.sent == [F0, bad] and "AI báo FAILED (lần 1/3), vòng sau gọi lại" in caplog.text
    fake_ai.behave = {}
    worker.run_cycle()
    assert fake_ai.sent == [F0, bad] + _frames(4)[1:]
    assert "bỏ qua" not in caplog.text and ai_sync.pending_frames(COMPANY_ID) == [] and not ai_sync._tries


def test_sync_failed_run_skipped_when_ai_does_not_rerun(db, fake_ai, analysed, caplog):
    """Gọi lại mà AI trả đúng run_id đã FAILED: ghi lỗi, sang khung sau ngay trong vòng đó."""
    _have(db, _frames(4))
    bad = _frames(4)[1]
    fake_ai.behave = {bad: "FAILED"}
    worker.run_cycle()
    assert fake_ai.sent == [F0, bad]
    worker.run_cycle()
    assert fake_ai.sent == [F0, bad] + _frames(4)[1:]
    assert "và không chạy lại: bỏ qua, sang khung sau" in caplog.text
    worker.run_cycle()
    assert len(fake_ai.sent) == 5 and ai_sync.pending_frames(COMPANY_ID) == []


def test_sync_failed_again_and_again_is_skipped(db, fake_ai, analysed):
    """AI có chạy lại nhưng lần nào cũng hỏng; khung cuối cùng hỏng cũng không gọi mãi."""
    _have(db, _frames(2))
    fake_ai.rerun, fake_ai.default = True, "FAILED"
    for _ in range(10):
        worker.run_cycle()
    assert fake_ai.sent == [F0] * 3 + _frames(2)[1:] * 3


def test_sync_run_never_finishes(db, fake_ai, analysed, caplog):
    """Quá hạn chờ: dừng vòng này, vòng sau tiếp từ đúng khung đó. AI ghi xong muộn thì đi tiếp."""
    _have(db, _frames(3))
    fake_ai.behave = {F0: "RUNNING"}
    for _ in range(4):
        worker.run_cycle()
    assert fake_ai.sent == [F0] * 4 and "AI vẫn chưa chạy xong, vòng sau làm tiếp" in caplog.text
    run = db.execute("SELECT run_id FROM ai.run WHERE data_until = %s", (F0,)).fetchone()["run_id"]
    fake_ai._finish(run, "SUCCEEDED")
    worker.run_cycle()
    assert fake_ai.sent == [F0] * 4 + _frames(3)[1:] and _company(db)["ai_read_seq"] == 4


def test_sync_same_mark_returns_old_finished_run(db, fake_ai, analysed, monkeypatch):
    """Gọi lại khung đã xong (AI trả run_id cũ, không gửi run-finished): thấy xong ngay, gom, sang khung sau."""
    _have(db, _frames(2))
    old = ai_run(db, data_until=F0)
    monkeypatch.setattr(ai_sync, "_last_done", lambda _: F0 - timedelta(minutes=15))
    assert ai_sync.sync_company(COMPANY_ID, "hanoi", threading.Event()) == 2
    assert fake_ai.sent == _frames(2) and _company(db)["ai_read_seq"] == old["seq"] + 1


def test_sync_unknown_run_id_does_not_hang(db, monkeypatch, fake_ai, analysed, caplog):
    """AI trả run_id mà ai.run không có dòng đó (quay mốc chưa sạch)."""
    _have(db, _frames(2))
    monkeypatch.setattr(ai_sync, "notify_new_data", lambda *_: 999999)
    worker.run_cycle()
    assert "ai.run vẫn không có lần chạy này" in caplog.text


def test_sync_limits_frames_per_round(db, fake_ai, analysed, monkeypatch):
    monkeypatch.setattr(ai_sync, "MAX_FRAMES", 4)
    _have(db, _frames(10))
    worker.run_cycle()
    assert fake_ai.sent == _frames(4)
    monkeypatch.setattr(ai_sync, "ROUND_SECONDS", -1)  # hết giờ của vòng: để vòng sau
    worker.run_cycle()
    assert fake_ai.sent == _frames(4)
    monkeypatch.setattr(ai_sync, "ROUND_SECONDS", 600)
    worker.run_cycle()
    worker.run_cycle()
    assert fake_ai.sent == _frames(10)


def test_sync_waits_for_complete_readings(db, fake_ai, analysed, monkeypatch, caplog):
    """eKMap lỗi một đồng hồ: chờ, nhưng không chờ mãi."""
    _have(db, _frames(2))
    monkeypatch.setattr(ingest, "run_all", lambda: {COMPANY_ID})
    worker.run_cycle()
    assert fake_ai.sent == [] and "lấy số từ eKMap chưa đủ" in caplog.text
    monkeypatch.setattr(ingest, "run_all", lambda: set())
    worker.run_cycle()
    assert fake_ai.sent == _frames(2)
    _have(db, _frames(3)[2:])
    monkeypatch.setattr(ingest, "run_all", lambda: {COMPANY_ID})
    for _ in range(ai_sync.HOLD_ROUNDS):
        worker.run_cycle()
    assert fake_ai.sent == _frames(2)
    worker.run_cycle()
    assert fake_ai.sent == _frames(3)


def test_sync_stops_on_sigterm(db, fake_ai, analysed, monkeypatch):
    """Đang chờ một lần chạy không bao giờ xong mà nhận lệnh dừng: thoát ngay."""
    monkeypatch.setattr(ai_sync, "RUN_WAIT_SECONDS", 60)
    _have(db, _frames(3))
    fake_ai.default = "RUNNING"
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    started = time.monotonic()
    ai_sync.run_all(stop)
    assert time.monotonic() - started < 10 and fake_ai.sent == [F0]


def test_sync_one_company_failing_does_not_stop_others(db, fake_ai, analysed, monkeypatch, caplog):
    other = factories.make_company(db, code="aaa")
    _have(db, _frames(1))
    real = ai_sync.pending_frames
    monkeypatch.setattr(ai_sync, "pending_frames",
                        lambda cid: real(cid) if cid != other["company_id"] else (_ for _ in ()).throw(RuntimeError("hỏng")))
    worker.run_cycle()
    assert fake_ai.sent == [F0] and "hỏng" in caplog.text


def test_sync_warns_when_ai_is_late(db, fake_ai, caplog):
    ai_run(db, data_until=t("2026-12-17 00:45"))
    _have(db, [t("2026-12-17 01:45")])
    fake_ai.default = 500
    worker.run_cycle()
    assert "AI chậm" not in caplog.text
    _have(db, [t("2026-12-17 02:00")])
    worker.run_cycle()
    assert "AI chậm" in caplog.text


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


def test_ai_sync_off_only_ingests(db, client, monkeypatch, caplog):
    """AI_SYNC_ENABLED=false: vẫn lấy số đo, quá hạn; không báo AI, không gom (cả khi AI gọi run-finished)."""
    from app.api.routes import ai_callback

    calls = []
    monkeypatch.setattr(get_settings(), "AI_SYNC_ENABLED", False)
    monkeypatch.setattr(worker.ingest, "run_all", lambda: calls.append("ingest"))
    monkeypatch.setattr(worker.ai_sync, "run_all", lambda *_: calls.append("notify"))
    monkeypatch.setattr(worker.ai_catchup, "run_all", lambda: calls.append("gom"))
    monkeypatch.setattr(worker.overdue, "run_once", lambda: calls.append("overdue"))
    monkeypatch.setattr(ai_callback, "gom_company", lambda *_: calls.append("gom"))
    worker.run_cycle()
    r = client.post("/api/ai/run-finished", headers={"X-API-KEY": get_settings().AI_CALLBACK_KEY},
                    json={"company_id": str(COMPANY_ID), "run_id": 1, "seq": 1, "status": "SUCCEEDED",
                          "data_until": "2026-12-16T00:00:00+07:00"})
    assert r.status_code == 200 and calls == ["ingest", "overdue"]
    assert "đã nhận tin lần chạy 1 nhưng không gom" in caplog.text
