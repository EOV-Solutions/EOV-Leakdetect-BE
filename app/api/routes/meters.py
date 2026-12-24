"""Đồng hồ tổng: GET /meters, /meters/{meter_code}, /meters/{meter_code}/readings[/raw|/export]. Đặc tả: API.md mục 3.

app.meters có một dòng cho mỗi cặp đồng hồ–vùng; API trả một phần tử cho mỗi đồng hồ, các cặp nằm ở `links`.
Bình thường / Mất tín hiệu, số cuối: đọc thẳng app.bulk_meter_scada.
"""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import Principal, current_principal
from app.api.scope import VN, open_range, visible_dma_ids
from app.core.errors import AppError
from app.db.pool import fetch_all, fetch_one
from app.services.xlsx import build_xlsx
from app.services.shared_sql import LINK_CURRENT, last_reading_lateral, sending_expr

router = APIRouter(tags=["meters"])

FRAME = "date_bin('15 minutes'::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz)"

_SQL = f"""
WITH codes AS (
    SELECT DISTINCT m.company_id, m.meter_code FROM app.meters m
    WHERE m.company_id = %(cid)s AND m.is_active
      AND (%(code)s::text IS NULL OR m.meter_code = %(code)s::text)
      AND (%(dma)s::uuid IS NULL OR EXISTS (
           SELECT 1 FROM app.meters l WHERE l.company_id = m.company_id AND l.meter_code = m.meter_code
             AND l.dma_id = %(dma)s::uuid AND {LINK_CURRENT}))
      AND (%(ids)s::uuid[] IS NULL OR EXISTS (
           SELECT 1 FROM app.meters l WHERE l.company_id = m.company_id AND l.meter_code = m.meter_code
             AND l.dma_id = ANY(%(ids)s::uuid[]) AND {LINK_CURRENT}))
)
SELECT c.meter_code, h.name, h.monitored,
       lr.at AS last_reading_at, {sending_expr("lr.at")} AS sending,
       lq.v AS last_q, lq.at AS last_q_at, lqr.v AS last_q_rev, lqr.at AS last_q_rev_at,
       lp.v AS last_p, lp.at AS last_p_at, fr.at AS first_reading_at, lk.links,
       EXISTS (SELECT 1 FROM ai.series s
               WHERE s.company_id = c.company_id AND s.meter_code = c.meter_code AND s.quantity = 'flow'
                 AND s.is_anomaly AND s.ts >= now() - interval '48 hours') AS has_recent_anomaly
FROM codes c
CROSS JOIN LATERAL (
    SELECT m.name, m.monitored FROM app.meters m
    WHERE m.company_id = c.company_id AND m.meter_code = c.meter_code
    ORDER BY (m.valid_to IS NULL) DESC, m.valid_from DESC LIMIT 1
) h
{last_reading_lateral("c", "lr")}
LEFT JOIN LATERAL (
    SELECT b.flow_fwd AS v, b.measured_at AS at FROM app.bulk_meter_scada b
    WHERE b.company_id = c.company_id AND b.meter_code = c.meter_code AND b.flow_fwd IS NOT NULL
    ORDER BY b.measured_at DESC LIMIT 1
) lq ON true
LEFT JOIN LATERAL (
    SELECT b.pressure AS v, b.measured_at AS at FROM app.bulk_meter_scada b
    WHERE b.company_id = c.company_id AND b.meter_code = c.meter_code AND b.pressure IS NOT NULL
    ORDER BY b.measured_at DESC LIMIT 1
) lp ON true
LEFT JOIN LATERAL (
    SELECT b.flow_rev AS v, b.measured_at AS at FROM app.bulk_meter_scada b
    WHERE b.company_id = c.company_id AND b.meter_code = c.meter_code AND b.flow_rev IS NOT NULL
    ORDER BY b.measured_at DESC LIMIT 1
) lqr ON true
LEFT JOIN LATERAL (
    SELECT b.measured_at AS at FROM app.bulk_meter_scada b
    WHERE b.company_id = c.company_id AND b.meter_code = c.meter_code
    ORDER BY b.measured_at LIMIT 1
) fr ON true
CROSS JOIN LATERAL (
    SELECT coalesce(json_agg(json_build_object(
               'link_id', l.id, 'dma_id', l.dma_id, 'dma_name', d.name, 'sign', l.sign,
               'valid_from', l.valid_from, 'valid_to', l.valid_to)
             ORDER BY (l.valid_to IS NULL) DESC, l.valid_from DESC, d.name), '[]'::json) AS links
    FROM app.meters l JOIN app.dmas d ON d.dma_id = l.dma_id
    WHERE l.company_id = c.company_id AND l.meter_code = c.meter_code
) lk
ORDER BY c.meter_code
"""


def list_meter_rows(p: Principal, code: str | None = None, dma_id: UUID | None = None) -> list[dict]:
    return fetch_all(_SQL, {"cid": p.company_id, "code": code, "dma": dma_id, "ids": visible_dma_ids(p)})


def require_meter(p: Principal, meter_code: str) -> dict:
    rows = list_meter_rows(p, code=meter_code)
    if not rows:
        raise AppError(404, "meter_not_found")
    return rows[0]


@router.get("/meters")
def list_meters(dma_id: UUID | None = None, p: Principal = Depends(current_principal)) -> list[dict]:
    return list_meter_rows(p, dma_id=dma_id)


@router.get("/meters/{meter_code}")
def get_meter(meter_code: str, p: Principal = Depends(current_principal)) -> dict:
    return require_meter(p, meter_code)


STEP = {"15m": "15 minutes", "1h": "1 hour", "1d": "1 day"}
_WHERE = """b.company_id = %(cid)s AND b.meter_code = %(code)s AND b.measured_at >= %(f)s AND b.measured_at < %(t)s"""


@router.get("/meters/{meter_code}/readings")
def get_readings(
    meter_code: str,
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    step: Literal["15m", "1h", "1d"] = "15m",
    p: Principal = Depends(current_principal),
) -> list[dict]:
    """Số đo gộp theo bước (trung bình), để vẽ biểu đồ. Khung theo giờ VN."""
    start, end = open_range(start, end)
    require_meter(p, meter_code)
    return fetch_all(
        f"""SELECT date_bin(%(step)s::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz) AS ts,
                   avg(b.flow_fwd) AS q, avg(b.flow_rev) AS q_rev, avg(b.pressure) AS p
            FROM app.bulk_meter_scada b WHERE {_WHERE}
            GROUP BY 1 ORDER BY 1""",
        {"cid": p.company_id, "code": meter_code, "f": start, "t": end, "step": STEP[step]},
    )


@router.get("/meters/{meter_code}/readings/stats")
def get_reading_stats(
    meter_code: str,
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    p: Principal = Depends(current_principal),
) -> dict:
    """Số liệu của khoảng, tính trên số đo gốc. volume_m3 = Σ (lưu lượng thuận trung bình khung 15 phút × 0,25 giờ)."""
    start, end = open_range(start, end)
    require_meter(p, meter_code)
    return fetch_one(
        f"""WITH f AS (
                SELECT date_bin('15 minutes'::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz) AS ts,
                       avg(b.flow_fwd) AS q
                FROM app.bulk_meter_scada b WHERE {_WHERE} GROUP BY 1)
            SELECT avg(b.flow_fwd) AS q_avg, min(b.flow_fwd) AS q_min, max(b.flow_fwd) AS q_max,
                   max(b.flow_rev) AS q_rev_max,
                   avg(b.pressure) AS p_avg, min(b.pressure) AS p_min, max(b.pressure) AS p_max,
                   (array_agg(b.measured_at ORDER BY b.pressure, b.measured_at)
                       FILTER (WHERE b.pressure IS NOT NULL))[1] AS p_min_at,
                   (array_agg(b.measured_at ORDER BY b.pressure DESC, b.measured_at)
                       FILTER (WHERE b.pressure IS NOT NULL))[1] AS p_max_at,
                   (SELECT sum(q) * 0.25 FROM f) AS volume_m3, count(*) AS n
            FROM app.bulk_meter_scada b WHERE {_WHERE}""",
        {"cid": p.company_id, "code": meter_code, "f": start, "t": end},
    ) or {}


@router.get("/meters/{meter_code}/readings/raw")
def get_raw_readings(
    meter_code: str,
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
    p: Principal = Depends(current_principal),
) -> dict:
    """Số đo gốc, mới nhất trước, chia trang (bảng lịch sử)."""
    start, end = open_range(start, end)
    require_meter(p, meter_code)
    params = {"cid": p.company_id, "code": meter_code, "f": start, "t": end, "o": offset, "l": limit}
    total = fetch_one(f"SELECT count(*) AS n FROM app.bulk_meter_scada b WHERE {_WHERE}", params)
    rows = fetch_all(
        f"""SELECT b.measured_at, b.flow_fwd, b.flow_rev, b.pressure FROM app.bulk_meter_scada b
            WHERE {_WHERE} ORDER BY b.measured_at DESC OFFSET %(o)s LIMIT %(l)s""",
        params,
    )
    return {"total": total["n"] if total else 0, "rows": rows}


@router.get("/meters/{meter_code}/readings/export")
def export_readings(
    meter_code: str,
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    p: Principal = Depends(current_principal),
) -> Response:
    """Tệp Excel số đo gốc trong khoảng, cũ trước."""
    start, end = open_range(start, end)
    m = require_meter(p, meter_code)
    rows = fetch_all(
        f"""SELECT b.measured_at, b.flow_fwd, b.flow_rev, b.pressure FROM app.bulk_meter_scada b
            WHERE {_WHERE} ORDER BY b.measured_at""",
        {"cid": p.company_id, "code": meter_code, "f": start, "t": end},
    )
    data = build_xlsx(
        m["name"] or meter_code,
        ["Thời điểm", "Lưu lượng thuận (m³/h)", "Lưu lượng nghịch (m³/h)", "Áp lực (m)"],
        ((r["measured_at"].astimezone(VN).replace(tzinfo=None), r["flow_fwd"], r["flow_rev"], r["pressure"])
         for r in rows),
        [18, 22, 22, 12],
    )
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", meter_code)
    name = f"{safe}_{start:%Y%m%d}-{end:%Y%m%d}.xlsx"
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
