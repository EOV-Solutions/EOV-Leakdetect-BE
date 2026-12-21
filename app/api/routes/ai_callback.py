"""Cổng nhận tin AI (thiết kế Phần 3, ③): POST /api/ai/run-finished. Gắn ở gốc, KHÔNG nằm dưới /v1/leakdetect.

Gói B làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["ai"])
