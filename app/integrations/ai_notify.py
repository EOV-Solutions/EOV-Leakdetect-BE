"""Báo AI "đã có số đo tới T": POST {AI_SERVICE_URL}/ai/v1/notify (hợp đồng mục 2.1, tài liệu AI 22/12 mục 6).

companies.ai_notified_until chỉ đổi khi AI đã nhận. Báo chưa được thì vòng việc nền sau báo lại
(pending: số đo đã đi trước mốc đã báo). Gửi lại cùng mốc là an toàn: AI trả run_id cũ, không chạy lại.
Khoá chỉ nằm ở header; không ghi vào log hay câu báo lỗi.
"""

import logging
from datetime import datetime
from uuid import UUID

import httpx

from app.core.config import get_settings
from app.db.pool import transaction
from app.integrations.ekmap import VN

log = logging.getLogger("worker.ai_notify")


class AiNotifyError(Exception):
    """Không báo được AI. Câu báo không chứa khoá."""


def notify_new_data(company_id: UUID, data_until: datetime, *, transport: httpx.BaseTransport | None = None) -> bool:
    """data_until: đầu khung 15 phút gần nhất đã kết thúc và đã có số.

    True: AI đã nhận. False: AI đang bảo trì (503). Lỗi khác, thiếu cấu hình: AiNotifyError."""
    s = get_settings()
    missing = [k for k in ("AI_SERVICE_URL", "AI_API_KEY") if not getattr(s, k)]
    if missing:
        raise AiNotifyError(f"Chưa cấu hình {', '.join(missing)}")
    until = data_until.astimezone(VN)
    try:
        with httpx.Client(timeout=s.AI_TIMEOUT_SECONDS, transport=transport) as client:
            r = client.post(
                f"{s.AI_SERVICE_URL.rstrip('/')}/ai/v1/notify",
                headers={"X-API-KEY": s.AI_API_KEY},
                json={"company_id": str(company_id), "data_until": until.isoformat()},
            )
    except httpx.HTTPError as e:
        raise AiNotifyError(f"Dịch vụ AI không trả lời ({type(e).__name__})") from None
    if r.status_code == 503:
        log.info("%s: dịch vụ AI đang bảo trì", company_id)
        return False
    if not r.is_success:
        raise AiNotifyError(f"Dịch vụ AI trả mã {r.status_code}")
    with transaction() as conn:
        conn.execute(
            """UPDATE app.companies SET ai_notified_until = greatest(ai_notified_until, %s), updated_at = now()
               WHERE company_id = %s""",
            (until, company_id),
        )
    log.info("%s: đã báo AI có số đo tới %s", company_id, until.isoformat())
    return True
