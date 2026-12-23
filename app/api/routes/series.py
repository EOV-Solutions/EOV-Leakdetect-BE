"""Chuỗi để vẽ biểu đồ: GET /series. Đặc tả: API.md mục 3.

Có dòng trong ai.series (của AI) thì trả nguyên (`source` = "ai"); chuỗi 15 phút: khung nào AI không có dòng mà
có số đo thì thêm số đo đó (chỉ cột `value`), để không mất số nào. Chưa có dòng nào thì tính tạm từ số đo gốc
(`source` = "readings"), chỉ cột `value`; normal/lower/upper/ref_normal trống, is_anomaly = false:
  - 15m: trung bình các điểm trong khung 15 phút.
  - night: trung vị các khung 15 phút từ 01:00 tới 05:00 của mỗi ngày (ts = 00:00 ngày đó).
  - theo vùng (chỉ lưu lượng): tổng vào − tổng ra theo sign và hiệu lực của từng dòng app.meters;
    khung thiếu số của một đồng hồ đang gắn thì value trống, enough_data = false.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps import Principal, current_principal
from app.api.routes.meters import require_meter
from app.api.scope import VN, open_range, visible_dma_ids
from app.core.errors import AppError
from app.db.pool import fetch_all, fetch_one
from app.services.shared_sql import LINK_CURRENT

router = APIRouter(tags=["series"])

FRAME = "date_bin('15 minutes'::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz)"
COLUMN = {"flow": "flow_fwd", "pressure": "pressure"}
UNIT = {"flow": "m³/h", "pressure": "m"}

_METER_15M = """
SELECT {frame} AS ts, avg(b.{col}) AS value
FROM app.bulk_meter_scada b
WHERE b.company_id = %(cid)s AND b.meter_code = %(code)s
  AND b.measured_at >= %(f)s AND b.measured_at < %(t)s AND b.{col} IS NOT NULL
GROUP BY 1
"""

_DMA_15M = """
WITH links AS (
    SELECT meter_code, sign, valid_from, valid_to FROM app.meters
    WHERE company_id = %(cid)s AND dma_id = %(dma)s
),
frames AS (
    SELECT b.meter_code, {frame} AS ts, avg(b.{col}) AS v
    FROM app.bulk_meter_scada b
    WHERE b.company_id = %(cid)s AND b.meter_code IN (SELECT meter_code FROM links)
      AND b.measured_at >= %(f)s AND b.measured_at < %(t)s AND b.{col} IS NOT NULL
    GROUP BY 1, 2
),
ts AS (SELECT DISTINCT ts FROM frames)
SELECT ts.ts,
       CASE WHEN bool_and(fr.v IS NOT NULL) THEN sum(l.sign * fr.v) END AS value
FROM ts
JOIN links l ON l.valid_from <= ts.ts AND (l.valid_to IS NULL OR ts.ts < l.valid_to)
LEFT JOIN frames fr ON fr.meter_code = l.meter_code AND fr.ts = ts.ts
GROUP BY ts.ts
"""

_NIGHT = """
SELECT date_trunc('day', s.ts) AS ts,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.value) AS value
FROM ({base}) s
WHERE s.value IS NOT NULL AND extract(hour FROM s.ts) >= 1 AND extract(hour FROM s.ts) < 5
GROUP BY 1
"""

_AI = """
SELECT ts, value, normal, lower, upper, ref_normal, is_anomaly, event_code, enough_data, fixed_lower, fixed_upper
FROM ai.series
WHERE company_id = %(cid)s AND quantity = %(q)s AND grain = %(g)s AND ts >= %(f)s AND ts < %(t)s
  AND {target}
ORDER BY ts
"""

# Sự kiện AI có đoạn trong chuỗi: loại, trạng thái, câu ghi chú đọc nguyên từ AI. Sự kiện AI đã rút lại thì bỏ.
_EVENTS = """
SELECT event_code, kind, status, started_at_est AS started_at, ended_at, note
FROM ai.v_event
WHERE company_id = %(cid)s AND event_code = ANY(%(codes)s) AND retracted_at IS NULL
ORDER BY started_at_est, event_code
"""

_SPANS = """
SELECT o.op_log_id, o.op_type, o.start_at AS "from", o.end_at AS "to"
FROM app.op_logs o
WHERE o.company_id = %(cid)s AND NOT o.cancelled AND o.start_at < %(t)s AND o.end_at > %(f)s
  AND {target}
ORDER BY o.start_at
"""


def _blank(ts: datetime, value: float | None) -> dict:
    return {"ts": ts, "value": value, "normal": None, "lower": None, "upper": None, "ref_normal": None,
            "is_anomaly": False, "event_code": None, "enough_data": value is not None,
            "fixed_lower": None, "fixed_upper": None}


def _from_readings(params: dict, meter_code: str | None, quantity: str, grain: str) -> list[dict]:
    col = COLUMN[quantity]
    if meter_code:
        base = _METER_15M.format(frame=FRAME, col=col)
    else:
        base = _DMA_15M.format(frame=FRAME, col=col)
    sql = _NIGHT.format(base=base) if grain == "night" else base
    rows = fetch_all(f"SELECT * FROM ({sql}) x ORDER BY ts", params)
    return [_blank(r["ts"], r["value"]) for r in rows]


def _rebin(points: list[dict], step: str, leaks: set[str] = frozenset()) -> list[dict]:
    """Gộp chuỗi 15 phút thành 1 giờ hoặc 1 ngày (giờ VN): trung bình các số; bất thường, nghi rò rỉ nếu có trong khung.
    Một khung có nhiều sự kiện thì lấy sự kiện nghi rò rỉ (`leaks`)."""
    out: list[dict] = []
    for pt in points:
        t = pt["ts"].astimezone(VN)
        t = t.replace(minute=0, second=0, microsecond=0) if step == "1h" else t.replace(hour=0, minute=0, second=0,
                                                                                         microsecond=0)
        if not out or out[-1]["ts"] != t:
            out.append({"ts": t, "_n": {}, "is_anomaly": False, "event_code": None, "enough_data": False})
        b = out[-1]
        for k in ("value", "normal", "lower", "upper", "ref_normal", "fixed_lower", "fixed_upper"):
            if pt.get(k) is not None:
                b["_n"].setdefault(k, []).append(pt[k])
        b["is_anomaly"] = b["is_anomaly"] or pt["is_anomaly"]
        if b["event_code"] is None or (pt["event_code"] in leaks and b["event_code"] not in leaks):
            b["event_code"] = pt["event_code"]
        b["enough_data"] = b["enough_data"] or pt["enough_data"]
    for b in out:
        n = b.pop("_n")
        for k in ("value", "normal", "lower", "upper", "ref_normal", "fixed_lower", "fixed_upper"):
            b[k] = sum(n[k]) / len(n[k]) if k in n else None
    return out


def resolve_target(
    p: Principal, meter_code: str | None, dma_id: UUID | None, quantity: str = "flow"
) -> tuple[str, str | None]:
    """Kiểm quyền xem đồng hồ hoặc vùng; trả điều kiện tìm trong bảng của AI và meter_code để truyền kèm.
    AI lưu kết quả của DMA một đồng hồ theo meter_code, từ hai đồng hồ theo dma_id (tài liệu AI 22/12, mục 3.1).
    Áp lực chỉ có theo đồng hồ, không cộng trừ thành áp lực của vùng được."""
    if (meter_code is None) == (dma_id is None) or (dma_id and quantity == "pressure"):
        raise AppError(422, "invalid_input")
    if meter_code:
        require_meter(p, meter_code)
        return "meter_code = %(code)s", meter_code
    ids = visible_dma_ids(p)
    ok = fetch_one("SELECT 1 FROM app.dmas WHERE company_id = %s AND dma_id = %s", (p.company_id, dma_id))
    if not ok or (ids is not None and dma_id not in ids):
        raise AppError(404, "dma_not_found")
    one = fetch_all(
        f"""SELECT l.meter_code FROM app.meters l
            WHERE l.company_id = %(cid)s AND l.dma_id = %(dma)s AND {LINK_CURRENT}""",
        {"cid": p.company_id, "dma": dma_id},
    )
    if len(one) == 1:
        return "meter_code = %(code)s", one[0]["meter_code"]
    return "dma_id = %(dma)s", None


@router.get("/series")
def get_series(
    grain: Literal["15m", "night"],
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    meter_code: str | None = None,
    dma_id: UUID | None = None,
    quantity: Literal["flow", "pressure"] = "flow",
    step: Literal["15m", "1h", "1d"] = "15m",
    p: Principal = Depends(current_principal),
) -> dict:
    start, end = open_range(start, end)
    if grain == "night":  # đêm D: tính cả ngày đầu nếu khoảng hỏi bắt đầu giữa ngày
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    params = {"cid": p.company_id, "code": meter_code, "dma": dma_id, "q": quantity, "g": grain, "f": start, "t": end}

    ai_target, code = resolve_target(p, meter_code, dma_id, quantity)
    params["code"] = code
    if meter_code:
        span_target = f"""(%(code)s = ANY(o.meter_codes) OR o.dma_ids && ARRAY(
            SELECT l.dma_id FROM app.meters l WHERE l.company_id = %(cid)s AND l.meter_code = %(code)s
              AND l.valid_from < %(t)s AND (l.valid_to IS NULL OR l.valid_to > %(f)s)))"""
    else:
        span_target = "%(dma)s = ANY(o.dma_ids)"

    ai_rows = fetch_all(_AI.format(target=ai_target), params)
    if ai_rows and ai_target.startswith("meter_code"):
        # Chuỗi một đồng hồ: dải dưới, ngưỡng dưới có thể âm; lưu lượng, áp lực không âm nên cắt ở 0 khi hiển thị.
        for r in ai_rows:
            for k in ("lower", "fixed_lower"):
                if r[k] is not None and r[k] < 0:
                    r[k] = 0.0
    if ai_rows:
        source = "ai"
        points = [{k: r[k] for k in ("ts", "value", "normal", "lower", "upper", "ref_normal", "is_anomaly",
                                     "event_code", "enough_data", "fixed_lower", "fixed_upper")} for r in ai_rows]
        if grain == "15m":
            have = {pt["ts"] for pt in points}
            extra = [pt for pt in _from_readings(params, meter_code, quantity, grain) if pt["ts"] not in have]
            points = sorted(points + extra, key=lambda pt: pt["ts"])
        fixed_lower = next((r["fixed_lower"] for r in reversed(ai_rows) if r["fixed_lower"] is not None), None)
        fixed_upper = next((r["fixed_upper"] for r in reversed(ai_rows) if r["fixed_upper"] is not None), None)
    else:
        source = "readings"
        points = _from_readings(params, meter_code, quantity, grain)
        fixed_lower = fixed_upper = None

    codes = sorted({pt["event_code"] for pt in points if pt["event_code"]})
    events = fetch_all(_EVENTS, {"cid": params["cid"], "codes": codes}) if codes else []
    if grain == "15m" and step != "15m":
        points = _rebin(points, step, {e["event_code"] for e in events if e["kind"] == "LEAK"})
    return {
        "meter_code": meter_code,
        "dma_id": dma_id,
        "grain": grain,
        "quantity": quantity,
        "unit": UNIT[quantity],
        "source": source,
        "fixed_lower": fixed_lower,
        "fixed_upper": fixed_upper,
        "points": points,
        "op_log_spans": fetch_all(_SPANS.format(target=span_target), params),
        "events": events,
    }
