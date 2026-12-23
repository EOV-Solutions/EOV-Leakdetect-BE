"""Nền: schema app, danh mục Hà Nội, 4 bản xem cho AI, quyền ai_reader. (Trưởng nhóm)

Cột 4 bản xem phải khớp hợp đồng mục 3 + tra-loi-doi-ai-ma-dinh-danh.md mục 3.
"""

from datetime import timedelta

import pytest

from tests.catalog import COMPANY_ID, DMA_34, DMA_44_GOP, DMA_442
from tests.factories import add_points, ev, insert_alert, t

VIEW_COLUMNS = {
    "v_ai_readings": ["company_id", "meter_code", "measured_at", "flow_m3h", "flow_rev_m3h", "pressure",
                      "vol_fwd_m3", "vol_rev_m3", "received_at"],
    "v_ai_meter_dma": ["company_id", "meter_code", "dma_id", "dma_name", "sign", "valid_from",
                       "valid_to", "monitored", "meter_name"],
    "v_ai_op_logs": ["company_id", "op_log_id", "version", "dma_id", "dma_name", "meter_code", "meter_codes", "op_type",
                     "start_at", "end_at", "recorded_at", "cancelled", "cancel_reason", "cancelled_at"],
    "v_ai_closures": ["company_id", "alert_id", "dma_id", "event_codes", "inspected", "leak_found", "repaired_at",
                      "cause", "conclusion", "concluded_at", "closed_at", "close_reason", "closed_while_ai_open",
                      "updated_at"],
}


APP_TABLES = {"companies", "users", "teams", "dmas", "meters", "bulk_meter_scada", "alerts", "events",
              "field_reports", "op_logs", "notifications", "history", "schema_migrations"}


def test_app_schema_has_exactly_twelve_tables(db):
    rows = db.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'app'").fetchall()
    assert {r["tablename"] for r in rows} == APP_TABLES


@pytest.mark.parametrize("view", VIEW_COLUMNS)
def test_view_columns_match_contract(db, view):
    cols = [r["column_name"] for r in db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema='app' AND table_name=%s ORDER BY ordinal_position",
        (view,)).fetchall()]
    assert cols == VIEW_COLUMNS[view]


def test_view_types(db):
    rows = {(r["table_name"], r["column_name"]): r["data_type"] for r in db.execute(
        """SELECT table_name, column_name, data_type FROM information_schema.columns
           WHERE table_schema='app' AND table_name LIKE 'v_ai_%'""").fetchall()}
    assert rows[("v_ai_readings", "company_id")] == "uuid"
    assert rows[("v_ai_readings", "measured_at")] == "timestamp with time zone"
    assert rows[("v_ai_readings", "flow_m3h")] == "double precision"
    assert rows[("v_ai_meter_dma", "dma_id")] == "uuid"
    assert rows[("v_ai_meter_dma", "sign")] == "smallint"
    assert rows[("v_ai_op_logs", "op_log_id")] == "uuid"
    assert rows[("v_ai_closures", "event_codes")] == "ARRAY"


def test_ai_reader_can_only_select_four_views(db):
    for v in VIEW_COLUMNS:
        assert db.execute("SELECT has_table_privilege('ai_reader', %s, 'SELECT') ok", (f"app.{v}",)).fetchone()["ok"]
        assert not db.execute("SELECT has_table_privilege('ai_reader', %s, 'INSERT') ok", (f"app.{v}",)).fetchone()["ok"]
    for tbl in ("app.alerts", "app.users", "app.bulk_meter_scada", "app.op_logs", "app.companies"):
        assert not db.execute("SELECT has_table_privilege('ai_reader', %s, 'SELECT') ok", (tbl,)).fetchone()["ok"]


def test_seed_zones_with_geometry(db):
    dmas = {r["dma_id"]: r for r in db.execute("SELECT * FROM app.dmas").fetchall()}
    assert {k: v["name"] for k, v in dmas.items()} == {
        DMA_34: "34-DMA1", DMA_442: "DMA 44.2", DMA_44_GOP: "DMA 44.1 + 44.3 + 44.4"}
    assert dmas[DMA_34]["boundary"]["type"] == "Polygon"
    assert dmas[DMA_442]["boundary"]["type"] == "Polygon"
    gop = dmas[DMA_44_GOP]["boundary"]
    assert gop["type"] == "MultiPolygon" and len(gop["coordinates"]) == 3
    lon, lat = gop["coordinates"][0][0][0]
    assert 105 < lon < 106 and 21 < lat < 22  # WGS84 [kinh độ, vĩ độ]
    rows = db.execute("SELECT * FROM app.meters").fetchall()
    assert len(rows) == 4  # 70201 hai dòng: vào 44.2, ra vùng gộp
    meters = {r["meter_code"]: r for r in rows}
    assert set(meters) == {"81087", "70101", "70201"}
    assert {r["ekmap_device_id"] for r in rows if r["meter_code"] == "70201"} == {"6780a31febce5bfc3baa0f85"}
    assert all(m["location"]["type"] == "Point" for m in meters.values())
    assert meters["70201"]["location"]["coordinates"] == [105.79407626, 21.13346957]  # GIS ghi nhầm 70401
    rows = db.execute("SELECT meter_code, dma_id, sign, valid_from FROM app.v_ai_meter_dma").fetchall()
    start = t("2026-10-01 00:00")
    assert {(r["meter_code"], r["dma_id"], r["sign"], r["valid_from"]) for r in rows} == {
        ("81087", DMA_34, 1, start), ("70201", DMA_442, 1, start),
        ("70101", DMA_44_GOP, 1, start), ("70201", DMA_44_GOP, -1, start),
    }
    assert all(r["company_id"] == COMPANY_ID for r in db.execute("SELECT company_id FROM app.v_ai_meter_dma").fetchall())


def test_seed_hanoi_five_dmas_and_rerunnable(db):
    """Danh mục thật của Hà Nội: 5 DMA, 8 dòng gắn; chạy lại không nhân đôi."""
    from app.db import seed_hanoi as sh

    db.execute("DELETE FROM app.meters")
    db.execute("DELETE FROM app.dmas")
    for _ in range(2):
        with db.transaction():
            sh.seed(db)
    dmas = db.execute("SELECT dma_id, name, boundary FROM app.dmas ORDER BY name").fetchall()
    assert [d["name"] for d in dmas] == ["34-DMA1", "DMA 44.1", "DMA 44.2", "DMA 44.3", "DMA 44.4"]
    assert all(d["boundary"]["type"] == "Polygon" for d in dmas)
    rows = db.execute("SELECT meter_code, dma_id, sign, valid_from, ekmap_device_id, location FROM app.meters").fetchall()
    start, split = t("2026-10-01 00:00"), t("2026-12-01 09:00")
    assert len(rows) == 8 and all(r["ekmap_device_id"] and r["location"] for r in rows)
    assert {(r["meter_code"], r["dma_id"], r["sign"], r["valid_from"]) for r in rows} == {
        ("81087", sh.DMA_34, 1, start), ("70101", sh.DMA_441, 1, start), ("70201", sh.DMA_441, -1, start),
        ("70301", sh.DMA_441, -1, start), ("70401", sh.DMA_441, -1, start), ("70201", sh.DMA_442, 1, start),
        ("70301", sh.DMA_443, 1, split), ("70401", sh.DMA_444, 1, split)}


def test_geometry_type_checked(db):
    with pytest.raises(Exception):
        db.execute("UPDATE app.dmas SET boundary = '{\"type\": \"Point\", \"coordinates\": [1, 2]}' WHERE dma_id = %s", (DMA_34,))


def test_one_open_alert_per_dma_enforced(db):
    insert_alert(db)
    with pytest.raises(Exception):
        insert_alert(db)


def test_meters_one_open_row_per_pair(db):
    with pytest.raises(Exception):
        db.execute("""INSERT INTO app.meters (company_id, meter_code, name, dma_id, sign, valid_from)
                      VALUES (%s,'70101','Tổng cấp Kim Nỗ',%s,1,now())""", (COMPANY_ID, DMA_44_GOP))


def test_meters_closed_row_allows_new_row(db):
    db.execute("""UPDATE app.meters SET valid_to = '2026-12-01' WHERE meter_code = '70201' AND dma_id = %s""", (DMA_44_GOP,))
    db.execute("""INSERT INTO app.meters (company_id, meter_code, name, dma_id, sign, valid_from)
                  VALUES (%s,'70201','Thôn Thọ Đa - Bắc',%s,1,'2026-12-01')""", (COMPANY_ID, DMA_44_GOP))
    rows = db.execute("SELECT sign, valid_to FROM app.v_ai_meter_dma WHERE meter_code='70201' AND dma_id=%s ORDER BY valid_from",
                      (DMA_44_GOP,)).fetchall()
    assert [(r["sign"], r["valid_to"]) for r in rows] == [(-1, t("2026-12-01 00:00")), (1, None)]


# ---------------------------------------------------------------- v_ai_readings


def _readings(db, meter="70101"):
    return db.execute(
        "SELECT * FROM app.v_ai_readings WHERE meter_code = %s ORDER BY measured_at, received_at", (meter,)).fetchall()


def test_readings_frame_average_and_as_of_rows(db):
    r1, r2 = t("2026-12-15 14:07"), t("2026-12-15 14:12")
    add_points(db, "70101", "flow_fwd", [(t("2026-12-15 14:01:40"), 10.0), (t("2026-12-15 14:06:40"), 20.0)], r1)
    add_points(db, "70101", "pressure", [(t("2026-12-15 14:03:00"), 25.0)], r1)
    add_points(db, "70101", "flow_fwd", [(t("2026-12-15 14:11:40"), 30.0)], r2)
    add_points(db, "70101", "flow_fwd", [(t("2026-12-15 14:15:00"), 40.0)], r2)  # khung sau
    rows = _readings(db)
    assert [(r["measured_at"], r["received_at"], r["flow_m3h"], r["pressure"]) for r in rows] == [
        (t("2026-12-15 14:00"), r1, 15.0, 25.0),
        (t("2026-12-15 14:00"), r2, 20.0, 25.0),
        (t("2026-12-15 14:15"), r2, 40.0, None),
    ]
    assert all(r["flow_rev_m3h"] is None and r["vol_fwd_m3"] is None for r in rows)


def test_readings_no_points_no_row_and_zero_is_kept(db):
    add_points(db, "70201", "flow_fwd", [(t("2026-12-15 01:00"), 0.0)])
    rows = _readings(db, "70201")
    assert len(rows) == 1 and rows[0]["flow_m3h"] == 0.0
    assert _readings(db, "81087") == []


def test_readings_only_monitored_meters(db):
    add_points(db, "81087", "flow_fwd", [(t("2026-12-15 01:00"), 5.0)])
    db.execute("UPDATE app.meters SET monitored = false WHERE meter_code = '81087'")
    assert _readings(db, "81087") == []


def test_readings_frame_boundary_and_timezone(db):
    """Khung theo giờ VN: 00:14:59 thuộc khung 00:00, 00:15:00 thuộc khung 00:15."""
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 00:14:59"), 1.0), (t("2026-12-16 00:15:00"), 2.0)])
    frames = [r["measured_at"] for r in _readings(db)]
    assert frames == [t("2026-12-16 00:00"), t("2026-12-16 00:15")]
    assert frames[0].utcoffset() == timedelta(hours=7)


def test_raw_points_one_row_per_time_fill_empty_columns_only(db):
    r1, r2, r3 = t("2026-12-16 01:05"), t("2026-12-16 01:10"), t("2026-12-16 01:20")
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 01:00"), 1.0)], r1)
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 01:00"), 9.0)], r2)  # đã có: không ghi đè, không đổi received_at
    row = db.execute("SELECT * FROM app.bulk_meter_scada WHERE meter_code='70101'").fetchone()
    assert (row["flow_fwd"], row["pressure"], row["received_at"]) == (1.0, None, r1)
    add_points(db, "70101", "pressure", [(t("2026-12-16 01:00"), 22.0)], r3)  # cột trống: điền, đổi received_at
    rows = db.execute("SELECT * FROM app.bulk_meter_scada WHERE meter_code='70101'").fetchall()
    assert len(rows) == 1 and (rows[0]["flow_fwd"], rows[0]["pressure"], rows[0]["received_at"]) == (1.0, 22.0, r3)


def test_raw_point_needs_a_value_and_no_nan(db):
    with pytest.raises(Exception):
        db.execute("INSERT INTO app.bulk_meter_scada (company_id, meter_code, measured_at) VALUES (%s,'70101',now())",
                   (COMPANY_ID,))
    with pytest.raises(Exception):
        db.execute("INSERT INTO app.bulk_meter_scada (company_id, meter_code, measured_at, flow_fwd) VALUES (%s,'70101',now(),'NaN')",
                   (COMPANY_ID,))


# ---------------------------------------------------------------- v_ai_op_logs


def _op_log(db, user_id, dmas, meters=(), start="2026-12-14 08:00", end="2026-12-14 12:00"):
    return db.execute(
        """INSERT INTO app.op_logs (company_id, op_type, start_at, end_at, dma_ids, meter_codes, recorded_by)
           VALUES (%s,'valve',%s,%s,%s,%s,%s) RETURNING op_log_id""",
        (COMPANY_ID, t(start), t(end), list(dmas), list(meters), user_id)).fetchone()["op_log_id"]


def test_op_logs_view_one_row_per_dma_current_version(db, operator):
    oid = _op_log(db, operator["user_id"], [DMA_44_GOP, DMA_442], meters=["70101"])
    rows = db.execute("SELECT * FROM app.v_ai_op_logs WHERE op_log_id=%s ORDER BY dma_name", (oid,)).fetchall()
    assert [(r["version"], r["dma_name"], r["meter_code"], r["meter_codes"]) for r in rows] == [
        (1, "DMA 44.1 + 44.3 + 44.4", "70101", ["70101"]),
        (1, "DMA 44.2", "70101", ["70101"]),
    ]
    # sửa = ghi đè dòng + tăng version
    db.execute("""UPDATE app.op_logs SET version = version + 1, dma_ids = %s, meter_codes = %s, end_at = %s
                  WHERE op_log_id = %s""", ([DMA_44_GOP], ["70101", "70201"], t("2026-12-14 15:00"), oid))
    db.execute("UPDATE app.op_logs SET cancelled=true, cancel_reason='Nhập nhầm', cancelled_at=now() WHERE op_log_id=%s", (oid,))
    rows = db.execute("SELECT * FROM app.v_ai_op_logs WHERE op_log_id=%s", (oid,)).fetchall()
    assert [(r["version"], r["dma_name"], r["meter_code"], r["meter_codes"], r["end_at"]) for r in rows] == [
        (2, "DMA 44.1 + 44.3 + 44.4", None, ["70101", "70201"], t("2026-12-14 15:00"))]
    assert rows[0]["cancelled"] and rows[0]["cancel_reason"] == "Nhập nhầm"


def test_op_log_needs_a_dma(db, operator):
    with pytest.raises(Exception):
        _op_log(db, operator["user_id"], [])


# ---------------------------------------------------------------- v_ai_closures


def test_closures_view_maps_field_reports(db, operator, team):
    a = insert_alert(db, state="reported", team_id=team["team_id"])
    row = db.execute("SELECT * FROM app.v_ai_closures WHERE alert_id=%s", (a["alert_id"],)).fetchone()
    assert row["inspected"] is False and row["leak_found"] is None and row["repaired_at"] is None
    assert row["event_codes"] and row["closed_while_ai_open"] is False
    fr = """INSERT INTO app.field_reports (company_id, alert_id, team_id, result, cause_code, ended_at, submitted_by, submitted_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"""
    db.execute(fr, (COMPANY_ID, a["alert_id"], team["team_id"], "fixed", "NUTO", t("2026-12-18 15:00"), operator["user_id"], t("2026-12-18 16:00")))
    db.execute(fr, (COMPANY_ID, a["alert_id"], team["team_id"], "no_leak", None, None, operator["user_id"], t("2026-12-19 10:00")))
    row = db.execute("SELECT * FROM app.v_ai_closures WHERE alert_id=%s", (a["alert_id"],)).fetchone()
    assert row["inspected"] is True
    assert row["leak_found"] is False  # theo kết quả mới nhất
    assert row["cause"] is None
    assert row["repaired_at"] == t("2026-12-18 15:00")  # theo kết quả "đã sửa xong" mới nhất


def test_alert_updated_at_touched_by_reports_and_events(db, operator, team):
    a = insert_alert(db, state="assigned", team_id=team["team_id"])
    db.execute("UPDATE app.alerts SET updated_at = '2026-01-01' WHERE alert_id = %s", (a["alert_id"],))
    # trigger BEFORE UPDATE ghi đè updated_at = now() kể cả khi câu lệnh tự đặt
    u1 = db.execute("SELECT updated_at FROM app.alerts WHERE alert_id = %s", (a["alert_id"],)).fetchone()["updated_at"]
    assert u1 > t("2026-01-02 00:00")
    db.execute("""INSERT INTO app.field_reports (company_id, alert_id, team_id, result, submitted_by)
                  VALUES (%s, %s, %s, 'no_leak', %s)""", (COMPANY_ID, a["alert_id"], team["team_id"], operator["user_id"]))
    u2 = db.execute("SELECT updated_at FROM app.alerts WHERE alert_id = %s", (a["alert_id"],)).fetchone()["updated_at"]
    assert u2 > u1
    db.execute("UPDATE app.events SET seq_no = 9 WHERE alert_id = %s", (a["alert_id"],))
    u3 = db.execute("SELECT updated_at FROM app.alerts WHERE alert_id = %s", (a["alert_id"],)).fetchone()["updated_at"]
    assert u3 > u2


def test_event_seq_no_unique_in_alert_and_paired_with_alert(db):
    a = insert_alert(db, events=[ev("E-1"), ev("E-2")])
    rows = db.execute("SELECT event_code, seq_no FROM app.events WHERE alert_id=%s ORDER BY seq_no", (a["alert_id"],)).fetchall()
    assert [(r["event_code"], r["seq_no"]) for r in rows] == [("E-1", 1), ("E-2", 2)]
    with pytest.raises(Exception):
        db.execute("UPDATE app.events SET seq_no = 1 WHERE event_code = 'E-2'")
    with pytest.raises(Exception):
        db.execute("UPDATE app.events SET alert_id = NULL WHERE event_code = 'E-2'")
