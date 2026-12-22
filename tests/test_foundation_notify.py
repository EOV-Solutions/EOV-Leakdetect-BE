"""Nền: thông báo, kênh đẩy tin (pg_notify → broker → SSE), lịch sử. (Trưởng nhóm)"""

import asyncio
import json

import psycopg
import pytest

from app.api.stream import format_sse
from app.core.config import get_settings
from app.db.pool import transaction
from app.services.broker import Broker
from app.services.history import add_history, list_history
from app.services.notify import CHANNEL, notify
from tests import factories


def test_notify_recipients(db, company_id, operator, operator2, field_user, field_user2, team):
    with transaction() as conn:
        got = notify(conn, company_id=company_id, kind="leak_event_n", text="Nghi rò rỉ lần 2: DMA 44.1",
                     operators=True, team_id=team["team_id"], exclude_user_id=operator["user_id"])
    assert set(got) == {operator2["user_id"], field_user["user_id"]}
    n = db.execute("SELECT * FROM app.notifications WHERE user_id = %s", (field_user["user_id"],)).fetchone()
    assert n["kind"] == "leak_event_n" and n["read_at"] is None


def test_notify_skips_inactive_and_other_company(db, company_id, operator):
    factories.make_user(db, email="khoa@test.local", role="operator", active=False)
    other = factories.make_company(db)
    factories.make_user(db, email="ngoai@test.local", role="operator", company_id=other["company_id"])
    with transaction() as conn:
        got = notify(conn, company_id=company_id, kind="new_alert", text="Cảnh báo mới: DMA 44.1", operators=True)
    assert got == [operator["user_id"]]


def test_notify_rejects_unknown_kind(company_id):
    with pytest.raises(ValueError), transaction() as conn:
        notify(conn, company_id=company_id, kind="khong_co", text="x", operators=True)


def test_notify_publishes_on_commit_only(company_id, operator):
    s = get_settings()
    with psycopg.connect(s.db_conninfo, autocommit=True) as listener:
        listener.execute(f"LISTEN {CHANNEL}")
        with pytest.raises(RuntimeError), transaction() as conn:  # rollback: không phát
            notify(conn, company_id=company_id, kind="new_alert", text="A", operators=True)
            raise RuntimeError
        with transaction() as conn:
            notify(conn, company_id=company_id, kind="new_alert", text="B", operators=True)
        got = [json.loads(n.payload) for n in listener.notifies(timeout=1.0, stop_after=1)]
    assert len(got) == 1
    assert got[0]["type"] == "notification" and got[0]["user_id"] == str(operator["user_id"])
    assert got[0]["notification"]["text"] == "B"


def test_broker_routes_by_user_and_company():
    b = Broker()

    async def scenario():
        me = b.subscribe("u1", "c1")
        other_user = b.subscribe("u2", "c1")
        other_company = b.subscribe("u3", "c2")
        b.dispatch({"type": "notification", "company_id": "c1", "user_id": "u1", "notification": {"text": "x"}})
        b.dispatch({"type": "alert_changed", "company_id": "c1", "alert_id": "a1"})
        await asyncio.sleep(0.01)
        return [s.queue.qsize() for s in (me, other_user, other_company)]

    assert asyncio.run(scenario()) == [2, 1, 0]


def test_sse_format():
    s = format_sse({"type": "notification", "notification": {"text": "Cảnh báo mới"}})
    assert s.startswith("event: notification\ndata: ") and "Cảnh báo mới" in s and s.endswith("\n\n")
    assert format_sse({"type": "alert_changed", "alert_id": "a"}) == 'event: alert_changed\ndata: {"alert_id": "a"}\n\n'


def test_stream_requires_login(client):
    assert client.get("/v1/leakdetect/stream").status_code == 401


def test_history_roundtrip(company_id, operator):
    with transaction() as conn:
        add_history(conn, company_id=company_id, entity_type="alert", entity_id="a1", action="assigned",
                    text="Giao Đội dò rò 1, hạn 20/12", actor_user_id=operator["user_id"])
        add_history(conn, company_id=company_id, entity_type="alert", entity_id="a1", action="event_attached",
                    text="Nghi rò rỉ lần 2")
        rows = list_history(conn, company_id, "alert", "a1")
    assert [(r["text"], r["system"], r["by"]) for r in rows] == [
        ("Giao Đội dò rò 1, hạn 20/12", False, "Nguyễn Văn An"),
        ("Nghi rò rỉ lần 2", True, None),
    ]


def test_notification_text():
    from datetime import date

    from app.services.notify import notification_text

    assert notification_text("leak_event_n", "C-0007", "DMA 44.1", n=2) == "Nghi rò rỉ lần 2: C-0007 · DMA 44.1"
    assert notification_text("assigned", "C-0007", "DMA 44.1", due=date(2026, 12, 20)) == "Được giao: C-0007 · DMA 44.1, hạn 20/12"
