"""Nước vào, ra, còn lại của một DMA: GET /dmas/{dma_id}/balance (màn Bản đồ, khung DMA)."""

from datetime import timedelta
from uuid import uuid4

from tests.catalog import COMPANY_ID, DMA_34, DMA_44_GOP, DMA_442
from tests.factories import add_points, t

API = "/v1/leakdetect"


def _fill(db, code: str, day: str, q: float, frames=range(96), parameter: str = "flow_fwd"):
    start = t(f"{day} 00:00")
    add_points(db, code, parameter, [(start + timedelta(minutes=15 * i + 4), q) for i in frames])


def _until(db, at: str):
    db.execute("UPDATE app.companies SET readings_until = %s WHERE company_id = %s", (t(at), COMPANY_ID))


def _get(c, dma_id, start: str, end: str):
    return c.get(f"{API}/dmas/{dma_id}/balance", params={"from": t(start).isoformat(), "to": t(end).isoformat()})


def test_balance_access(client, op_client):
    assert _get(client, DMA_34, "2026-12-10 00:00", "2026-12-12 00:00").status_code == 401


def test_balance_unknown_dma_and_bad_range(op_client):
    r = _get(op_client, uuid4(), "2026-12-10 00:00", "2026-12-12 00:00")
    assert (r.status_code, r.json()["detail"]) == (404, "dma_not_found")
    assert _get(op_client, DMA_34, "2026-12-12 00:00", "2026-12-10 00:00").status_code == 422


def test_balance_every_frame(op_client, db):
    _fill(db, "70101", "2026-12-10", 30)
    _fill(db, "70201", "2026-12-10", 12)
    _fill(db, "70201", "2026-12-10", 1, range(4, 8), parameter="flow_rev")  # lưu lượng = thuận − nghịch
    _until(db, "2026-12-10 23:49")
    b = _get(op_client, DMA_44_GOP, "2026-12-10 00:05", "2026-12-10 03:00").json()
    assert b["from"][:16] == "2026-12-10T00:00"
    assert [(m["meter_code"], m["sign"]) for m in b["meters"]] == [("70101", 1), ("70201", -1)]
    assert b["in"] == [30] * 12
    assert b["out"] == b["flows"][1] == [12] * 4 + [11] * 4 + [12] * 4
    assert b["net"] == [18] * 4 + [19] * 4 + [18] * 4
    assert (b["avg_in"], b["avg_out"], b["avg_net"]) == (30, 11.67, 18.33)


def test_balance_long_range_stays_15_minutes(op_client, db):
    _until(db, "2026-12-12 23:49")
    b = _get(op_client, DMA_44_GOP, "2026-10-14 00:00", "2026-12-13 00:00").json()  # 60 ngày
    assert len(b["net"]) == len(b["flows"][0]) == 60 * 96
    assert b["avg_net"] is None


def test_balance_missing_meter_leaves_frame_empty(op_client, db):
    _fill(db, "70101", "2026-12-10", 30, range(8))
    _fill(db, "70201", "2026-12-10", 10, range(4))
    _until(db, "2026-12-10 01:49")
    b = _get(op_client, DMA_44_GOP, "2026-12-10 00:00", "2026-12-10 03:00").json()  # dài quá số cuối 1 giờ
    assert b["net"] == [20] * 4 + [None] * 8
    assert b["in"] == [30] * 4 + [None] * 8
    assert b["flows"][0] == [30] * 8 + [None] * 4  # vẫn biết đồng hồ nào thiếu
    assert (b["avg_in"], b["avg_out"], b["avg_net"]) == (30, 10, 20)


def test_balance_one_inlet(op_client, db):
    _fill(db, "70201", "2026-12-10", 8)
    _until(db, "2026-12-10 23:49")
    b = _get(op_client, DMA_442, "2026-12-10 00:00", "2026-12-11 00:00").json()
    assert (b["in"], b["out"], b["net"]) == ([8] * 96, [None] * 96, [8] * 96)
    assert (b["avg_in"], b["avg_out"], b["avg_net"]) == (8, None, 8)


def test_balance_follows_meter_validity(op_client, db):
    # DMA có đồng hồ vào từ 12:00 ngày 9; đồng hồ ra gắn từ 00:00 ngày 10.
    db.execute("UPDATE app.meters SET valid_from = %s WHERE dma_id = %s AND meter_code = '70101'",
               (t("2026-12-09 12:00"), DMA_44_GOP))
    db.execute("UPDATE app.meters SET valid_from = %s WHERE dma_id = %s AND meter_code = '70201'",
               (t("2026-12-10 00:00"), DMA_44_GOP))
    for day in ("2026-12-09", "2026-12-10"):
        _fill(db, "70101", day, 30)
        _fill(db, "70201", day, 10)
    _until(db, "2026-12-10 23:49")
    b = _get(op_client, DMA_44_GOP, "2026-12-01 00:00", "2026-12-11 00:00").json()
    assert b["from"][:16] == "2026-12-09T12:00"
    assert b["out"] == [None] * 48 + [10] * 96
    assert b["net"] == [30] * 48 + [20] * 96


def test_balance_without_readings(op_client, db):
    b = _get(op_client, DMA_34, "2026-12-10 00:00", "2026-12-12 00:00").json()
    assert b["net"] == [] and b["avg_net"] is None
