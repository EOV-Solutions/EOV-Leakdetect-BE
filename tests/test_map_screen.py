"""Màn Bản đồ (phase 1): /map/geo, /dmas, /meters, /meters/{code}/readings, /series, /alerts."""

from datetime import datetime, timedelta

from tests.catalog import COMPANY_ID, DMA_34, DMA_44_GOP, DMA_442
from tests.factories import VN, add_points, ai_run, ev, insert_alert, t

API = "/v1/leakdetect"


def _get(c, path, **q):
    r = c.get(API + path, params=q)
    return r


# ---------------------------------------------------------------- quyền


def test_map_endpoints_need_login(client):
    for path in ("/map/geo", "/dmas", "/meters", "/alerts", f"/dmas/{DMA_34}", "/meters/70101"):
        assert _get(client, path).status_code == 401, path


# ---------------------------------------------------------------- /map/geo


def test_map_geo_three_zones_three_meters(op_client):
    r = _get(op_client, "/map/geo")
    assert r.status_code == 200
    g = r.json()
    assert {d["dma_id"]: d["name"] for d in g["dmas"]} == {
        str(DMA_34): "34-DMA1", str(DMA_442): "DMA 44.2", str(DMA_44_GOP): "DMA 44.1 + 44.3 + 44.4"}
    gop = next(d for d in g["dmas"] if d["dma_id"] == str(DMA_44_GOP))
    assert gop["geometry"]["type"] == "MultiPolygon"
    m = {x["meter_code"]: x for x in g["meters"]}
    assert set(m) == {"81087", "70101", "70201"}  # 70201 một lần dù có 2 dòng
    assert (m["70201"]["lat"], m["70201"]["lon"]) == (21.13346957, 105.79407626)
    (lat0, lon0), (lat1, lon1) = g["bbox"]
    assert 21 < lat0 < lat1 < 22 and 105 < lon0 < lon1 < 106
    assert g["center"] == [(lat0 + lat1) / 2, (lon0 + lon1) / 2]


def test_map_geo_field_sees_only_team_zones(db, field_client, team):
    g = _get(field_client, "/map/geo").json()
    assert g["dmas"] == [] and g["meters"] == [] and g["bbox"] is None
    insert_alert(db, dma_id=DMA_442, state="assigned", team_id=team["team_id"])
    g = _get(field_client, "/map/geo").json()
    assert [d["dma_id"] for d in g["dmas"]] == [str(DMA_442)]
    assert [m["meter_code"] for m in g["meters"]] == ["70201"]


# ---------------------------------------------------------------- /dmas


def test_dmas_list_shape_and_status(db, op_client):
    now = datetime.now(VN)
    for code in ("70101", "70201"):
        add_points(db, code, "flow_fwd", [(now - timedelta(minutes=5), 10.0)])
    a = insert_alert(db, dma_id=DMA_442)
    rows = _get(op_client, "/dmas").json()
    assert [d["name"] for d in rows] == ["34-DMA1", "DMA 44.1 + 44.3 + 44.4", "DMA 44.2"]
    d = {x["dma_id"]: x for x in rows}
    assert set(d[str(DMA_34)]) == {"dma_id", "name", "map_status", "insufficient_reason", "analysed_until",
                                   "meter_count", "open_alert_id", "open_alert_no"}
    assert d[str(DMA_34)]["map_status"] == "insufficient"  # 81087 không gửi số
    assert d[str(DMA_44_GOP)]["map_status"] == "normal" and d[str(DMA_44_GOP)]["meter_count"] == 2
    assert d[str(DMA_442)]["map_status"] == "leak"
    assert d[str(DMA_442)]["open_alert_id"] == str(a["alert_id"]) and d[str(DMA_442)]["open_alert_no"] == "C-0001"


def test_dma_detail_and_404(op_client, field_client):
    assert _get(op_client, f"/dmas/{DMA_34}").json()["name"] == "34-DMA1"
    r = _get(op_client, "/dmas/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404 and r.json()["detail"] == "dma_not_found"
    assert _get(field_client, f"/dmas/{DMA_34}").status_code == 404


def test_dmas_analysed_until_from_ai(db, op_client):
    run = ai_run(db)
    db.execute("""INSERT INTO ai.dma_status (company_id, dma_id, analysed_until, data_status, insufficient_reason, run_id)
                  VALUES (%s, %s, %s, 'INSUFFICIENT', 'STUCK', %s)""", (COMPANY_ID, DMA_34, t("2026-12-21 13:45"), run["run_id"]))
    d = _get(op_client, f"/dmas/{DMA_34}").json()
    assert d["map_status"] == "insufficient" and d["insufficient_reason"] == "STUCK"
    assert d["analysed_until"] == "2026-12-21T13:45:00+07:00"


# ---------------------------------------------------------------- /meters


def test_meters_list_shape_links_and_last_values(db, op_client):
    now = datetime.now(VN).replace(microsecond=0)
    add_points(db, "70201", "flow_fwd", [(now - timedelta(minutes=20), 7.0), (now - timedelta(minutes=5), 8.0)])
    add_points(db, "70201", "pressure", [(now - timedelta(minutes=20), 19.5)])
    rows = _get(op_client, "/meters").json()
    assert [m["meter_code"] for m in rows] == ["70101", "70201", "81087"]
    m = next(x for x in rows if x["meter_code"] == "70201")
    assert m["name"] == "Thôn Thọ Đa - Bắc" and m["monitored"] is True
    assert m["sending"] == "ok" and m["last_q"] == 8.0 and m["last_p"] == 19.5
    assert datetime.fromisoformat(m["last_reading_at"]) == now - timedelta(minutes=5)
    assert datetime.fromisoformat(m["first_reading_at"]) == now - timedelta(minutes=20)
    assert datetime.fromisoformat(m["last_q_at"]) == now - timedelta(minutes=5)
    assert m["last_q_rev"] is None and m["last_q_rev_at"] is None
    assert datetime.fromisoformat(m["last_p_at"]) == now - timedelta(minutes=20)  # áp lực cũ hơn lưu lượng: giờ riêng
    assert m["has_recent_anomaly"] is False
    links = {(lk["dma_name"], lk["sign"]) for lk in m["links"]}
    assert links == {("DMA 44.2", 1), ("DMA 44.1 + 44.3 + 44.4", -1)}
    assert all(lk["valid_from"] == "2026-10-01T00:00:00+07:00" and lk["valid_to"] is None for lk in m["links"])
    other = next(x for x in rows if x["meter_code"] == "81087")
    assert other["sending"] == "no_data" and other["last_q"] is None and other["last_q_at"] is None and other["last_reading_at"] is None


def test_recent_anomaly_ignores_pressure(db, op_client):
    run = ai_run(db)
    for quantity, expected in (("pressure", False), ("flow", True)):
        db.execute("""INSERT INTO ai.series (company_id, meter_code, quantity, grain, ts, value, is_anomaly, run_id)
                      VALUES (%s, '70201', %s, '15m', now() - interval '1 hour', 1, true, %s)""",
                   (COMPANY_ID, quantity, run["run_id"]))
        assert _get(op_client, "/meters/70201").json()["has_recent_anomaly"] is expected


def test_meters_filter_by_dma_and_detail(op_client):
    assert [m["meter_code"] for m in _get(op_client, "/meters", dma_id=str(DMA_44_GOP)).json()] == ["70101", "70201"]
    assert _get(op_client, "/meters/81087").json()["name"] == "BD75 - Ngõ 75 Yên Phụ"
    r = _get(op_client, "/meters/99999")
    assert r.status_code == 404 and r.json()["detail"] == "meter_not_found"


def test_meter_closed_link_not_in_dma_filter(db, op_client):
    db.execute("UPDATE app.meters SET valid_to = now() - interval '1 hour' WHERE meter_code = '70201' AND dma_id = %s",
               (DMA_44_GOP,))
    assert [m["meter_code"] for m in _get(op_client, "/meters", dma_id=str(DMA_44_GOP)).json()] == ["70101"]
    m = _get(op_client, "/meters/70201").json()
    assert len(m["links"]) == 2 and m["links"][0]["valid_to"] is None  # đang hiệu lực trước


def test_readings_15m_frames(db, op_client):
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 22:01"), 50.0), (t("2026-12-16 22:11"), 60.0),
                                         (t("2026-12-16 22:16"), 70.0)])
    add_points(db, "70101", "pressure", [(t("2026-12-16 22:01"), 18.0)])
    r = _get(op_client, "/meters/70101/readings", **{"from": "2026-12-16T22:00:00+07:00", "to": "2026-12-16T23:00:00+07:00"})
    assert r.status_code == 200
    assert r.json() == [
        {"ts": "2026-12-16T22:00:00+07:00", "q": 55.0, "q_rev": None, "p": 18.0},
        {"ts": "2026-12-16T22:15:00+07:00", "q": 70.0, "q_rev": None, "p": None},
    ]


def test_readings_range_checked(op_client):
    q = {"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-15T00:00:00+07:00"}
    assert _get(op_client, "/meters/70101/readings", **q).status_code == 422
    q = {"from": "1990-01-01T00:00:00+07:00", "to": "2026-12-15T00:00:00+07:00"}  # dài bao nhiêu cũng được
    assert _get(op_client, "/meters/70101/readings", **q).status_code == 200


def test_readings_step_hour_and_day(db, op_client):
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 22:01"), 50.0), (t("2026-12-16 22:46"), 70.0),
                                         (t("2026-12-16 23:10"), 90.0), (t("2026-12-17 00:05"), 10.0)])
    q = {"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-18T00:00:00+07:00"}
    h = _get(op_client, "/meters/70101/readings", step="1h", **q).json()
    assert [(x["ts"], x["q"]) for x in h] == [("2026-12-16T22:00:00+07:00", 60.0), ("2026-12-16T23:00:00+07:00", 90.0),
                                              ("2026-12-17T00:00:00+07:00", 10.0)]
    d = _get(op_client, "/meters/70101/readings", step="1d", **q).json()
    assert [(x["ts"], x["q"]) for x in d] == [("2026-12-16T00:00:00+07:00", 70.0), ("2026-12-17T00:00:00+07:00", 10.0)]


def test_readings_raw_paged_newest_first(db, op_client):
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 22:01"), 1.0), (t("2026-12-16 22:16"), 2.0),
                                         (t("2026-12-16 22:31"), 3.0)])
    add_points(db, "70101", "flow_rev", [(t("2026-12-16 22:31"), 0.5)])
    q = {"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-17T00:00:00+07:00"}
    r = _get(op_client, "/meters/70101/readings/raw", limit=2, **q).json()
    assert r["total"] == 3
    assert [x["flow_fwd"] for x in r["rows"]] == [3.0, 2.0] and r["rows"][0]["flow_rev"] == 0.5
    r = _get(op_client, "/meters/70101/readings/raw", limit=2, offset=2, **q).json()
    assert [x["flow_fwd"] for x in r["rows"]] == [1.0]


def test_readings_stats(db, op_client):
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 22:01"), 10.0), (t("2026-12-16 22:16"), 30.0)])
    add_points(db, "70101", "pressure", [(t("2026-12-16 22:01"), 19.0), (t("2026-12-16 22:16"), 21.0)])
    q = {"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-17T00:00:00+07:00"}
    r = _get(op_client, "/meters/70101/readings/stats", **q).json()
    assert (r["q_avg"], r["q_min"], r["q_max"]) == (20.0, 10.0, 30.0)
    assert (r["p_avg"], r["p_min"], r["p_max"]) == (20.0, 19.0, 21.0)
    assert (r["p_min_at"][11:16], r["p_max_at"][11:16]) == ("22:01", "22:16")
    assert r["volume_m3"] == 10.0 and r["n"] == 2 and r["q_rev_max"] is None


def test_readings_export_xlsx(db, op_client):
    import io
    import zipfile

    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 22:01"), 12.5)])
    add_points(db, "70101", "pressure", [(t("2026-12-16 22:01"), 19.0)])
    q = {"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-17T00:00:00+07:00"}
    r = _get(op_client, "/meters/70101/readings/export", **q)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('70101_20261216-20261217.xlsx"')
    z = zipfile.ZipFile(io.BytesIO(r.content))
    sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert "Lưu lượng thuận (m³/h)" in sheet and "<v>12.5</v>" in sheet and "<v>19.0</v>" in sheet
    assert z.testzip() is None


# ---------------------------------------------------------------- /series


def _series(c, **q):
    return _get(c, "/series", **q)


def test_series_meter_15m_from_readings(db, op_client):
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 01:00"), 10.0), (t("2026-12-16 01:05"), 20.0),
                                         (t("2026-12-16 01:15"), 30.0)])
    s = _series(op_client, meter_code="70101", grain="15m",
                **{"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T02:00:00+07:00"}).json()
    assert s["source"] == "readings" and s["unit"] == "m³/h" and s["dma_id"] is None and s["meter_code"] == "70101"
    assert [(p["ts"], p["value"]) for p in s["points"]] == [
        ("2026-12-16T01:00:00+07:00", 15.0), ("2026-12-16T01:15:00+07:00", 30.0)]
    p0 = s["points"][0]
    assert p0["normal"] is None and p0["lower"] is None and p0["upper"] is None and p0["ref_normal"] is None
    assert p0["is_anomaly"] is False and p0["event_code"] is None and p0["enough_data"] is True
    assert s["fixed_lower"] is None and s["op_log_spans"] == []


def test_series_step_hour(db, op_client):
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 01:00"), 10.0), (t("2026-12-16 01:30"), 30.0),
                                         (t("2026-12-16 02:15"), 5.0)])
    s = _series(op_client, meter_code="70101", grain="15m", step="1h",
                **{"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T03:00:00+07:00"}).json()
    assert [(p["ts"], p["value"]) for p in s["points"]] == [
        ("2026-12-16T01:00:00+07:00", 20.0), ("2026-12-16T02:00:00+07:00", 5.0)]


def test_series_meter_pressure(db, op_client):
    add_points(db, "70101", "pressure", [(t("2026-12-16 01:00"), 18.0)])
    s = _series(op_client, meter_code="70101", grain="15m", quantity="pressure",
                **{"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T02:00:00+07:00"}).json()
    assert s["unit"] == "m" and [p["value"] for p in s["points"]] == [18.0]


def test_series_dma_net_by_sign_and_missing_frame(db, op_client):
    # vùng gộp: 70101 vào, 70201 ra
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 01:00"), 100.0), (t("2026-12-16 01:15"), 90.0)])
    add_points(db, "70201", "flow_fwd", [(t("2026-12-16 01:00"), 30.0)])
    s = _series(op_client, dma_id=str(DMA_44_GOP), grain="15m",
                **{"from": "2026-12-16T01:00:00+07:00", "to": "2026-12-16T01:30:00+07:00"}).json()
    assert [(p["ts"], p["value"], p["enough_data"]) for p in s["points"]] == [
        ("2026-12-16T01:00:00+07:00", 70.0, True),
        ("2026-12-16T01:15:00+07:00", None, False),  # 70201 thiếu khung này
    ]
    # 44.2: 70201 vào
    s = _series(op_client, dma_id=str(DMA_442), grain="15m",
                **{"from": "2026-12-16T01:00:00+07:00", "to": "2026-12-16T01:30:00+07:00"}).json()
    assert [p["value"] for p in s["points"]] == [30.0]


def test_series_dma_respects_link_validity(db, op_client):
    db.execute("UPDATE app.meters SET valid_to = %s WHERE meter_code = '70201' AND dma_id = %s",
               (t("2026-12-16 01:15"), DMA_44_GOP))
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 01:00"), 100.0), (t("2026-12-16 01:15"), 90.0)])
    add_points(db, "70201", "flow_fwd", [(t("2026-12-16 01:00"), 30.0)])
    s = _series(op_client, dma_id=str(DMA_44_GOP), grain="15m",
                **{"from": "2026-12-16T01:00:00+07:00", "to": "2026-12-16T01:30:00+07:00"}).json()
    assert [p["value"] for p in s["points"]] == [70.0, 90.0]


def test_series_night_median_01_to_05(db, op_client):
    pts = [(t("2026-12-15 00:45"), 999.0), (t("2026-12-15 05:00"), 999.0)]  # ngoài giờ đêm
    pts += [(t("2026-12-15 01:00"), 10.0), (t("2026-12-15 02:00"), 30.0), (t("2026-12-15 04:45"), 20.0)]
    pts += [(t("2026-12-16 03:00"), 5.0), (t("2026-12-16 03:15"), 7.0)]
    add_points(db, "70101", "flow_fwd", pts)
    s = _series(op_client, meter_code="70101", grain="night",
                **{"from": "2026-12-15T12:00:00+07:00", "to": "2026-12-17T00:00:00+07:00"}).json()
    assert [(p["ts"], p["value"]) for p in s["points"]] == [
        ("2026-12-15T00:00:00+07:00", 20.0), ("2026-12-16T00:00:00+07:00", 6.0)]


def test_series_uses_ai_when_present(db, op_client):
    run = ai_run(db)
    db.execute("""INSERT INTO ai.series (company_id, meter_code, quantity, grain, ts, value, normal, lower, upper,
                                         fixed_upper, is_anomaly, run_id)
                  VALUES (%s, '70101', 'flow', '15m', %s, 50, 40, 30, 45, 80, true, %s)""",
               (COMPANY_ID, t("2026-12-16 01:00"), run["run_id"]))
    add_points(db, "70101", "flow_fwd", [(t("2026-12-16 01:00"), 99.0), (t("2026-12-16 01:15"), 10.0)])
    s = _series(op_client, meter_code="70101", grain="15m",
                **{"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T02:00:00+07:00"}).json()
    assert s["source"] == "ai" and s["fixed_upper"] == 80.0
    # Khung AI không có dòng mà có số đo: vẫn trả số đo, không có mức bình thường.
    assert [(p["value"], p["normal"], p["is_anomaly"]) for p in s["points"]] == [(50.0, 40.0, True), (10.0, None, False)]


def test_series_single_meter_dma_reads_meter_ai_series(db, op_client):
    # 34-DMA1 chỉ có 81087: AI lưu theo meter_code, không theo dma_id. Ngưỡng theo từng điểm; dải dưới âm cắt về 0.
    run = ai_run(db)
    db.execute("""INSERT INTO ai.series (company_id, meter_code, quantity, grain, ts, value, normal, lower, upper,
                                         fixed_lower, fixed_upper, is_anomaly, run_id)
                  VALUES (%s, '81087', 'flow', '15m', %s, 5.16, 6.44, -1, 7.67, -2, 10.04, true, %s)""",
               (COMPANY_ID, t("2026-12-07 12:00"), run["run_id"]))
    s = _series(op_client, dma_id=str(DMA_34), grain="15m",
                **{"from": "2026-12-07T00:00:00+07:00", "to": "2026-12-08T00:00:00+07:00"}).json()
    assert s["source"] == "ai"
    p = s["points"][0]
    assert (p["value"], p["normal"], p["lower"], p["upper"]) == (5.16, 6.44, 0.0, 7.67)
    assert (p["fixed_lower"], p["fixed_upper"], p["is_anomaly"]) == (0.0, 10.04, True)


def test_series_events_carry_ai_kind_and_note(db, op_client):
    # Đoạn tô trên biểu đồ phải theo loại AI trả: nghi rò rỉ khác bất thường đã rõ nguyên nhân; sự kiện đã rút lại thì bỏ.
    run = ai_run(db, [
        ev("E-1", kind="EXPLAINED", status="ENDED", note="Sự cố nguồn cấp, không phải rò"),
        ev("E-2", retracted_at=t("2026-12-16 02:00")),
    ])
    for ts, code in (("2026-12-16 01:00", "E-1"), ("2026-12-16 01:15", "E-2"), ("2026-12-16 01:30", None)):
        db.execute("""INSERT INTO ai.series (company_id, meter_code, quantity, grain, ts, value, event_code, run_id)
                      VALUES (%s, '70101', 'flow', '15m', %s, 10, %s, %s)""",
                   (COMPANY_ID, t(ts), code, run["run_id"]))
    s = _series(op_client, meter_code="70101", grain="15m",
                **{"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T02:00:00+07:00"}).json()
    assert [(e["event_code"], e["kind"], e["status"], e["note"]) for e in s["events"]] == [
        ("E-1", "EXPLAINED", "ENDED", "Sự cố nguồn cấp, không phải rò")]


def test_series_rebin_prefers_leak_event(db, op_client):
    # Một khung gộp có cả sự kiện đã giải thích và nghi rò rỉ: đoạn nghi rò rỉ phải còn để tô.
    run = ai_run(db, [ev("E-1", kind="EXPLAINED", status="ENDED"), ev("E-2")])
    for ts, code in (("2026-12-16 01:00", "E-1"), ("2026-12-16 01:15", "E-2"), ("2026-12-16 01:30", "E-1")):
        db.execute("""INSERT INTO ai.series (company_id, meter_code, quantity, grain, ts, value, event_code, run_id)
                      VALUES (%s, '70101', 'flow', '15m', %s, 10, %s, %s)""",
                   (COMPANY_ID, t(ts), code, run["run_id"]))
    s = _series(op_client, meter_code="70101", grain="15m", step="1h",
                **{"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T02:00:00+07:00"}).json()
    assert [p["event_code"] for p in s["points"]] == ["E-2"]


def test_series_op_log_spans(db, op_client, operator):
    db.execute("""INSERT INTO app.op_logs (company_id, op_type, start_at, end_at, dma_ids, recorded_by)
                  VALUES (%s, 'valve', %s, %s, %s, %s)""",
               (COMPANY_ID, t("2026-12-16 01:00"), t("2026-12-16 03:00"), [DMA_442], operator["user_id"]))
    q = {"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T02:00:00+07:00", "grain": "15m"}
    s = _series(op_client, dma_id=str(DMA_442), **q).json()
    assert [(x["op_type"], x["from"], x["to"]) for x in s["op_log_spans"]] == [
        ("valve", "2026-12-16T01:00:00+07:00", "2026-12-16T03:00:00+07:00")]
    assert len(_series(op_client, meter_code="70201", **q).json()["op_log_spans"]) == 1  # 70201 gắn 44.2
    assert _series(op_client, meter_code="81087", **q).json()["op_log_spans"] == []


def test_series_input_checked(op_client):
    q = {"from": "2026-12-16T00:00:00+07:00", "to": "2026-12-16T02:00:00+07:00", "grain": "15m"}
    assert _series(op_client, **q).status_code == 422
    assert _series(op_client, meter_code="70101", dma_id=str(DMA_34), **q).status_code == 422
    assert _series(op_client, meter_code="nope", **q).status_code == 404
    assert _series(op_client, dma_id="00000000-0000-0000-0000-000000000000", **q).status_code == 404


# ---------------------------------------------------------------- /alerts


def test_alerts_list_empty_then_one(db, op_client):
    assert _get(op_client, "/alerts").json() == []
    a = insert_alert(db, dma_id=DMA_44_GOP)
    rows = _get(op_client, "/alerts").json()
    assert len(rows) == 1 and rows[0]["alert_id"] == str(a["alert_id"]) and rows[0]["alert_no"] == "C-0001"
    assert rows[0]["dma_name"] == "DMA 44.1 + 44.3 + 44.4" and rows[0]["state"] == "unassigned"
    assert _get(op_client, "/alerts", filter="closed").json() == []
    assert len(_get(op_client, "/alerts", dma_id=str(DMA_44_GOP)).json()) == 1
    assert _get(op_client, "/alerts", dma_id=str(DMA_34)).json() == []


def test_alerts_field_only_team(db, field_client, team, team2):
    insert_alert(db, dma_id=DMA_44_GOP, state="assigned", team_id=team2["team_id"])
    assert _get(field_client, "/alerts").json() == []
    insert_alert(db, dma_id=DMA_442, state="assigned", team_id=team["team_id"])
    assert [a["dma_name"] for a in _get(field_client, "/alerts").json()] == ["DMA 44.2"]
