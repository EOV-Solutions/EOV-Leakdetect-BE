"""Tổng quan và tình trạng phân tích: GET /overview[/compare|/dma-days|/dma-nights|/meter-pressure|/usual], GET /ai/status. Đặc tả: API.md mục 8."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps import Principal, require_operator
from app.core.config import TZ
from app.db.pool import fetch_all, fetch_one
from app.services.ai_daily import dma_days, meter_pressure_days
from app.services.network import MAX_LINES, against_usual, compare_series, dma_nights
from app.services.shared_sql import DMA_STATUS_SQL, LINK_CURRENT, OVERDUE_EXPR, last_reading_lateral, sending_expr

router = APIRouter(tags=["overview"])

_ALERTS = f"""
SELECT count(*) FILTER (WHERE a.state <> 'closed')::int AS open,
       count(*) FILTER (WHERE a.state = 'unassigned')::int AS unassigned,
       count(*) FILTER (WHERE a.state = 'assigned')::int AS assigned,
       count(*) FILTER (WHERE a.state <> 'closed' AND a.flag_close_suggested)::int AS close_suggested,
       count(*) FILTER (WHERE {OVERDUE_EXPR})::int AS overdue,
       count(*) FILTER (WHERE a.state = 'closed')::int AS closed
FROM app.alerts a WHERE a.company_id = %(cid)s
"""

_DMAS = f"""
SELECT count(*)::int AS total,
       count(*) FILTER (WHERE x.map_status = 'leak')::int AS leak,
       count(*) FILTER (WHERE x.map_status = 'insufficient')::int AS insufficient,
       count(*) FILTER (WHERE x.map_status = 'normal')::int AS normal
FROM ({DMA_STATUS_SQL}) x WHERE x.is_active
"""

_METERS = f"""
SELECT count(*)::int AS total,
       count(*) FILTER (WHERE x.sending = 'ok')::int AS sending,
       count(*) FILTER (WHERE x.sending = 'ok' AND x.with_open_alert)::int AS leak,
       count(*) FILTER (WHERE x.sending = 'no_data')::int AS no_data,
       count(*) FILTER (WHERE x.with_open_alert)::int AS with_open_alert
FROM (
    SELECT m.meter_code, {sending_expr("lr.at")} AS sending,
           EXISTS (SELECT 1 FROM app.meters l
                   JOIN app.alerts a ON a.company_id = l.company_id AND a.dma_id = l.dma_id AND a.state <> 'closed'
                   WHERE l.company_id = m.company_id AND l.meter_code = m.meter_code AND {LINK_CURRENT}
                  ) AS with_open_alert
    FROM (SELECT DISTINCT company_id, meter_code FROM app.meters WHERE company_id = %(cid)s AND is_active) m
    {last_reading_lateral("m", "lr")}
) x
"""

_BY_MONTH = f"""
WITH months AS (
    SELECT (date_trunc('month', now() AT TIME ZONE '{TZ}') - make_interval(months => g)) AS m
    FROM generate_series(0, %(months)s::int - 1) g
)
SELECT to_char(months.m, 'YYYY-MM') AS month,
       (SELECT count(*) FROM app.alerts a WHERE a.company_id = %(cid)s
          AND a.alerted_at >= months.m AT TIME ZONE '{TZ}'
          AND a.alerted_at < (months.m + interval '1 month') AT TIME ZONE '{TZ}')::int AS opened,
       (SELECT count(*) FROM app.alerts a WHERE a.company_id = %(cid)s
          AND a.closed_at >= months.m AT TIME ZONE '{TZ}'
          AND a.closed_at < (months.m + interval '1 month') AT TIME ZONE '{TZ}')::int AS closed
FROM months ORDER BY months.m
"""

# Mốc số đo mới nhất trong các lần chạy AI mà app đã đọc.
_ANALYSED = """
SELECT max(r.data_until) AS at FROM ai.run r JOIN app.companies c ON c.company_id = r.company_id
WHERE r.company_id = %(cid)s AND r.status IN ('SUCCEEDED', 'PARTIAL') AND r.seq <= c.ai_read_seq
"""


@router.get("/overview")
def get_overview(months: int = Query(6, ge=1, le=24), p: Principal = Depends(require_operator)) -> dict:
    q = {"cid": p.company_id, "months": months}
    return {
        "alerts": fetch_one(_ALERTS, q),
        "dmas": fetch_one(_DMAS, q),
        "meters": fetch_one(_METERS, q),
        "by_month": fetch_all(_BY_MONTH, q),
        "analysed_until": fetch_one(_ANALYSED, q)["at"],
    }


@router.get("/overview/compare")
def get_compare(
    days: Literal["1", "7", "30"] = "7",
    dma_id: Annotated[list[UUID], Query(max_length=MAX_LINES)] = [],  # noqa: B006
    meter_code: Annotated[list[str], Query(max_length=MAX_LINES)] = [],  # noqa: B006
    p: Principal = Depends(require_operator),
) -> dict:
    return compare_series(p.company_id, int(days), dma_id, meter_code)


@router.get("/overview/dma-nights")
def get_dma_nights(nights: int = Query(14, ge=8, le=60), p: Principal = Depends(require_operator)) -> dict:
    return dma_nights(p.company_id, nights)


@router.get("/overview/dma-days")
def get_dma_days(days: int = Query(14, ge=1, le=60), p: Principal = Depends(require_operator)) -> dict:
    return dma_days(p.company_id, days)


@router.get("/overview/meter-pressure")
def get_meter_pressure(days: int = Query(14, ge=1, le=60), p: Principal = Depends(require_operator)) -> dict:
    return meter_pressure_days(p.company_id, days)


@router.get("/overview/usual")
def get_against_usual(
    of: Literal["dma_flow", "meter_flow", "meter_pressure"],
    days: Literal["1", "7", "30"] = "7",
    p: Principal = Depends(require_operator),
) -> dict:
    return against_usual(p.company_id, int(days), of)


@router.get("/ai/status")
def get_ai_status(p: Principal = Depends(require_operator)) -> dict:
    q = {"cid": p.company_id}
    return fetch_one(
        f"""SELECT an.at AS analysed_until, r.finished_at AS last_run_finished_at, r.status AS last_run_status,
                   floor(extract(epoch FROM now() - an.at) / 60)::int AS lag_minutes,
                   c.ai_read_seq, c.readings_until, c.ai_notified_until
            FROM app.companies c
            CROSS JOIN ({_ANALYSED}) an
            LEFT JOIN LATERAL (SELECT finished_at, status FROM ai.run
                               WHERE company_id = c.company_id AND seq IS NOT NULL
                               ORDER BY seq DESC LIMIT 1) r ON true
            WHERE c.company_id = %(cid)s""",
        q,
    )
