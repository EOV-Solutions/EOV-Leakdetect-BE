"""Quản trị người dùng: GET/POST /users, PUT/DELETE /users/{user_id}, PUT /users/{user_id}/team.

Gói B làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["users"])
