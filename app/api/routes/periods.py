"""Kết quả theo khung giờ trong ngày: GET /periods. Đọc nguyên ai.period_summary của AI, app không tự tính."""

from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query

from app.api.deps import Principal, current_principal
from app.api.routes.series import resolve_target
from app.api.scope import VN
from app.db.pool import fetch_all

router = APIRouter(tags=["series"])

# Mọi khung chạm vào ngày hỏi: khung qua nửa đêm của ngày trước cũng có, để tô đủ 24 giờ.
_SQL = """
SELECT period, period_name, period_start, period_end, normal, lower, upper, value,
       deviation_pct, anomaly_minutes, status, note
FROM ai.period_summary
WHERE company_id = %(cid)s AND quantity = %(q)s AND period_start < %(t)s AND period_end > %(f)s
  AND {target}
ORDER BY period_start
"""


@router.get("/periods")
def list_periods(
    day: date = Query(alias="date"),
    meter_code: str | None = None,
    dma_id: UUID | None = None,
    quantity: Literal["flow", "pressure"] = "flow",
    p: Principal = Depends(current_principal),
) -> list[dict]:
    target, code = resolve_target(p, meter_code, dma_id, quantity)
    start = datetime.combine(day, time(), VN)
    params = {"cid": p.company_id, "code": code, "dma": dma_id, "q": quantity, "f": start, "t": start + timedelta(days=1)}
    try:
        rows = fetch_all(_SQL.format(target=target), params)
    except psycopg.errors.UndefinedTable:
        return []  # AI chưa tạo bảng
    if code:  # chuỗi một đồng hồ: mức dưới có thể âm, lưu lượng và áp lực thì không (như /series)
        for r in rows:
            if r["lower"] is not None and r["lower"] < 0:
                r["lower"] = 0.0
    return rows
