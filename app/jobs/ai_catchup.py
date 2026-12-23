"""Đọc bù kết quả AI còn sót cho mọi công ty đang hoạt động, đầu mỗi vòng, trước khi báo AI khung mới.

Lỡ tin run-finished của AI thì vòng này đọc bù (đọc theo seq, xem app/services/gom.py)."""

import logging

from app.db.pool import fetch_all
from app.services.gom import gom_company

log = logging.getLogger("worker.ai_catchup")


def run_all() -> None:
    for c in fetch_all("SELECT company_id, code FROM app.companies WHERE is_active ORDER BY code"):
        try:
            gom_company(c["company_id"])
        except Exception:
            log.exception("%s: lỗi khi đọc kết quả AI", c["code"])
