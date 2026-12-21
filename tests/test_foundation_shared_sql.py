"""Nền: quy tắc tính lúc đọc dùng chung (app/services/shared_sql.py). (Trưởng nhóm)"""

from datetime import date, datetime, timedelta

from app.db.seed_hanoi import COMPANY_ID, DMA_34, DMA_44_GOP, DMA_442
from app.services.shared_sql import ALERT_FLAGS_EXPR, DMA_STATUS_SQL, last_reading_lateral, sending_expr
from tests.factories import VN, add_points, ai_run, insert_alert


def _dmas(db):
    return {r["dma_id"]: r for r in db.execute(DMA_STATUS_SQL, {"cid": COMPANY_ID}).fetchall()}


def test_dma_status_three_states(db, team):
    run = ai_run(db)
    db.execute("""INSERT INTO ai.dma_status (company_id, dma_id, analysed_until, data_status, insufficient_reason, run_id)
                  VALUES (%s, %s, now(), 'INSUFFICIENT', 'MISSING', %s), (%s, %s, now(), 'INSUFFICIENT', 'STUCK', %s)""",
               (COMPANY_ID, DMA_44_GOP, run["run_id"], COMPANY_ID, DMA_442, run["run_id"]))
    a = insert_alert(db, dma_id=DMA_44_GOP)
    add_points(db, "81087", "flow_fwd", [(datetime.now(VN) - timedelta(minutes=10), 5.0)])
    d = _dmas(db)
    assert d[DMA_44_GOP]["map_status"] == "leak" and d[DMA_44_GOP]["open_alert_id"] == a["alert_id"]
    assert d[DMA_44_GOP]["insufficient_reason"] == "MISSING"  # vẫn báo lý do, cảnh báo sẽ có nhãn Thiếu dữ liệu
    assert d[DMA_442]["map_status"] == "insufficient" and d[DMA_442]["insufficient_reason"] == "STUCK"
    assert d[DMA_34]["map_status"] == "normal" and d[DMA_34]["meter_count"] == 1
    assert d[DMA_44_GOP]["meter_count"] == 2 and d[DMA_442]["meter_count"] == 1


def test_dma_meter_count_respects_validity(db):
    db.execute("UPDATE app.meters SET valid_to = now() - interval '1 day' WHERE meter_code = '70201' AND dma_id = %s", (DMA_44_GOP,))
    assert _dmas(db)[DMA_44_GOP]["meter_count"] == 1


def test_meter_sending_from_raw_points(db):
    now = datetime.now(VN)
    add_points(db, "70101", "flow_fwd", [(now - timedelta(minutes=59), 1.0)])
    add_points(db, "70201", "pressure", [(now - timedelta(minutes=61), 1.0)])
    rows = {r["meter_code"]: r["s"] for r in db.execute(
        f"SELECT m.meter_code, {sending_expr('lr.at')} AS s FROM app.meters m {last_reading_lateral('m')}").fetchall()}
    assert rows["70101"] == "ok" and rows["70201"] == "no_data" and rows["81087"] == "no_data"


def test_dma_insufficient_without_ai_when_a_meter_sends_nothing(db):
    now = datetime.now(VN)
    add_points(db, "70101", "flow_fwd", [(now - timedelta(minutes=5), 1.0)])
    d = _dmas(db)
    assert d[DMA_44_GOP]["map_status"] == "insufficient"  # 70201 (ra) không gửi số
    assert d[DMA_44_GOP]["insufficient_reason"] is None
    add_points(db, "70201", "flow_fwd", [(now - timedelta(minutes=5), 1.0)])
    d = _dmas(db)
    assert d[DMA_44_GOP]["map_status"] == "normal" and d[DMA_442]["map_status"] == "normal"
    assert d[DMA_34]["map_status"] == "insufficient"
    # AI đã có dòng OK cho vùng: theo AI, không theo đồng hồ
    run = ai_run(db)
    db.execute("""INSERT INTO ai.dma_status (company_id, dma_id, analysed_until, data_status, run_id)
                  VALUES (%s, %s, now(), 'OK', %s)""", (COMPANY_ID, DMA_34, run["run_id"]))
    assert _dmas(db)[DMA_34]["map_status"] == "normal"


def _flags(db, alert_id):
    return db.execute(f"""SELECT {ALERT_FLAGS_EXPR} AS f FROM app.alerts a
                          LEFT JOIN ai.dma_status ds ON ds.company_id = a.company_id AND ds.dma_id = a.dma_id
                          WHERE a.alert_id = %s""", (alert_id,)).fetchone()["f"]


def test_alert_flags_overdue_and_stored(db, team):
    a = insert_alert(db, state="assigned", team_id=team["team_id"], due_date=date.today() - timedelta(days=1))
    assert _flags(db, a["alert_id"]) == ["overdue"]
    db.execute("UPDATE app.alerts SET flag_urgent = true, flag_new_event = true WHERE alert_id = %s", (a["alert_id"],))
    assert _flags(db, a["alert_id"]) == ["urgent", "overdue", "new_event"]
    db.execute("UPDATE app.alerts SET state = 'reported' WHERE alert_id = %s", (a["alert_id"],))
    assert "overdue" not in _flags(db, a["alert_id"])  # đã có kết quả: không còn quá hạn


def test_alert_flags_empty_when_closed(db):
    a = insert_alert(db, state="closed", closed={"reason": "REPAIRED"})
    db.execute("UPDATE app.alerts SET flag_urgent = true WHERE alert_id = %s", (a["alert_id"],))
    assert _flags(db, a["alert_id"]) == []
