"""Cấu hình đọc từ biến môi trường; chạy ở máy thì đọc thêm tệp `.env` (không đưa vào git).

Không ghi khoá, mật khẩu vào mã nguồn. Khoá eKMap của từng công ty nằm ở biến môi trường có tên
ghi trong `companies.ekmap_api_key_env` (ví dụ EKMAP_KEY_HANOI).
"""

import os
from functools import lru_cache

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo
from pydantic_settings import BaseSettings, SettingsConfigDict

TZ = "Asia/Ho_Chi_Minh"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    PROJECT_NAME: str = "EOV LeakDetect Backend API"
    APP_VERSION: str = "0.2.0"
    API_V1_STR: str = "/v1/leakdetect"
    ENVIRONMENT: str = "development"

    # DB: một tài khoản ghi schema app và đọc schema ai (trên máy chủ chung: được cấp quyền của be_reader).
    DB_HOST: str = "127.0.0.1"
    DB_PORT: int = 5432
    DB_NAME: str = "leakdetect"
    DB_USER: str = "leak"
    DB_PASSWORD: str = ""
    DB_POOL_SIZE: int = 5

    # Đăng nhập: JWT ký HS256, để trong cookie httpOnly.
    SECRET_KEY: str = ""
    JWT_HOURS: int = 12
    SESSION_COOKIE: str = "ld_session"
    COOKIE_SECURE: bool = False

    # Cổng nhận tin AI (POST /api/ai/run-finished): khoá AI gửi trong X-API-KEY.
    AI_CALLBACK_KEY: str = ""
    # Dịch vụ AI (POST /ai/v1/notify): địa chỉ và khoá ở .env.
    AI_SERVICE_URL: str = ""
    AI_API_KEY: str = ""
    AI_TIMEOUT_SECONDS: int = 10
    # false: tạm không báo AI có số mới và không gom kết quả AI thành cảnh báo (ví dụ lúc AI đang thay số).
    # Mốc đã báo, đã đọc giữ nguyên; bật lại thì làm tiếp từ đó.
    AI_SYNC_ENABLED: bool = True

    # Việc nền
    INGEST_INTERVAL_SECONDS: int = 300  # việc nền 1 chạy 5 phút một lần, 24/7
    INGEST_FIRST_DAYS: int = 365  # (đồng hồ, thông số) chưa có điểm nào: lần đầu lấy lùi bao nhiêu ngày
    INGEST_BACKFILL_DAYS: int = 7  # đã hỏi lần đầu mà eKMap không có số: các vòng sau hỏi lùi bao nhiêu ngày
    INGEST_CHUNK_HOURS: int = 720  # mỗi lời gọi /history lấy tối đa bao nhiêu giờ (eKMap cho tối đa 31 ngày)
    EKMAP_TIMEOUT_SECONDS: int = 30
    METER_NO_DATA_MINUTES: int = 60  # quá 1 giờ không có số = "Mất tín hiệu"

    # Ảnh hiện trường: lưu MinIO (deploy/minio), DB giữ khoá (field_reports.photo_urls).
    MINIO_ENDPOINT: str = ""
    MINIO_ACCESS_KEY: str = ""
    MINIO_SECRET_KEY: str = ""
    MINIO_BUCKET: str = "report"
    MINIO_SECURE: bool = True
    PHOTO_MAX_BYTES: int = 10 * 1024 * 1024
    PHOTO_MAX_COUNT: int = 10

    @property
    def db_conninfo(self) -> str:
        return make_conninfo(
            host=self.DB_HOST,
            port=self.DB_PORT,
            dbname=self.DB_NAME,
            user=self.DB_USER,
            password=self.DB_PASSWORD,
            options=f"-c timezone={TZ}",
            connect_timeout=5,
            application_name="leakdetect-be",
        )


@lru_cache
def get_settings() -> Settings:
    # Nạp .env vào os.environ (không ghi đè biến đã có) để đọc được khoá eKMap theo tên biến.
    load_dotenv(".env", override=False)
    return Settings()


def ekmap_api_key(env_name: str | None) -> str | None:
    """Khoá eKMap của một công ty, đọc từ biến môi trường có tên `env_name`."""
    if not env_name:
        return None
    return os.environ.get(env_name) or None
