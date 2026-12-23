"""GET /periods: đọc nguyên ai.period_summary theo ngày VN."""

import psycopg
import pytest

from app.db.seed_hanoi import COMPANY_ID

URL = "/v1/leakdetect/periods"
D442 = "87869270-acc5-4b05-9c97-2d2d8ac784d5"
MERGED = "3e548d9a-feb3-46d7-9f5f-dce650fa816d"


def _add(db, start, end, *, name="Ban đêm", meter="70201", dma=None, **kw):
    row = {"company_id": COMPANY_ID, "meter_code": meter, "dma_id": dma, "quantity": "flow", "period": "NIGHT",
           "period_name": name, "period_start": start, "period_end": end, "normal": 7.7, "lower": -0.5, "upper": 10.8,
           "value": 11.1, "deviation_pct": 44.3, "anomaly_minutes": 195, "status": "HIGH", "note": None} | kw
    db.execute(f"INSERT INTO ai.period_summary ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",
               list(row.values()))


def test_day_includes_period_over_midnight(db, op_client):
    _add(db, "2026-12-15 22:00+07", "2026-12-16 01:00+07", name="Khuya")
    _add(db, "2026-12-16 01:00+07", "2026-12-16 05:00+07")
    _add(db, "2026-12-16 22:00+07", "2026-12-17 01:00+07", name="Khuya", value=None, status="INSUFFICIENT")
    _add(db, "2026-12-17 01:00+07", "2026-12-17 05:00+07")
    _add(db, "2026-12-16 01:00+07", "2026-12-16 05:00+07", meter="70101")
    got = op_client.get(URL, params={"meter_code": "70201", "date": "2026-12-16"}).json()
    assert [r["period_name"] for r in got] == ["Khuya", "Ban đêm", "Khuya"]
    night = got[1]
    assert (night["value"], night["deviation_pct"], night["anomaly_minutes"], night["status"]) == (11.1, 44.3, 195, "HIGH")
    assert night["lower"] == 0.0 and got[2]["value"] is None


def test_dma_target(db, op_client):
    """DMA một đồng hồ đọc theo meter_code; DMA gộp đọc theo dma_id và giữ mức dưới âm."""
    _add(db, "2026-12-16 01:00+07", "2026-12-16 05:00+07")
    _add(db, "2026-12-16 01:00+07", "2026-12-16 05:00+07", meter=None, dma=MERGED, value=20.0)
    one = op_client.get(URL, params={"dma_id": D442, "date": "2026-12-16"}).json()
    two = op_client.get(URL, params={"dma_id": MERGED, "date": "2026-12-16"}).json()
    assert [r["value"] for r in one] == [11.1]
    assert [(r["value"], r["lower"]) for r in two] == [(20.0, -0.5)]


def test_empty_and_errors(op_client, monkeypatch):
    assert op_client.get(URL, params={"meter_code": "70201", "date": "2026-12-16"}).json() == []
    assert op_client.get(URL, params={"date": "2026-12-16"}).status_code == 422
    assert op_client.get(URL, params={"meter_code": "khong-co", "date": "2026-12-16"}).status_code == 404

    def missing(*_):
        raise psycopg.errors.UndefinedTable("ai.period_summary")

    monkeypatch.setattr("app.api.routes.periods.fetch_all", missing)
    r = op_client.get(URL, params={"meter_code": "70201", "date": "2026-12-16"})
    assert r.status_code == 200 and r.json() == []


def test_pressure_is_separate_and_meter_only(db, op_client):
    """Một khung có hai dòng (lưu lượng, áp lực): mỗi lần đọc chỉ ra một; vùng không có áp lực."""
    _add(db, "2026-12-16 01:00+07", "2026-12-16 05:00+07")
    _add(db, "2026-12-16 01:00+07", "2026-12-16 05:00+07", quantity="pressure", value=21.4, status="NORMAL")
    q = {"meter_code": "70201", "date": "2026-12-16"}
    assert [r["value"] for r in op_client.get(URL, params=q).json()] == [11.1]
    assert [r["value"] for r in op_client.get(URL, params=q | {"quantity": "pressure"}).json()] == [21.4]
    dma = {"dma_id": D442, "quantity": "pressure"}
    assert op_client.get(URL, params=dma | {"date": "2026-12-16"}).status_code == 422
    r = op_client.get("/v1/leakdetect/series", params=dma | {
        "grain": "15m", "from": "2026-12-16T00:00:00+07:00", "to": "2026-12-17T00:00:00+07:00"})
    assert r.status_code == 422


@pytest.mark.parametrize("bad", ["16/12/2026", ""])
def test_bad_date(op_client, bad):
    assert op_client.get(URL, params={"meter_code": "70201", "date": bad}).status_code == 422
