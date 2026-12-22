"""Việc nền 1: lấy số đo eKMap.

eKMap thay bằng hàm giả CHỈ trong test này (không gọi mạng); mã chạy thật luôn gọi eKMap thật.
"""

from datetime import datetime, timedelta

import pytest

from app.db.seed_hanoi import COMPANY_ID
from app.integrations import ekmap
from app.jobs import ingest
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
    until = ingest.run_company(_company(db), now=NOW)
    rows = _rows(db, "81087")
    assert [(r["measured_at"], r["flow_fwd"], r["pressure"]) for r in rows] == [
        (t("2026-12-17 01:00"), 5.0, 2.0)] + [(a, 6.0, 2.5) for a in gap]
    # Mốc gửi AI: đầu khung 15 phút của điểm mới nhất (02:00), khung đó đã kết thúc.
    assert until == t("2026-12-17 02:00")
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
    # Chưa có điểm nào: lùi INGEST_BACKFILL_DAYS (7 ngày).
    assert first["Flow 2"] == NOW - timedelta(days=7)


def test_old_last_point_starts_at_ekmap_limit_and_is_chunked(db, fake):
    add_points(db, "81087", "flow_fwd", [(NOW - timedelta(days=90), 5.0)])
    ingest.run_company(_company(db), now=NOW)
    calls = [(s, e) for dev, key, s, e in fake.calls if dev == DEV_81087 and key == "Flow 1"]
    assert calls[0][0] == NOW - timedelta(days=ingest.EKMAP_KEEP_DAYS)
    assert calls[-1][1] == NOW
    assert all(e - s <= timedelta(hours=72) for s, e in calls)
    assert all(a[1] == b[0] for a, b in zip(calls, calls[1:], strict=False))


def test_nothing_new_returns_none(db, fake):
    add_points(db, "81087", "flow_fwd", [(t("2026-12-17 01:00"), 5.0)])
    fake.data = {(DEV_81087, "Flow 1"): [(t("2026-12-17 01:00"), 5.0)]}
    assert ingest.run_company(_company(db), now=NOW) is None
    assert _company(db)["readings_until"] is None


def test_one_parameter_failing_does_not_stop_others(db, fake):
    fake.fail = {(DEV_81087, "Flow 1")}
    fake.data = {(DEV_81087, "Pressure 1"): [(t("2026-12-20 09:00"), 2.5)]}
    assert ingest.run_company(_company(db), now=NOW) == t("2026-12-20 09:00")
    assert [(r["flow_fwd"], r["pressure"]) for r in _rows(db, "81087")] == [(None, 2.5)]


def test_does_not_overwrite_existing_values(db, fake):
    add_points(db, "81087", "flow_fwd", [(t("2026-12-20 09:00"), 5.0)])
    fake.data = {(DEV_81087, "Flow 1"): [(t("2026-12-20 09:00"), 99.0)]}
    ingest.run_company(_company(db), now=NOW)
    assert _rows(db, "81087")[0]["flow_fwd"] == 5.0


def test_missing_key_skips_company(db, fake, monkeypatch):
    monkeypatch.delenv("EKMAP_KEY_HANOI")
    assert ingest.run_company(_company(db), now=NOW) is None
    assert fake.calls == []


def test_data_until_waits_for_frame_end():
    last = datetime(2026, 12, 17, 0, 56, 40, tzinfo=VN)
    assert ingest.data_until_of(last, datetime(2026, 12, 17, 1, 5, tzinfo=VN)) == datetime(2026, 12, 17, 0, 45, tzinfo=VN)
    assert ingest.data_until_of(last, datetime(2026, 12, 17, 0, 58, tzinfo=VN)) == datetime(2026, 12, 17, 0, 30, tzinfo=VN)


def test_ekmap_time_parsing():
    assert ekmap.parse_time("2026-12-17T00:56:40.000Z", True) == datetime(2026, 12, 17, 0, 56, 40, tzinfo=VN)
    assert ekmap.fmt_time(datetime(2026, 12, 17, 0, 56, 40, tzinfo=VN), True) == "2026-12-17T00:56:40.000Z"
    assert ekmap.fmt_time(datetime(2026, 12, 17, 7, 0, tzinfo=VN), False) == "2026-12-17T00:00:00.000Z"
