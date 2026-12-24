"""Vùng: GET /dmas, GET /dmas/{dma_id}, GET /dmas/{dma_id}/balance. Đặc tả: API.md mục 3."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps import Principal, current_principal
from app.api.scope import open_range, visible_dma_ids
from app.core.errors import AppError
from app.db.pool import fetch_all
from app.schemas.common import alert_no
from app.services import balance
from app.services.shared_sql import DMA_STATUS_SQL

router = APIRouter(tags=["dmas"])

_SQL = f"""
SELECT x.* FROM ({DMA_STATUS_SQL}) x
WHERE x.is_active
  AND (%(ids)s::uuid[] IS NULL OR x.dma_id = ANY(%(ids)s::uuid[]))
  AND (%(one)s::uuid IS NULL OR x.dma_id = %(one)s::uuid)
ORDER BY x.name
"""


def dma_out(r: dict) -> dict:
    return {
        "dma_id": r["dma_id"],
        "name": r["name"],
        "map_status": r["map_status"],
        "insufficient_reason": r["insufficient_reason"],
        "analysed_until": r["analysed_until"],
        "meter_count": r["meter_count"],
        "open_alert_id": r["open_alert_id"],
        "open_alert_no": alert_no(r["alert_prefix"], r["open_alert_seq"]) if r["open_alert_seq"] else None,
    }


def list_dma_rows(p: Principal, one: UUID | None = None) -> list[dict]:
    return fetch_all(_SQL, {"cid": p.company_id, "ids": visible_dma_ids(p), "one": one})


@router.get("/dmas")
def list_dmas(p: Principal = Depends(current_principal)) -> list[dict]:
    return [dma_out(r) for r in list_dma_rows(p)]


@router.get("/dmas/{dma_id}")
def get_dma(dma_id: UUID, p: Principal = Depends(current_principal)) -> dict:
    rows = list_dma_rows(p, dma_id)
    if not rows:
        raise AppError(404, "dma_not_found")
    return dma_out(rows[0])


@router.get("/dmas/{dma_id}/balance")
def get_dma_balance(
    dma_id: UUID, start: datetime = Query(alias="from"), end: datetime = Query(alias="to"),
    p: Principal = Depends(current_principal),
) -> dict:
    if not list_dma_rows(p, dma_id):
        raise AppError(404, "dma_not_found")
    return balance.dma_balance(p.company_id, dma_id, *open_range(start, end))
