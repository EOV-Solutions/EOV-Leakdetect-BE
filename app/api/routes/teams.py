"""Quản trị đội hiện trường: GET/POST /teams, PUT/DELETE /teams/{team_id}.

Gói B làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["teams"])
