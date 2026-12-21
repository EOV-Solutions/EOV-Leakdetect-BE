"""Chuỗi để vẽ biểu đồ: GET /series. Đặc tả: API.md mục 3.

Có dòng trong ai.series (của AI) thì trả nguyên (`source` = "ai"). Chưa có thì tính tạm từ số đo gốc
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
from app.api.scope import check_range, visible_dma_ids
from app.core.errors import AppError
from app.db.pool import fetch_all, fetch_one

router = APIRouter(tags=["series"])

FRAME = "date_bin('15 minutes'::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz)"
COLUMN = {"flow": "flow_fwd", "pressure": "pressure"}
UNIT = {"flow": "m³/h", "pressure": "m"}
MAX_DAYS = {"15m": 62, "night": 400}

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

_SPANS = """
SELECT o.op_log_id, o.op_type, o.start_at AS "from", o.end_at AS "to"
FROM app.op_logs o
WHERE o.company_id = %(cid)s AND NOT o.cancelled AND o.start_at < %(t)s AND o.end_at > %(f)s
  AND {target}
ORDER BY o.start_at
"""


def _blank(ts: datetime, value: float | None) -> dict:
    return {"ts": ts, "value": value, "normal": None, "lower": None, "upper": None, "ref_normal": None,
            "is_anomaly": False, "event_code": None, "enough_data": value is not None}


def _from_readings(params: dict, meter_code: str | None, quantity: str, grain: str) -> list[dict]:
    col = COLUMN[quantity]
    if meter_code:
        base = _METER_15M.format(frame=FRAME, col=col)
    elif quantity == "flow":
        base = _DMA_15M.format(frame=FRAME, col=col)
    else:
        return []  # áp lực của vùng: không cộng trừ được
    sql = _NIGHT.format(base=base) if grain == "night" else base
    rows = fetch_all(f"SELECT * FROM ({sql}) x ORDER BY ts", params)
    return [_blank(r["ts"], r["value"]) for r in rows]


@router.get("/series")
def get_series(
    grain: Literal["15m", "night"],
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    meter_code: str | None = None,
    dma_id: UUID | None = None,
    quantity: Literal["flow", "pressure"] = "flow",
    p: Principal = Depends(current_principal),
) -> dict:
    if (meter_code is None) == (dma_id is None):
        raise AppError(422, "invalid_input")
    start, end = check_range(start, end, MAX_DAYS[grain])
    if grain == "night":  # đêm D: tính cả ngày đầu nếu khoảng hỏi bắt đầu giữa ngày
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    params = {"cid": p.company_id, "code": meter_code, "dma": dma_id, "q": quantity, "g": grain, "f": start, "t": end}

    if meter_code:
        require_meter(p, meter_code)
        ai_target = "meter_code = %(code)s"
        span_target = f"""(%(code)s = ANY(o.meter_codes) OR o.dma_ids && ARRAY(
            SELECT l.dma_id FROM app.meters l WHERE l.company_id = %(cid)s AND l.meter_code = %(code)s
              AND l.valid_from < %(t)s AND (l.valid_to IS NULL OR l.valid_to > %(f)s)))"""
    else:
        ids = visible_dma_ids(p)
        ok = fetch_one("SELECT 1 FROM app.dmas WHERE company_id = %s AND dma_id = %s", (p.company_id, dma_id))
        if not ok or (ids is not None and dma_id not in ids):
            raise AppError(404, "dma_not_found")
        ai_target = "dma_id = %(dma)s"
        span_target = "%(dma)s = ANY(o.dma_ids)"

    ai_rows = fetch_all(_AI.format(target=ai_target), params)
    if ai_rows:
        source = "ai"
        points = [{k: r[k] for k in ("ts", "value", "normal", "lower", "upper", "ref_normal", "is_anomaly",
                                     "event_code", "enough_data")} for r in ai_rows]
        fixed_lower = next((r["fixed_lower"] for r in reversed(ai_rows) if r["fixed_lower"] is not None), None)
        fixed_upper = next((r["fixed_upper"] for r in reversed(ai_rows) if r["fixed_upper"] is not None), None)
    else:
        source = "readings"
        points = _from_readings(params, meter_code, quantity, grain)
        fixed_lower = fixed_upper = None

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
    }
