"""Việc nền 2: báo AI "đã có số đo tới T" (POST /ai/v1/notify). Gói B làm.

Hiện đội AI chưa có cổng: chỉ ghi logger (mức INFO) và companies.ai_notified_until.
Khi có AI_SERVICE_URL thì gọi thật (hợp đồng mục 2.1).
"""

from datetime import datetime
from uuid import UUID


def notify_new_data(company_id: UUID, data_until: datetime) -> None:
    raise NotImplementedError
