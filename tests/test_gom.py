"""Gom cảnh báo (app/services/gom.py): 4 quy tắc, bảng change_reason, mốc seq, chạy chồng, đọc bù."""

import threading
from datetime import date, timedelta

import psycopg
import pytest

from app.core.config import get_settings
from app.db.pool import transaction
from app.db.seed_hanoi import COMPANY_ID, DMA_34, DMA_44_GOP, DMA_442
from app.services import gom
from app.services.gom import gom_company
from app.services.history import add_history
from app.services.notify import CHANNEL
from tests import factories
from tests.factories import ai_run, ev, t


def run(db, *versions, **kw):
    ai_run(db, list(versions), **kw)
    return gom_company(COMPANY_ID)


def alerts(db, company_id=COMPANY_ID):
    return db.execute("SELECT * FROM app.alerts WHERE company_id = %s ORDER BY alert_no", (company_id,)).fetchall()


def event(db, code):
    return db.execute("SELECT * FROM app.events WHERE event_code = %s", (code,)).fetchone()


def notes(db, user=None):
    q = "SELECT kind, text, user_id FROM app.notifications ORDER BY created_at, kind"
    return [(n["kind"], n["text"]) for n in db.execute(q).fetchall() if user is None or n["user_id"] == user["user_id"]]


def kinds(db, user=None):
    return sorted(k for k, _ in notes(db, user))


def clear_notes(db):
    db.execute("DELETE FROM app.notifications")


def seq_of(db, company_id=COMPANY_ID):
    return db.execute("SELECT ai_read_seq FROM app.companies WHERE company_id = %s", (company_id,)).fetchone()["ai_read_seq"]


def history(db, alert_id):
    return [h["text"] for h in db.execute(
        "SELECT text FROM app.history WHERE entity_type = 'alert' AND entity_id = %s ORDER BY at, history_id", (str(alert_id),))]


def assign(db, alert_id, team, state="assigned"):
    db.execute("UPDATE app.alerts SET state = %s, team_id = %s, due_date = %s WHERE alert_id = %s",
               (state, team["team_id"], date.today() + timedelta(days=3), alert_id))


def close(db, alert_id):
    db.execute("""UPDATE app.alerts SET state = 'closed', close_reason = 'REPAIRED', closed_at = now(),
                  flag_close_suggested = false, flag_new_event = false, flag_urgent = false WHERE alert_id = %s""", (alert_id,))


def report_fixed(db, alert_id, team, user):
    db.execute("""INSERT INTO app.field_reports (company_id, alert_id, team_id, result, submitted_by)
                  VALUES (%s, %s, %s, 'fixed', %s)""", (COMPANY_ID, alert_id, team["team_id"], user["user_id"]))


# ---------------------------------------------------------------- 4 quy tắc


def test_rule3_new_leak_opens_alert(db, operator, field_user):
    r = ai_run(db, [ev("E1")])
    assert gom_company(COMPANY_ID) == 1
    [a] = alerts(db)
    assert (a["state"], a["priority"], a["alert_no"], a["event_count"]) == ("unassigned", "normal", 1, 1)
    assert a["dma_id"] == DMA_44_GOP and a["dma_name"] == "DMA 44.1 + 44.3 + 44.4"
    assert a["alerted_at"] == t("2026-12-15 05:10") and a["leak_started_at"] == t("2026-12-13 01:00")
    assert a["latest_excess_m3h"] == 6.4
    assert not any(a[f] for f in ("flag_close_suggested", "flag_new_event", "flag_not_reduced", "flag_urgent"))
    e = event(db, "E1")
    assert (e["alert_id"], e["seq_no"], e["version"], e["run_id"]) == (a["alert_id"], 1, 1, r["run_id"])
    assert notes(db, operator) == [("new_alert", "Cảnh báo mới: C-0001 · DMA 44.1 + 44.3 + 44.4")]
    assert notes(db, field_user) == []
    assert history(db, a["alert_id"]) == ["Mở cảnh báo, lần 1"]
    c = db.execute("SELECT ai_read_seq, ai_read_at FROM app.companies WHERE company_id = %s", (COMPANY_ID,)).fetchone()
    assert c["ai_read_seq"] == r["seq"] and c["ai_read_at"] is not None


def test_rule1_same_event_only_updates_numbers(db, operator):
    run(db, ev("E1"))
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="UPDATE", excess_m3h=7.5, lost_m3=400.0, started_at_est=t("2026-12-12 23:00")))
    [a] = alerts(db)
    assert a["event_count"] == 1 and a["latest_excess_m3h"] == 7.5
    assert a["leak_started_at"] == t("2026-12-12 23:00") and a["alerted_at"] == t("2026-12-15 05:10")
    assert event(db, "E1")["lost_m3"] == 400.0
    assert notes(db) == [] and len(history(db, a["alert_id"])) == 1


def test_rule2_new_event_joins_open_alert_as_next_occurrence(db, operator, field_user):
    # Ví dụ C-2036: lần 1 đã kết thúc, chưa ai đóng, rò lại sau đó.
    run(db, ev("E1", detected_at=t("2026-12-04 05:10"), started_at_est=t("2026-12-03 01:00")))
    run(db, ev("E1", 2, change_reason="ENDED", status="ENDED", ended_at=t("2026-12-11 05:00")))
    assert alerts(db)[0]["flag_close_suggested"]
    clear_notes(db)
    run(db, ev("E2", excess_m3h=3.0))
    [a] = alerts(db)
    assert a["event_count"] == 2 and event(db, "E2")["seq_no"] == 2 and event(db, "E2")["alert_id"] == a["alert_id"]
    assert a["alerted_at"] == t("2026-12-04 05:10") and a["leak_started_at"] == t("2026-12-13 01:00")
    assert a["latest_excess_m3h"] == 3.0 and a["flag_new_event"] and not a["flag_close_suggested"]
    assert notes(db, operator) == [("leak_event_n", "Nghi rò rỉ lần 2: C-0001 · DMA 44.1 + 44.3 + 44.4")]
    assert notes(db, field_user) == []  # chưa giao cho đội
    assert "Nghi rò rỉ lần 2" in history(db, a["alert_id"])


def test_rule2_team_hears_when_assigned(db, operator, field_user, field_user2, team):
    run(db, ev("E1"))
    assign(db, alerts(db)[0]["alert_id"], team)
    clear_notes(db)
    run(db, ev("E2"))
    assert kinds(db, operator) == kinds(db, field_user) == ["leak_event_n"] and kinds(db, field_user2) == []
    a = alerts(db)[0]
    assert a["state"] == "assigned" and a["team_id"] == team["team_id"]  # gom không đổi việc xử lý


def test_rule4_closed_alert_never_reopens(db, operator):
    run(db, ev("E1"))
    first = alerts(db)[0]
    close(db, first["alert_id"])
    before = alerts(db)[0]
    clear_notes(db)
    run(db, ev("E2"))
    a1, a2 = alerts(db)
    assert a1 == before
    assert a2["state"] == "unassigned" and a2["alert_no"] == 2 and event(db, "E2")["seq_no"] == 1
    assert kinds(db) == ["new_alert"]


def test_updates_after_close_are_silent(db, operator):
    run(db, ev("E1"))
    a = alerts(db)[0]
    close(db, a["alert_id"])
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="UPDATE", excess_m3h=9.0, urgent=True))
    run(db, ev("E1", 3, change_reason="ENDED_BY_CLOSURE", status="ENDED"))
    assert len(alerts(db)) == 1 and alerts(db)[0]["latest_excess_m3h"] == 6.4 and not alerts(db)[0]["flag_urgent"]
    assert event(db, "E1")["status"] == "ENDED" and notes(db) == []


# ---------------------------------------------------------------- loại sự kiện


@pytest.mark.parametrize("kind", ["EXPLAINED", "DATA_ERROR"])
def test_only_leak_opens_alerts_until_type_changes(db, operator, kind):
    run(db, ev("E1", kind=kind))
    assert alerts(db) == [] and notes(db) == [] and event(db, "E1")["alert_id"] is None
    run(db, ev("E1", 2, change_reason="TYPE_TO_LEAK", changed_at=t("2026-12-16 05:10")))
    [a] = alerts(db)
    assert a["alerted_at"] == t("2026-12-16 05:10")  # lúc thành nghi rò rỉ, không phải lúc phát hiện bất thường
    assert event(db, "E1")["seq_no"] == 1 and kinds(db) == ["new_alert"]


def test_type_to_explained_leaves_occurrence_and_suggests_close(db, operator):
    run(db, ev("E1"))
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="TYPE_TO_EXPLAINED", kind="EXPLAINED"))
    [a] = alerts(db)
    assert a["event_count"] == 1 and a["flag_close_suggested"] and kinds(db) == ["close_suggested"]
    assert history(db, a["alert_id"])[-2:] == ["Lần 1 đã rõ nguyên nhân", "Đề xuất đóng"]
    clear_notes(db)
    run(db, ev("E1", 3, change_reason="TYPE_TO_LEAK"))
    [a] = alerts(db)
    assert event(db, "E1")["seq_no"] == 1 and not a["flag_close_suggested"] and kinds(db) == ["leak_resumed"]


def test_detected_by_does_not_matter(db, operator):
    run(db, ev("E1", detected_by=["LUAT_LA"]), ev("E2", dma_id=DMA_442, detected_by=[]))
    assert len(alerts(db)) == 2


# ---------------------------------------------------------------- rút lại


def test_retract_only_occurrence(db, operator, field_user, team):
    run(db, ev("E1"))
    a = alerts(db)[0]
    assign(db, a["alert_id"], team)
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="RETRACTED", status="RETRACTED", retracted_at=t("2026-12-16 05:00")))
    a = alerts(db)[0]
    assert a["state"] == "assigned" and a["flag_close_suggested"] and event(db, "E1")["seq_no"] == 1
    assert notes(db, operator) == [("close_suggested", "Đề xuất đóng: C-0001 · DMA 44.1 + 44.3 + 44.4"),
                                   ("event_retracted", "Lần 1 đã rút lại: C-0001 · DMA 44.1 + 44.3 + 44.4")]
    assert notes(db, field_user) == []
    assert "Lần 1 đã rút lại" in history(db, a["alert_id"])


def test_retract_when_nobody_works_only_suggests_close(db, operator):
    run(db, ev("E1"))
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="RETRACTED", status="RETRACTED"))
    assert kinds(db) == ["close_suggested"]


def test_retract_latest_falls_back_to_previous_occurrence(db, operator):
    run(db, ev("E1", excess_m3h=2.0, started_at_est=t("2026-12-03 01:00")))
    run(db, ev("E2", excess_m3h=6.0))
    run(db, ev("E2", 2, change_reason="RETRACTED", status="RETRACTED"))
    a = alerts(db)[0]
    assert a["latest_excess_m3h"] == 2.0 and a["leak_started_at"] == t("2026-12-03 01:00")
    assert not a["flag_close_suggested"] and a["event_count"] == 2


def test_unretracted_keeps_occurrence_when_alert_open(db, operator, field_user, team):
    run(db, ev("E1"))
    run(db, ev("E1", 2, change_reason="RETRACTED", status="RETRACTED"))
    assign(db, alerts(db)[0]["alert_id"], team)
    clear_notes(db)
    run(db, ev("E1", 3, change_reason="UNRETRACTED"))
    [a] = alerts(db)
    assert event(db, "E1")["seq_no"] == 1 and a["event_count"] == 1 and not a["flag_close_suggested"]
    assert kinds(db, operator) == kinds(db, field_user) == ["leak_resumed"]


def test_unretracted_after_close_opens_new_alert(db, operator):
    run(db, ev("E1"))
    run(db, ev("E1", 2, change_reason="RETRACTED", status="RETRACTED"))
    old = alerts(db)[0]
    close(db, old["alert_id"])
    clear_notes(db)
    run(db, ev("E1", 3, change_reason="UNRETRACTED"))
    a1, a2 = alerts(db)
    assert a1["state"] == "closed" and a1["event_count"] == 0
    assert history(db, a1["alert_id"])[-1] == "Lần 1 chuyển sang C-0002"
    assert event(db, "E1")["alert_id"] == a2["alert_id"] and kinds(db) == ["new_alert"]


# ---------------------------------------------------------------- nhãn


def test_close_suggested_then_resumed(db, operator):
    run(db, ev("E1"))
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="CLOSE_SUGGESTED", status="CLOSE_SUGGESTED"))
    assert alerts(db)[0]["flag_close_suggested"] and kinds(db) == ["close_suggested"]
    clear_notes(db)
    run(db, ev("E1", 3, change_reason="RESUMED"))
    a = alerts(db)[0]
    assert not a["flag_close_suggested"] and not a["flag_not_reduced"] and notes(db) == []


def test_resumed_after_field_repair_is_not_reduced(db, operator, field_user, team):
    run(db, ev("E1"))
    aid = alerts(db)[0]["alert_id"]
    assign(db, aid, team, state="reported")
    report_fixed(db, aid, team, field_user)
    run(db, ev("E1", 2, change_reason="CLOSE_SUGGESTED", status="CLOSE_SUGGESTED"))
    clear_notes(db)
    run(db, ev("E1", 3, change_reason="RESUMED"))
    a = alerts(db)[0]
    assert a["flag_not_reduced"] and a["state"] == "reported"
    assert kinds(db, operator) == ["not_reduced_after_repair"] and kinds(db, field_user) == []


def test_not_reduced_after_repair_and_cleared_by_close_suggested(db, operator, team):
    run(db, ev("E1"))
    assign(db, alerts(db)[0]["alert_id"], team, state="reported")
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="NOT_REDUCED_AFTER_REPAIR"))
    a = alerts(db)[0]
    assert a["flag_not_reduced"] and a["state"] == "reported" and kinds(db) == ["not_reduced_after_repair"]
    run(db, ev("E1", 3, change_reason="CLOSE_SUGGESTED", status="CLOSE_SUGGESTED"))
    assert not alerts(db)[0]["flag_not_reduced"]


def test_urgent(db, operator, field_user, team):
    run(db, ev("E1"))
    assign(db, alerts(db)[0]["alert_id"], team)
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="URGENT", urgent=True))
    assert alerts(db)[0]["flag_urgent"]
    assert kinds(db, operator) == kinds(db, field_user) == ["urgent"]
    clear_notes(db)
    run(db, ev("E1", 3, change_reason="UPDATE", urgent=True))
    assert notes(db) == []
    run(db, ev("E1", 4, change_reason="ENDED", status="ENDED", urgent=True))
    assert not alerts(db)[0]["flag_urgent"]


def test_new_already_urgent(db, operator):
    run(db, ev("E1", urgent=True))
    assert kinds(db) == ["new_alert", "urgent"]


@pytest.mark.parametrize("reason", ["MERGED", "METHOD_CHANGE", "LATE_DATA", "UPDATE"])
def test_silent_reasons(db, operator, reason):
    run(db, ev("E1"))
    clear_notes(db)
    run(db, ev("E1", 2, change_reason=reason, note="x"))
    assert notes(db) == [] and len(alerts(db)) == 1 and event(db, "E1")["note"] == "x"


def test_ended_marks_occurrence(db, operator):
    run(db, ev("E1"))
    clear_notes(db)
    run(db, ev("E1", 2, change_reason="ENDED", status="ENDED", ended_at=t("2026-12-20 05:00")))
    a = alerts(db)[0]
    assert a["state"] == "unassigned" and a["flag_close_suggested"] and kinds(db) == ["close_suggested"]
    assert "Lần 1 đã kết thúc" in history(db, a["alert_id"])


# ---------------------------------------------------------------- mốc seq, đọc bù


def test_failed_run_skipped_and_train_moves_mark(db):
    ai_run(db, status="FAILED")
    assert gom_company(COMPANY_ID) == 0 and seq_of(db) == 0
    r = ai_run(db, kind="TRAIN")
    ai_run(db, status="FAILED")
    assert gom_company(COMPANY_ID) == 0 and seq_of(db) == r["seq"]
    assert run(db, ev("E1"), status="PARTIAL", kind="RECOMPUTE") == 1


def test_versions_in_one_run_apply_in_order(db, operator):
    run(db, ev("E1"), ev("E1", 2, change_reason="CLOSE_SUGGESTED", status="CLOSE_SUGGESTED"))
    assert event(db, "E1")["version"] == 2 and alerts(db)[0]["flag_close_suggested"]


def test_repeat_is_a_noop(db, operator):
    run(db, ev("E1"))
    before = (alerts(db), notes(db), event(db, "E1"))
    assert gom_company(COMPANY_ID) == 0
    db.execute("UPDATE app.companies SET ai_read_seq = 0")  # đọc lại từ đầu cũng không áp hai lần
    assert gom_company(COMPANY_ID) == 0
    assert (alerts(db), notes(db), event(db, "E1")) == before


def test_first_read_of_long_history_notifies_final_state_once(db, operator, operator2):
    ai_run(db, [ev("A1", dma_id=DMA_442, detected_at=t("2026-12-05 12:05"), changed_at=t("2026-12-05 12:05"))])
    for i in range(2, 41):
        reason, status = ("CLOSE_SUGGESTED", "CLOSE_SUGGESTED") if i % 5 == 0 else (
            ("RESUMED", "ONGOING") if i % 5 == 1 else ("UPDATE", "ONGOING"))
        ai_run(db, [ev("A1", i, dma_id=DMA_442, change_reason=reason, status=status,
                       changed_at=t("2026-12-05 12:05") + timedelta(hours=i))])
    ai_run(db, [ev("A1", 41, dma_id=DMA_442, change_reason="ENDED", status="ENDED", changed_at=t("2026-12-13 05:05"))])
    ai_run(db, [ev("B1", dma_id=DMA_34, changed_at=t("2026-12-15 05:10"))])
    r = ai_run(db)
    assert gom_company(COMPANY_ID) == 42 and seq_of(db) == r["seq"]
    # Mỗi người: hai cảnh báo mới, một đề xuất đóng; không có thông báo cho từng phiên bản cũ.
    for u in (operator, operator2):
        assert kinds(db, u) == ["close_suggested", "new_alert", "new_alert"]
    a1, a2 = alerts(db)
    assert a1["dma_id"] == DMA_442 and a1["alerted_at"] == t("2026-12-05 12:05") and a1["flag_close_suggested"]
    first = db.execute("SELECT at FROM app.history WHERE entity_id = %s ORDER BY at LIMIT 1", (str(a1["alert_id"]),)).fetchone()
    assert first["at"] == t("2026-12-05 12:05")  # lịch sử theo giờ AI đổi


RETRACT = {"change_reason": "RETRACTED", "status": "RETRACTED", "retracted_at": t("2026-12-16 05:00")}
RETYPE = {"change_reason": "TYPE_TO_EXPLAINED", "kind": "EXPLAINED", "status": "ENDED"}


@pytest.mark.parametrize("last", [RETRACT, RETYPE], ids=["retracted", "explained"])
def test_catch_up_never_attached_event_gone_at_the_end_opens_nothing(db, operator, last):
    ai_run(db, [ev("E1")])
    ai_run(db, [ev("E1", 2, change_reason="UPDATE")])
    assert run(db, ev("E1", 3, **last)) == 3
    e = event(db, "E1")
    assert alerts(db) == [] and notes(db) == []
    assert (e["version"], e["alert_id"], e["seq_no"]) == (3, None, None)
    # Sau đó AI khôi phục: lúc này mới vào cảnh báo.
    run(db, ev("E1", 4, change_reason="UNRETRACTED" if last is RETRACT else "TYPE_TO_LEAK"))
    [a] = alerts(db)
    assert event(db, "E1")["alert_id"] == a["alert_id"] and a["event_count"] == 1


def test_catch_up_gone_event_does_not_join_open_alert(db, operator):
    run(db, ev("E1"))
    clear_notes(db)
    ai_run(db, [ev("E2")])
    run(db, ev("E2", 2, **RETRACT))
    [a] = alerts(db)
    assert a["event_count"] == 1 and not a["flag_new_event"] and event(db, "E2")["alert_id"] is None
    assert notes(db) == []


def test_catch_up_attached_event_retracted_stays_in_alert(db, operator):
    run(db, ev("E1"))
    ai_run(db, [ev("E1", 2, change_reason="UPDATE")])
    run(db, ev("E1", 3, **RETRACT))
    [a] = alerts(db)
    assert event(db, "E1")["alert_id"] == a["alert_id"] and a["state"] == "unassigned" and a["flag_close_suggested"]


def test_catch_up_ended_event_still_opens(db, operator):
    ai_run(db, [ev("E1")])
    run(db, ev("E1", 2, change_reason="ENDED", status="ENDED", ended_at=t("2026-12-16 05:00")))
    [a] = alerts(db)
    assert event(db, "E1")["alert_id"] == a["alert_id"] and a["flag_close_suggested"]


def test_batch_that_ends_where_it_started_stays_silent(db, operator):
    run(db, ev("E1"))
    clear_notes(db)
    ai_run(db, [ev("E1", 2, change_reason="CLOSE_SUGGESTED", status="CLOSE_SUGGESTED")])
    ai_run(db, [ev("E1", 3, change_reason="RESUMED")])
    gom_company(COMPANY_ID)
    assert notes(db) == [] and not alerts(db)[0]["flag_close_suggested"]


def test_error_midway_rolls_back_everything(db, operator, monkeypatch):
    ai_run(db, [ev("E1")])
    ai_run(db, [ev("E2", dma_id=DMA_442)])
    real = gom._Batch.apply

    def boom(self, v):
        if v["event_code"] == "E2":
            raise RuntimeError("đứt giữa chừng")
        return real(self, v)

    monkeypatch.setattr(gom._Batch, "apply", boom)
    with pytest.raises(RuntimeError):
        gom_company(COMPANY_ID)
    assert alerts(db) == [] and event(db, "E1") is None and notes(db) == [] and seq_of(db) == 0
    monkeypatch.undo()
    assert gom_company(COMPANY_ID) == 2 and len(alerts(db)) == 2


def test_concurrent_callers_apply_once(db, operator):
    for i in range(5):
        ai_run(db, [ev(f"E{i}")])
    out, errs = [], []

    def work():
        try:
            out.append(gom_company(COMPANY_ID))
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=work) for _ in range(4)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert not errs and sorted(out) == [0, 0, 0, 5]
    assert len(alerts(db)) == 1 and alerts(db)[0]["event_count"] == 5 and kinds(db) == ["new_alert"]


def test_no_deadlock_with_user_holding_the_alert(db, operator):
    """Người dùng giữ khoá cảnh báo rồi ghi lịch sử (khoá ngoại tới companies) trong lúc gom đang chờ cảnh báo đó."""
    run(db, ev("E1"))
    aid = alerts(db)[0]["alert_id"]
    ai_run(db, [ev("E1", 2, change_reason="URGENT", urgent=True)])
    errs = []

    def work():
        try:
            gom_company(COMPANY_ID)
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    with transaction() as conn:
        conn.execute("SELECT 1 FROM app.alerts WHERE alert_id = %s FOR UPDATE", (aid,))
        th = threading.Thread(target=work)
        th.start()
        th.join(1.5)
        assert th.is_alive()  # gom đang chờ
        conn.execute("SET LOCAL lock_timeout = '3s'")
        add_history(conn, company_id=COMPANY_ID, entity_type="alert", entity_id=aid, action="x", text="Đổi ưu tiên: Cao")
    th.join(10)
    assert not errs and alerts(db)[0]["flag_urgent"]


def test_companies_are_separate(db, operator):
    other = factories.make_company(db)
    op_x = factories.make_user(db, email="x@test.local", company_id=other["company_id"])
    ai_run(db, [ev("E1", dma_id=other["dma_id"])], company_id=other["company_id"])
    assert gom_company(COMPANY_ID) == 0 and alerts(db) == []
    assert gom_company(other["company_id"]) == 1
    assert len(alerts(db, other["company_id"])) == 1 and seq_of(db) == 0
    assert kinds(db, op_x) == ["new_alert"] and notes(db, operator) == []


def test_unknown_zone_is_copied_without_alert(db, operator):
    other = factories.make_company(db)
    assert run(db, ev("E1", dma_id=other["dma_id"])) == 1
    assert alerts(db) == [] and event(db, "E1")["alert_id"] is None and notes(db) == []
    assert seq_of(db) > 0


def test_pushes_alert_changed(db, operator):
    with psycopg.connect(get_settings().db_conninfo, autocommit=True) as listener:
        listener.execute(f"LISTEN {CHANNEL}")
        run(db, ev("E1"))
        got = [n.payload for n in listener.notifies(timeout=3, stop_after=2)]
    assert any('"alert_changed"' in x for x in got) and any('"notification"' in x for x in got)
