"""Báo AI "đã có số đo tới T": POST {AI_SERVICE_URL}/ai/v1/notify (hợp đồng mục 2.1, tài liệu AI 22/12 mục 6).

Báo khung nào, chờ và gom ra sao: app/jobs/ai_sync.py. companies.ai_notified_until là khung báo gần nhất đã được
AI nhận, chỉ để xem (GET /ai/status). Gửi lại cùng mốc là an toàn: AI trả run_id cũ, không chạy lại.
Khoá chỉ nằm ở header; không ghi vào log hay câu báo lỗi.
"""

from datetime import datetime
from uuid import UUID

import httpx

from app.core.config import get_settings
from app.db.pool import transaction
from app.integrations.ekmap import VN


class AiNotifyError(Exception):
    """Không báo được AI. Câu báo không chứa khoá."""


def notify_new_data(company_id: UUID, data_until: datetime, *, transport: httpx.BaseTransport | None = None) -> int | None:
    """data_until: đầu khung 15 phút đã kết thúc và đã có số.

    Trả run_id AI cấp cho khung này; None: AI đang bảo trì (503). Lỗi khác, thiếu cấu hình: AiNotifyError."""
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
        return None
    if not r.is_success:
        raise AiNotifyError(f"Dịch vụ AI trả mã {r.status_code}")
    try:
        run_id = int(r.json()["run_id"])
    except (ValueError, KeyError, TypeError):
        raise AiNotifyError(f"Dịch vụ AI trả mã {r.status_code} nhưng không có run_id") from None
    with transaction() as conn:
        conn.execute(
            "UPDATE app.companies SET ai_notified_until = %s, updated_at = now() WHERE company_id = %s",
            (until, company_id),
        )
    return run_id
