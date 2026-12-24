"""Việc nền 1: lấy số đo eKMap.

eKMap thay bằng hàm giả CHỈ trong test này (không gọi mạng); mã chạy thật luôn gọi eKMap thật.
"""

import logging
from datetime import datetime, timedelta

import httpx
import pytest

from app.db.seed_hanoi import COMPANY_ID
from app.integrations import ekmap
from app.jobs import ai_sync, ingest
from tests.factories import VN, add_points, t

DEV_81087 = "6780a316ebce5bfc3baa0d1d"
NOW = datetime(2026, 12, 20, 10, 7, tzinfo=VN)


class FakeEkmap:
    """eKMap giả: data[(device_id, parameter_key)] = [(thời điểm, giá trị)]; ghi lại mọi lời gọi."""

    def __init__(self, data=None, fail=()):
        self.data = data or {}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, client, *, device_id, parameter_key, start, end, **_):
        self.calls.append((device_id, parameter_key, start, end))
        if (device_id, parameter_key) in self.fail:
            raise ekmap.EkmapError("eKMap trả mã 500")
        return [(a, v) for a, v in self.data.get((device_id, parameter_key), []) if start <= a <= end]


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("EKMAP_KEY_HANOI", "khoa-thu")
    f = FakeEkmap()
    ingest._empty.clear()
    monkeypatch.setattr(ekmap, "history", f)
    return f


def _company(db):
    return db.execute("SELECT * FROM app.companies WHERE company_id = %s", (COMPANY_ID,)).fetchone()


def _rows(db, code):
    return db.execute(
        """SELECT measured_at, flow_fwd, flow_rev, pressure FROM app.bulk_meter_scada
           WHERE company_id = %s AND meter_code = %s ORDER BY measured_at""",
        (COMPANY_ID, code),
    ).fetchall()


def test_fills_gap_from_last_point(db, fake):
    # Đồng hồ ngừng gửi lúc 01:00 17/12, nay gửi lại: lấy cả đoạn thiếu, không chỉ điểm mới nhất.
    add_points(db, "81087", "flow_fwd", [(t("2026-12-17 01:00"), 5.0)])
    add_points(db, "81087", "pressure", [(t("2026-12-17 01:00"), 2.0)])
    gap = [t("2026-12-17 01:00") + timedelta(minutes=15 * k) for k in range(1, 5)]
    fake.data = {
        (DEV_81087, "Flow 1"): [(t("2026-12-17 01:00"), 5.0)] + [(a, 6.0) for a in gap],
        (DEV_81087, "Pressure 1"): [(a, 2.5) for a in gap],
    }
    assert ingest.run_company(_company(db), now=NOW) is True
    rows = _rows(db, "81087")
    assert [(r["measured_at"], r["flow_fwd"], r["pressure"]) for r in rows] == [
        (t("2026-12-17 01:00"), 5.0, 2.0)] + [(a, 6.0, 2.5) for a in gap]
    assert _company(db)["readings_until"] == t("2026-12-17 02:00")
    m = db.execute("SELECT DISTINCT last_reading_at FROM app.meters WHERE meter_code = '81087'").fetchall()
    assert [x["last_reading_at"] for x in m] == [t("2026-12-17 02:00")]


def test_asks_each_parameter_from_its_own_last_point(db, fake):
    add_points(db, "81087", "flow_fwd", [(t("2026-12-19 10:00"), 5.0)])
    add_points(db, "81087", "pressure", [(t("2026-12-18 10:00"), 2.0)])
    ingest.run_company(_company(db), now=NOW)
    first = {}
    for dev, key, start, _ in fake.calls:
        if dev == DEV_81087:
            first.setdefault(key, start)
    assert first["Flow 1"] == t("2026-12-19 10:00")
    assert first["Pressure 1"] == t("2026-12-18 10:00")
    assert first["Flow 2"] == NOW - timedelta(days=365)  # chưa có điểm nào: hỏi từ đầu


def test_empty_channel_is_searched_from_the_start_only_once(db, fake):
    """eKMap không có số nào: vòng đầu hỏi cả năm, các vòng sau chỉ hỏi 7 ngày gần nhất."""
    ingest.run_company(_company(db), now=NOW)
    fake.calls.clear()
    ingest.run_company(_company(db), now=NOW)
    assert min(s for dev, _, s, _ in fake.calls if dev == DEV_81087) == NOW - timedelta(days=7)


def test_new_meter_gets_everything_ekmap_has(db, fake):
    old = t("2026-03-01 08:00")
    fake.data = {(DEV_81087, "Flow 1"): [(old, 1.0), (t("2026-12-19 08:00"), 2.0)]}
    ingest.run_company(_company(db), now=NOW)
    assert [(r["measured_at"], r["flow_fwd"]) for r in _rows(db, "81087")] == [(old, 1.0), (t("2026-12-19 08:00"), 2.0)]


def test_channel_with_another_name(db, fake):
    """70401 gửi lưu lượng ở "Foward Flow", "Reverse Flow" thay vì "Flow 1", "Flow 2"."""
    at = t("2026-12-17 00:51")
    fake.data = {(DEV_81087, "Foward Flow"): [(at, 5.76)], (DEV_81087, "Reverse Flow"): [(at, 0.0)]}
    ingest.run_company(_company(db), now=NOW)
    assert [(r["measured_at"], r["flow_fwd"], r["flow_rev"]) for r in _rows(db, "81087")] == [(at, 5.76, 0.0)]


def test_history_asks_again_when_ekmap_cuts_the_answer(monkeypatch):
    """eKMap cắt ở MAX_ROWS dòng mà không báo: phải hỏi lại từng nửa khoảng cho đủ."""
    monkeypatch.setattr(ekmap, "MAX_ROWS", 10)
    pts = [t("2026-12-01 00:00") + timedelta(minutes=15 * k) for k in range(96)]

    def answer(request):
        a, b = (ekmap.parse_time(request.url.params[k], True) for k in ("from_time", "to_time"))
        rows = [{"time": ekmap.fmt_time(x, True), "value": 1.0} for x in pts if a <= x <= b]
        return httpx.Response(200, json=rows[:10])

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        got = ekmap.history(client, base_url="http://ekmap", project_id="p", api_key="k", device_id="d", parameter_key="Flow 1",
                            start=pts[0], end=pts[-1], time_is_local=True)
    assert sorted({x for x, _ in got}) == pts


def test_old_last_point_starts_at_gap_limit_and_is_chunked(db, fake):
    add_points(db, "81087", "flow_fwd", [(NOW - timedelta(days=90), 5.0)])
    ingest.run_company(_company(db), now=NOW)
    calls = [(s, e) for dev, key, s, e in fake.calls if dev == DEV_81087 and key == "Flow 1"]
    assert calls[0][0] == NOW - timedelta(days=ingest.GAP_DAYS)
    assert calls[-1][1] == NOW
    assert len(calls) > 1 and all(e - s <= timedelta(days=31) for s, e in calls)  # eKMap từ chối khoảng quá 31 ngày
    assert all(a[1] == b[0] for a, b in zip(calls, calls[1:], strict=False))


def test_marks_follow_readings_in_db(db, fake, caplog):
    """Số bị xoá: lấy bù lại đủ, mốc trở về; eKMap không còn số thì mốc ở đúng chỗ số đang có."""
    caplog.set_level(logging.INFO)
    pts = [(t("2026-12-15 23:56") + timedelta(minutes=15 * k), 5.0) for k in range(9)]
    fake.data = {(DEV_81087, "Flow 1"): pts}
    add_points(db, "81087", "flow_fwd", pts[:1])
    db.execute("UPDATE app.companies SET readings_until = %s", (pts[-1][0],))
    ingest.run_company(_company(db), now=NOW)
    assert [r["measured_at"] for r in _rows(db, "81087")] == [a for a, _ in pts]
    assert _company(db)["readings_until"] == pts[-1][0]
    assert "chỉ còn tới 15/12 23:56 (trước đây tới 16/12 01:56), lấy bù từ eKMap" in caplog.text
    assert "81087: số trong DB tới 15/12 23:56, lấy thêm 8 điểm từ eKMap, nay tới 16/12 01:56" in caplog.text
    assert "khoa-thu" not in caplog.text

    db.execute("DELETE FROM app.bulk_meter_scada WHERE measured_at > %s", (pts[2][0],))
    fake.data = {}
    ingest.run_company(_company(db), now=NOW)
    assert _company(db)["readings_until"] == pts[2][0]
    m = db.execute("SELECT DISTINCT last_reading_at FROM app.meters WHERE meter_code = '81087'").fetchall()
    assert [x["last_reading_at"] for x in m] == [pts[2][0]]


def test_failed_meter_is_asked_again_once(db, fake, monkeypatch, caplog):
    """eKMap lỗi thoáng qua ở một đồng hồ: gọi lại trong cùng vòng, sau khi lấy xong các đồng hồ khác."""
    fake.data = {(DEV_81087, "Flow 1"): [(t("2026-12-20 09:00"), 5.0)]}
    broken = {(DEV_81087, "Flow 1")}

    def flaky(client, **kw):
        k = (kw["device_id"], kw["parameter_key"])
        if k in broken:
            broken.discard(k)
            raise ekmap.EkmapError("eKMap không trả lời (ReadTimeout)")
        return fake(client, **kw)

    monkeypatch.setattr(ekmap, "history", flaky)
    assert ingest.run_all() == set()
    assert [r["flow_fwd"] for r in _rows(db, "81087")] == [5.0]
    assert "chưa lấy đủ số của 81087, gọi lại một lần" in caplog.text and "vẫn lỗi" not in caplog.text


def test_nothing_new(db, fake):
    add_points(db, "81087", "flow_fwd", [(t("2026-12-17 01:00"), 5.0)])
    fake.data = {(DEV_81087, "Flow 1"): [(t("2026-12-17 01:00"), 5.0)]}
    assert ingest.run_company(_company(db), now=NOW) is True
    assert _company(db)["readings_until"] == t("2026-12-17 01:00")


def test_one_parameter_failing_does_not_stop_others(db, fake, caplog):
    fake.fail = {(DEV_81087, "Flow 1")}
    fake.data = {(DEV_81087, "Pressure 1"): [(t("2026-12-20 09:00"), 2.5)]}
    assert ingest.run_company(_company(db), now=NOW) is False  # lấy chưa đủ
    assert [k for d, k, *_ in fake.calls if d == DEV_81087].count("Flow 1") == 2 and "đã gọi lại vẫn lỗi" in caplog.text
    assert ingest.run_all() == {COMPANY_ID}
    assert _company(db)["readings_until"] == t("2026-12-20 09:00")
    assert [(r["flow_fwd"], r["pressure"]) for r in _rows(db, "81087")] == [(None, 2.5)]


def test_does_not_overwrite_existing_values(db, fake):
    add_points(db, "81087", "flow_fwd", [(t("2026-12-20 09:00"), 5.0)])
    fake.data = {(DEV_81087, "Flow 1"): [(t("2026-12-20 09:00"), 99.0)]}
    ingest.run_company(_company(db), now=NOW)
    assert _rows(db, "81087")[0]["flow_fwd"] == 5.0


def test_missing_key_skips_company(db, fake, monkeypatch):
    monkeypatch.delenv("EKMAP_KEY_HANOI")
    assert ingest.run_company(_company(db), now=NOW) is False
    assert fake.calls == []


def test_data_until_waits_for_frame_end():
    last = datetime(2026, 12, 17, 0, 56, 40, tzinfo=VN)
    assert ai_sync.data_until_of(last, datetime(2026, 12, 17, 1, 5, tzinfo=VN)) == datetime(2026, 12, 17, 0, 45, tzinfo=VN)
    assert ai_sync.data_until_of(last, datetime(2026, 12, 17, 0, 58, tzinfo=VN)) == datetime(2026, 12, 17, 0, 30, tzinfo=VN)


def test_ekmap_time_parsing():
    assert ekmap.parse_time("2026-12-17T00:56:40.000Z", True) == datetime(2026, 12, 17, 0, 56, 40, tzinfo=VN)
    assert ekmap.fmt_time(datetime(2026, 12, 17, 0, 56, 40, tzinfo=VN), True) == "2026-12-17T00:56:40.000Z"
    assert ekmap.fmt_time(datetime(2026, 12, 17, 7, 0, tzinfo=VN), False) == "2026-12-17T00:00:00.000Z"
