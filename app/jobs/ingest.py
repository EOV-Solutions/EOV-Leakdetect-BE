"""Việc nền 1: lấy số đo từ eKMap (5 phút một lần, 24/7). Gói A làm."""

from datetime import datetime
from uuid import UUID


def run_all() -> list[tuple[UUID, datetime]]:
    """Chạy một vòng cho mọi công ty đang hoạt động có cấu hình eKMap.

    Trả [(company_id, data_until)] của các công ty vừa có điểm đo MỚI vào DB
    (data_until = đầu khung 15 phút mới nhất đã có số). Công ty không có điểm mới thì không có trong danh sách.
    Lỗi của một công ty / một cặp (đồng hồ, thông số) không làm dừng phần còn lại.

    Mốc lấy tiếp của mỗi (đồng hồ, thông số) = max(measured_at) của đồng hồ đó trong app.bulk_meter_scada
    với cột thông số đó có số (một thông số lỗi không kéo mốc của thông số khác); chưa có thì lùi
    INGEST_BACKFILL_DAYS. Không có bảng mốc riêng. Ghi bằng shared_sql.READING_UPSERT_SQL; gom các thông số
    cùng thời điểm thành một dòng. Có điểm mới: cập nhật meters.last_reading_at (mọi dòng cùng meter_code)
    và companies.readings_until.
    """
    raise NotImplementedError
