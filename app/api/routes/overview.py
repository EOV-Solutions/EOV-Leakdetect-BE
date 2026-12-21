"""Tổng quan: GET /overview, GET /ai/status (Phân tích tới hh:mm).

Gói B làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["overview"])
