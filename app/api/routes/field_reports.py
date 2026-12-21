"""Kết quả hiện trường + ảnh: POST /alerts/{id}/field-reports, PUT /field-reports/{id}. Ảnh lưu MinIO, field_reports.photo_urls giữ URL.

Gói C làm. Đặc tả: API.md; kế hoạch: KE_HOACH_BE.md.
"""

from fastapi import APIRouter

router = APIRouter(tags=["field_reports"])
