"""Cảnh báo: chi tiết, giao, ưu tiên, kết luận, đóng (API.md mục 4)."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from tests.catalog import COMPANY_ID, DMA_34, DMA_44_GOP, DMA_442
from tests.factories import VN, ev, insert_alert, login, make_company, make_team, make_user, t

API = "/v1/leakdetect"


def _day(n: int) -> str:
    return (datetime.now(VN).date() + timedelta(days=n)).isoformat()


def _call(c, a, action, body=None, status=200):
    path = f"{API}/alerts/{a['alert_id'] if isinstance(a, dict) else a}/{action}"
    r = c.request("PATCH" if action == "priority" else "POST", path, json=body or {})
    assert r.status_code == status, r.text
    return r.json()


def _err(c, a, action, body, status, code):
    d = _call(c, a, action, body, status)
    assert d["detail"] == code and d["message"]


def _get(c, a, status=200):
    r = c.get(f"{API}/alerts/{a['alert_id']}")
    assert r.status_code == status, r.text
    return r.json()


def _notes(db, user):
    return [r["kind"] for r in db.execute(
        "SELECT kind FROM app.notifications WHERE user_id = %s ORDER BY created_at, notification_id", (user["user_id"],))]


def _texts(d):
    return [h["text"] for h in d["history"]]


def _report(db, a, user, result="fixed", **kw):
    return db.execute(
        """INSERT INTO app.field_reports (company_id, alert_id, team_id, result, submitted_by, ended_at)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
        (COMPANY_ID, a["alert_id"], user["team_id"], result, user["user_id"], kw.get("ended_at")),
    ).fetchone()


# ---------------------------------------------------------------- danh sách


def test_list_order_and_filters(db, op_client, team):
    tid = team["team_id"]
    con = insert_alert(db, DMA_34, state="concluded", team_id=tid)
    asg = insert_alert(db, DMA_442, state="assigned", team_id=tid, due_date=datetime.now(VN).date() - timedelta(days=1))
    una = insert_alert(db, DMA_44_GOP)
    old = insert_alert(db, DMA_44_GOP, state="closed", closed={"reason": "REPAIRED"})

    def ids(f):
        return [x["alert_id"] for x in op_client.get(f"{API}/alerts", params={"filter": f}).json()]

    s = {k: str(v["alert_id"]) for k, v in dict(con=con, asg=asg, una=una, old=old).items()}
    assert ids("all") == [s["una"], s["asg"], s["con"], s["old"]]
    assert ids("open") == [s["una"], s["asg"], s["con"]]
    assert ids("overdue") == [s["asg"]]
    assert ids("closed") == [s["old"]]
    db.execute("UPDATE app.alerts SET state = 'reported' WHERE alert_id = %s", (asg["alert_id"],))
    assert ids("all")[0] == s["asg"]


def test_list_urgent_first_within_group(db, op_client):
    insert_alert(db, DMA_34, alerted_at=t("2026-12-20 05:00"))
    u = insert_alert(db, DMA_442, events=[ev("E-U", urgent=True)], alerted_at=t("2026-12-10 05:00"))
    assert op_client.get(f"{API}/alerts").json()[0]["alert_id"] == str(u["alert_id"])


def test_ended_event_shows_lost_only(db, op_client):
    a = insert_alert(db, events=[ev("E-1", status="ENDED", ended_at=t("2026-12-18 05:00"), excess_m3h=-0.7, lost_m3=120)])
    s = op_client.get(f"{API}/alerts").json()[0]
    assert s["latest_excess_m3h"] is None and s["latest_lost_m3"] == 120
    # Có lần mới đang diễn ra thì lấy theo lần mới
    db.execute("DELETE FROM app.events")
    db.execute("DELETE FROM app.alerts")
    insert_alert(db, events=[ev("E-1", status="ENDED"), ev("E-2", excess_m3h=6.4, lost_m3=50)])
    s = op_client.get(f"{API}/alerts").json()[0]
    assert s["latest_excess_m3h"] == 6.4 and s["latest_lost_m3"] == 50 and a


# ---------------------------------------------------------------- chi tiết


def test_detail_shape(db, op_client, operator, field_user):
    db.execute("INSERT INTO ai.method (company_id, method_version, is_current, rules) VALUES (%s, 'v1', true, %s)",
               (COMPANY_ID, Jsonb([{"code": "NIGHT_COUNT", "name_vi": "Đếm đêm vượt", "description_vi": "…"}])))
    a = insert_alert(db, events=[
        ev("E-1", status="ENDED", started_at_est=t("2026-12-05 01:00"), ended_at=t("2026-12-10 01:00")),
        ev("E-2", detected_by=["NIGHT_COUNT", "LA"], trend="RISING")], state="reported", team_id=field_user["team_id"])
    _report(db, a, field_user)
    db.execute(
        """INSERT INTO app.op_logs (company_id, op_type, start_at, end_at, dma_ids, recorded_by) VALUES
           (%(c)s, 'valve', '2026-12-06 08:00', '2026-12-06 10:00', %(d)s, %(u)s),
           (%(c)s, 'valve', '2026-12-01 08:00', '2026-12-05 01:00', %(d)s, %(u)s),
           (%(c)s, 'valve', '2026-12-06 08:00', '2026-12-06 10:00', %(o)s, %(u)s)""",
        {"c": COMPANY_ID, "d": [DMA_44_GOP], "o": [DMA_34], "u": operator["user_id"]})
    d = _get(op_client, a)
    assert [e["seq_no"] for e in d["events"]] == [1, 2]
    assert d["events"][1]["detected_by"] == [{"code": "NIGHT_COUNT", "name": "Đếm đêm vượt"}, {"code": "LA", "name": "LA"}]
    assert d["events"][1]["trend"] == "RISING" and d["events"][1]["lost_m3"] == 333.0
    assert [(m["meter_code"], m["sign"]) for m in d["meters"]] == [("70101", 1), ("70201", -1)]
    assert len(d["op_logs"]) == 1 and d["op_logs"][0]["dmas"][0]["dma_id"] == str(DMA_44_GOP)
    r = d["field_reports"][0]
    assert r["submitted_by"] == "Phạm Quốc Bảo" and r["team_name"] == "Đội dò rò 1"
    assert r["photos"] == [] and r["locked"] is False
    assert d["conclusion"] is None and d["closure"] is None and d["updated_at"]


def test_detail_visibility(db, op_client, field_client, field_client2, team, client):
    a = insert_alert(db, state="assigned", team_id=team["team_id"])
    assert client.get(f"{API}/alerts/{a['alert_id']}").status_code == 401
    _get(field_client, a)
    assert _get(field_client2, a, 404)["detail"] == "alert_not_found"
    _get(op_client, {"alert_id": uuid4()}, 404)
    una = insert_alert(db, DMA_34)
    _get(field_client, una, 404)
    done = insert_alert(db, DMA_442, state="closed", team_id=team["team_id"], closed={"reason": "REPAIRED"})
    _get(field_client, done, 404)
    _get(op_client, done)


def test_other_company_is_404(db, app, op_client, team):
    from fastapi.testclient import TestClient

    c2 = make_company(db)
    boss = login(TestClient(app), make_user(db, company_id=c2["company_id"]))
    a = insert_alert(db)
    _get(boss, a, 404)
    assert boss.get(f"{API}/alerts").json() == []
    _err(boss, a, "assign", {"team_id": str(team["team_id"]), "due_date": _day(1)}, 404, "alert_not_found")
    _err(boss, a, "priority", {"priority": "high"}, 404, "alert_not_found")
    _err(boss, a, "conclusion", {"code": "legit_demand"}, 404, "alert_not_found")
    _err(boss, a, "close", {"reason": "REPAIRED", "confirm_ai_open": True}, 404, "alert_not_found")
    # Đội của công ty khác
    t2 = make_team(db, company_id=c2["company_id"])
    _err(op_client, a, "assign", {"team_id": str(t2["team_id"]), "due_date": _day(1)}, 404, "team_not_found")


def test_commands_need_operator(db, field_client, client, team):
    a = insert_alert(db, state="assigned", team_id=team["team_id"])
    for action, body in (("assign", {"team_id": str(team["team_id"]), "due_date": _day(1)}),
                         ("priority", {"priority": "high"}), ("conclusion", {"code": "legit_demand"}),
                         ("close", {"reason": "REPAIRED"})):
        _err(field_client, a, action, body, 403, "forbidden")
        _err(client, a, action, body, 401, "not_authenticated")


# ---------------------------------------------------------------- giao


def test_assign_new(db, op_client, team, field_user, field_user2):
    a = insert_alert(db)
    db.execute("UPDATE app.alerts SET flag_new_event = true, flag_not_reduced = true, overdue_notified_at = now()")
    d = _call(op_client, a, "assign", {"team_id": str(team["team_id"]), "due_date": _day(2)})
    assert (d["state"], d["team_name"], d["due_date"]) == ("assigned", "Đội dò rò 1", _day(2))
    assert not {"new_event", "not_reduced_after_repair"} & set(d["flags"])
    row = db.execute("SELECT * FROM app.alerts").fetchone()
    assert row["overdue_notified_at"] is None and row["assigned_at"] and row["assigned_by"]
    assert _notes(db, field_user) == ["assigned"] and _notes(db, field_user2) == []
    h = d["history"][-1]
    assert h["text"].startswith("Giao Đội dò rò 1, hạn ") and h["by"] == "Nguyễn Văn An" and h["system"] is False


def test_assign_extend_same_team(db, op_client, team, field_user):
    a = insert_alert(db, state="assigned", team_id=team["team_id"], due_date=datetime.now(VN).date() - timedelta(days=2))
    db.execute("UPDATE app.alerts SET overdue_notified_at = now()")
    d = _call(op_client, a, "assign", {"team_id": str(team["team_id"]), "due_date": _day(4)})
    assert d["state"] == "assigned" and "overdue" not in d["flags"] and _texts(d)[-1].startswith("Đổi hạn ")
    assert _notes(db, field_user) == ["due_changed"]
    assert db.execute("SELECT overdue_notified_at AS x FROM app.alerts").fetchone()["x"] is None


def test_assign_same_team_same_due_is_quiet(db, op_client, team, field_user):
    a = insert_alert(db, state="assigned", team_id=team["team_id"], due_date=datetime.now(VN).date() + timedelta(days=2))
    db.execute("UPDATE app.alerts SET flag_new_event = true")
    d = _call(op_client, a, "assign", {"team_id": str(team["team_id"]), "due_date": _day(2)})
    assert d["history"] == [] and "new_event" not in d["flags"] and _notes(db, field_user) == []


def test_assign_to_other_team(db, op_client, team, team2, field_user, field_user2):
    a = insert_alert(db, state="assigned", team_id=team["team_id"])
    d = _call(op_client, a, "assign", {"team_id": str(team2["team_id"]), "due_date": _day(1)})
    assert d["state"] == "assigned" and d["team_name"] == "Đội dò rò 2"
    assert _notes(db, field_user) == ["task_cancelled"] and _notes(db, field_user2) == ["assigned"]


@pytest.mark.parametrize("state", ["reported", "concluded"])
@pytest.mark.parametrize("same", [True, False])
def test_reassign_after_report(db, op_client, team, team2, field_user, field_user2, state, same):
    a = insert_alert(db, state=state, team_id=team["team_id"])
    r = _report(db, a, field_user, "leak_not_fixed")
    to, who, other = (team, field_user, field_user2) if same else (team2, field_user2, field_user)
    d = _call(op_client, a, "assign", {"team_id": str(to["team_id"]), "due_date": _day(1)})
    assert d["state"] == "assigned" and d["conclusion"] is None and _texts(d)[-1].startswith("Giao lại ")
    assert _notes(db, who) == ["reassigned"] and _notes(db, other) == []
    assert db.execute("SELECT locked_at FROM app.field_reports WHERE report_id = %s", (r["report_id"],)).fetchone()["locked_at"]
    assert db.execute("SELECT conclusion, concluded_at FROM app.v_ai_closures").fetchone() == {
        "conclusion": None, "concluded_at": None}


def test_assign_errors(db, op_client, team):
    a = insert_alert(db)
    tid = str(team["team_id"])
    _err(op_client, a, "assign", {"team_id": tid, "due_date": _day(-1)}, 422, "due_date_past")
    _err(op_client, a, "assign", {"team_id": str(uuid4()), "due_date": _day(1)}, 404, "team_not_found")
    _err(op_client, a, "assign", {"team_id": tid}, 422, "invalid_input")
    db.execute("UPDATE app.teams SET deleted_at = now()")
    _err(op_client, a, "assign", {"team_id": tid, "due_date": _day(1)}, 404, "team_not_found")
    assert _get(op_client, a)["state"] == "unassigned"


def test_assign_today_is_ok(db, op_client, team):
    _call(op_client, insert_alert(db), "assign", {"team_id": str(team["team_id"]), "due_date": _day(0)})


# ---------------------------------------------------------------- hai người cùng sửa


@pytest.mark.parametrize("action,body", [
    ("assign", {}), ("priority", {"priority": "high"}), ("conclusion", {"code": "confirmed_leak"}),
    ("close", {"reason": "REPAIRED", "confirm_ai_open": True})])
def test_optimistic_lock(db, op_client, team, action, body):
    a = insert_alert(db, state="reported", team_id=team["team_id"])
    if action == "assign":
        body = {"team_id": str(team["team_id"]), "due_date": _day(1)}
    seen = _get(op_client, a)["updated_at"]
    now = _call(op_client, a, "priority", {"priority": "medium", "updated_at": seen})["updated_at"]
    assert now != seen
    _err(op_client, a, action, {**body, "updated_at": seen}, 409, "alert_updated")
    d = _get(op_client, a)
    assert d["state"] == "reported" and d["priority"] == "medium" and len(d["history"]) == 1
    _call(op_client, a, action, {**body, "updated_at": now})


# ---------------------------------------------------------------- ưu tiên


def test_priority(db, op_client, operator, operator2, team, field_user):
    a = insert_alert(db, state="assigned", team_id=team["team_id"])
    d = _call(op_client, a, "priority", {"priority": "high"})
    assert d["priority"] == "high" and _texts(d) == ["Đổi ưu tiên: Cao"]
    assert _notes(db, operator2) == ["priority_high"] and _notes(db, operator) == [] and _notes(db, field_user) == []
    _call(op_client, a, "priority", {"priority": "high"})  # không đổi: không ghi thêm
    d = _call(op_client, a, "priority", {"priority": "normal"})
    assert len(d["history"]) == 2 and _notes(db, operator2) == ["priority_high"]
    _err(op_client, a, "priority", {"priority": "x"}, 422, "invalid_input")


# ---------------------------------------------------------------- kết luận


def test_conclusion(db, op_client, field_user):
    a = insert_alert(db, state="reported", team_id=field_user["team_id"])
    _report(db, a, field_user)
    d = _call(op_client, a, "conclusion", {"code": "confirmed_leak", "note": " Chờ giảm "})
    assert d["state"] == "concluded" and d["field_reports"][0]["locked"] is True
    c = d["conclusion"]
    assert (c["code"], c["note"], c["saved_by"]) == ("confirmed_leak", "Chờ giảm", "Nguyễn Văn An") and c["saved_at"]
    d = _call(op_client, a, "conclusion", {"code": "legit_demand", "note": ""})  # lưu lại
    assert d["conclusion"]["code"] == "legit_demand" and _texts(d) == ["Kết luận: Xác nhận rò rỉ", "Kết luận: Nhu cầu hợp lệ"]


def test_conclusion_needs_report(db, op_client, team):
    a = insert_alert(db)
    _err(op_client, a, "conclusion", {"code": "confirmed_leak"}, 409, "invalid_state")
    b = insert_alert(db, DMA_34, state="assigned", team_id=team["team_id"])
    _err(op_client, b, "conclusion", {"code": "confirmed_leak"}, 409, "invalid_state")


# ---------------------------------------------------------------- đóng


@pytest.mark.parametrize("state", ["unassigned", "assigned", "reported", "concluded"])
def test_close_at_every_step(db, op_client, field_user, state):
    a = insert_alert(db, state=state, team_id=None if state == "unassigned" else field_user["team_id"],
                     events=[ev("E-1", status="CLOSE_SUGGESTED", urgent=True)])
    db.execute("UPDATE app.alerts SET flag_new_event = true, flag_not_reduced = true")
    if state in ("reported", "concluded"):
        _report(db, a, field_user)
    d = _call(op_client, a, "close", {"reason": "REPAIRED", "note": "xong"})
    assert d["state"] == "closed" and d["flags"] == [] and _texts(d) == ["Đóng cảnh báo: Đã sửa xong"]
    assert d["closure"] == {"reason": "REPAIRED", "note": "xong", "closed_at": d["closed_at"],
                            "closed_by": "Nguyễn Văn An", "closed_while_ai_open": False}
    assert _notes(db, field_user) == (["task_cancelled"] if state == "assigned" else [])
    assert all(r["locked"] for r in d["field_reports"])
    v = db.execute("SELECT * FROM app.v_ai_closures").fetchone()
    assert v["close_reason"] == "REPAIRED" and v["event_codes"] == ["E-1"] and v["closed_at"]
    row = db.execute("SELECT * FROM app.alerts").fetchone()
    assert not any(row[f"flag_{k}"] for k in ("urgent", "new_event", "not_reduced", "close_suggested"))


def test_close_while_ai_open(db, op_client):
    a = insert_alert(db)
    _err(op_client, a, "close", {"reason": "NO_LEAK_FOUND", "note": ""}, 409, "ai_still_open")
    assert _get(op_client, a)["state"] == "unassigned"
    d = _call(op_client, a, "close", {"reason": "NO_LEAK_FOUND", "note": "", "confirm_ai_open": True})
    assert d["closure"]["closed_while_ai_open"] is True
    assert db.execute("SELECT closed_while_ai_open AS x FROM app.v_ai_closures").fetchone()["x"] is True


@pytest.mark.parametrize("events", [
    [dict(status="ENDED")], [dict(status="RETRACTED")], [dict(kind="EXPLAINED", status="ONGOING")]])
def test_close_without_confirm_when_no_open_leak(db, op_client, events):
    a = insert_alert(db, events=[ev(f"E-{i}", **e) for i, e in enumerate(events)])
    assert _call(op_client, a, "close", {"reason": "METER_ERROR"})["closure"]["closed_while_ai_open"] is False


def test_closed_alert_is_final(db, op_client, team):
    a = insert_alert(db, state="closed", closed={"reason": "REPAIRED"})
    _err(op_client, a, "assign", {"team_id": str(team["team_id"]), "due_date": _day(1)}, 409, "alert_closed")
    _err(op_client, a, "priority", {"priority": "high"}, 409, "alert_closed")
    _err(op_client, a, "conclusion", {"code": "legit_demand"}, 409, "alert_closed")
    _err(op_client, a, "close", {"reason": "REPAIRED"}, 409, "alert_closed")


def test_close_bad_reason(db, op_client):
    _err(op_client, insert_alert(db), "close", {"reason": "KHAC"}, 422, "invalid_input")


def test_commands_push_alert_changed(db, op_client, monkeypatch):
    import app.api.routes.alerts as mod

    seen = []
    monkeypatch.setattr(mod, "publish_alert_changed", lambda conn, cid, aid: seen.append(aid))
    a = insert_alert(db)
    _call(op_client, a, "priority", {"priority": "medium"})
    _call(op_client, a, "close", {"reason": "REPAIRED", "confirm_ai_open": True})
    assert seen == [a["alert_id"]] * 2
