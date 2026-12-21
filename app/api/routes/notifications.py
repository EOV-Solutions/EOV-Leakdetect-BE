"""Thông báo trong app: GET /notifications, POST /notifications/read-all, POST /notifications/{id}/read.

Gói B làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["notifications"])
