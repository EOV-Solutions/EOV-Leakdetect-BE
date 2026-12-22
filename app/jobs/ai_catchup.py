"""Việc nền 2 (phần đọc): đọc kết quả AI còn sót cho mọi công ty đang hoạt động.

Lỡ tin run-finished của AI thì vòng này đọc bù (đọc theo seq, xem app/services/gom.py)."""

import logging
from datetime import timedelta

from app.db.pool import fetch_all
from app.services.gom import gom_company

log = logging.getLogger("worker.ai_catchup")

AI_LATE = timedelta(hours=1)  # hợp đồng mục 8: AI chậm quá 1 giờ thì báo đội phát triển

_COMPANIES = """
SELECT c.company_id, c.code, c.ai_notified_until, r.data_until
FROM app.companies c
LEFT JOIN LATERAL (SELECT max(data_until) AS data_until FROM ai.run
                   WHERE company_id = c.company_id AND status IN ('SUCCEEDED', 'PARTIAL')) r ON true
WHERE c.is_active ORDER BY c.code
"""


def run_all() -> None:
    for c in fetch_all(_COMPANIES):
        try:
            gom_company(c["company_id"])
        except Exception:
            log.exception("%s: lỗi khi đọc kết quả AI", c["code"])
        # Đã báo AI có số tới T mà kết quả mới nhất còn cách T quá 1 giờ.
        if c["ai_notified_until"] and c["data_until"] and c["ai_notified_until"] - c["data_until"] > AI_LATE:
            log.warning("%s: AI chậm, mới phân tích tới %s, số đo đã báo tới %s", c["code"],
                        c["data_until"].isoformat(), c["ai_notified_until"].isoformat())
