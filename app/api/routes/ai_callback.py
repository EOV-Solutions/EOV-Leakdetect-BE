"""Cổng nhận tin AI: POST /api/ai/run-finished. Gắn ở gốc, KHÔNG nằm dưới /v1/leakdetect. Đặc tả: API.md mục 9."""

import hmac
import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.pool import fetch_one
from app.services.gom import gom_company

log = logging.getLogger("ai_callback")
router = APIRouter(tags=["ai"])


class RunFinishedIn(BaseModel):
    company_id: UUID
    run_id: int
    seq: int
    status: Literal["SUCCEEDED", "PARTIAL", "FAILED"]
    data_until: datetime


def require_ai_key(x_api_key: str | None = Header(default=None)) -> None:
    key = get_settings().AI_CALLBACK_KEY
    if not key:
        log.error("Chưa cấu hình AI_CALLBACK_KEY: từ chối mọi tin của AI")
    if not key or not x_api_key or not hmac.compare_digest(x_api_key.encode(), key.encode()):
        raise AppError(401, "invalid_api_key")


def _gom(company_id: UUID) -> None:
    try:
        gom_company(company_id)
    except Exception:  # việc nền đọc bù ở vòng sau
        log.exception("%s: lỗi khi đọc kết quả AI", company_id)


@router.post("/api/ai/run-finished", dependencies=[Depends(require_ai_key)])
def run_finished(body: RunFinishedIn, tasks: BackgroundTasks) -> dict:
    if not fetch_one("SELECT 1 AS ok FROM app.companies WHERE company_id = %s", (body.company_id,)):
        raise AppError(404, "company_not_found")
    log.info("AI xong lần chạy %s (seq %s, %s) của %s, số đo tới %s", body.run_id, body.seq, body.status,
             body.company_id, body.data_until.isoformat())
    if not get_settings().AI_SYNC_ENABLED:
        log.warning("AI_SYNC_ENABLED=false: đã nhận tin lần chạy %s nhưng không gom", body.run_id)
    elif body.status != "FAILED":
        tasks.add_task(_gom, body.company_id)
    return {"received": True}
