"""Nhật ký vận hành: GET/POST /op-logs, GET/PUT /op-logs/{id}, POST /op-logs/{id}/cancel.

Gói C làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["op_logs"])
