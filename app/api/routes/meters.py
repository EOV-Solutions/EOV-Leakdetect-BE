"""Đồng hồ tổng: GET /meters, GET /meters/{meter_code}, GET /meters/{meter_code}/readings. Đặc tả: API.md mục 3.

app.meters có một dòng cho mỗi cặp đồng hồ–vùng; API trả một phần tử cho mỗi đồng hồ, các cặp nằm ở `links`.
Đang gửi / Không gửi số, số cuối: đọc thẳng app.bulk_meter_scada.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps import Principal, current_principal
from app.api.scope import check_range, visible_dma_ids
from app.core.errors import AppError
from app.db.pool import fetch_all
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
       lq.v AS last_q, lp.v AS last_p, lk.links,
       EXISTS (SELECT 1 FROM ai.series s
               WHERE s.company_id = c.company_id AND s.meter_code = c.meter_code
                 AND s.is_anomaly AND s.ts >= now() - interval '48 hours') AS has_recent_anomaly
FROM codes c
CROSS JOIN LATERAL (
    SELECT m.name, m.monitored FROM app.meters m
    WHERE m.company_id = c.company_id AND m.meter_code = c.meter_code
    ORDER BY (m.valid_to IS NULL) DESC, m.valid_from DESC LIMIT 1
) h
{last_reading_lateral("c", "lr")}
LEFT JOIN LATERAL (
    SELECT b.flow_fwd AS v FROM app.bulk_meter_scada b
    WHERE b.company_id = c.company_id AND b.meter_code = c.meter_code AND b.flow_fwd IS NOT NULL
    ORDER BY b.measured_at DESC LIMIT 1
) lq ON true
LEFT JOIN LATERAL (
    SELECT b.pressure AS v FROM app.bulk_meter_scada b
    WHERE b.company_id = c.company_id AND b.meter_code = c.meter_code AND b.pressure IS NOT NULL
    ORDER BY b.measured_at DESC LIMIT 1
) lp ON true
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


@router.get("/meters/{meter_code}/readings")
def get_readings(
    meter_code: str,
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    start, end = check_range(start, end, 62)
    require_meter(p, meter_code)
    return fetch_all(
        f"""SELECT {FRAME} AS ts, avg(b.flow_fwd) AS q, avg(b.flow_rev) AS q_rev, avg(b.pressure) AS p
            FROM app.bulk_meter_scada b
            WHERE b.company_id = %(cid)s AND b.meter_code = %(code)s
              AND b.measured_at >= %(f)s AND b.measured_at < %(t)s
            GROUP BY 1 ORDER BY 1""",
        {"cid": p.company_id, "code": meter_code, "f": start, "t": end},
    )
