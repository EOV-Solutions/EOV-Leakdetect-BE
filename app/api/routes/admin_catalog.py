"""Quản trị danh mục: vùng (/admin/dmas) và đồng hồ – vùng (/admin/meters: mỗi dòng một cặp đồng hồ–vùng, chiều, hiệu lực).

Gói A làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["admin"])
