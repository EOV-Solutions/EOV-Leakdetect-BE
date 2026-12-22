"""Ảnh hiện trường: kiểm loại, kích thước, số ảnh; lưu lên MinIO (S3, ký SigV4 bằng thư viện chuẩn + httpx).

Xếp theo kết quả hiện trường: bucket "report" / {report_id} / {ngày giờ VN}-{số thứ tự}-{mã}.{ext}, ví dụ
report/0f3c…/20261222-113512-01-9a4f.jpg. Bucket không công khai: DB (field_reports.photo_urls) giữ khoá
"{report_id}/{tên}", API trả đường dẫn của BE (photo_url), BE kiểm quyền rồi đọc ảnh từ MinIO.
Chưa cấu hình MINIO_* mà có ảnh: lỗi photo_storage_unavailable, không lưu gì.
"""

import hashlib
import hmac
import logging
import secrets
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from fastapi import UploadFile

from app.core.config import get_settings
from app.core.errors import AppError

log = logging.getLogger(__name__)

VN = ZoneInfo("Asia/Ho_Chi_Minh")
REGION = "us-east-1"  # vùng mặc định của MinIO
_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"}
_MIME = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "heic": "image/heic"}

_transport: httpx.BaseTransport | None = None  # chỉ test đặt


def _ext(data: bytes) -> str | None:
    """Loại ảnh theo chữ ký tệp (không tin content_type gửi lên)."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp" and data[8:12] in _HEIC_BRANDS:
        return "heic"
    return None


def read_photos(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    """[(đuôi tệp, nội dung)] sau khi kiểm; có ảnh mà chưa có nơi lưu thì báo lỗi."""
    s = get_settings()
    if len(files) > s.PHOTO_MAX_COUNT:
        raise AppError(422, "too_many_photos")
    out = []
    for f in files:
        data = f.file.read(s.PHOTO_MAX_BYTES + 1)
        if len(data) > s.PHOTO_MAX_BYTES:
            raise AppError(413, "photo_too_large")
        ext = _ext(data)
        if ext is None:
            raise AppError(415, "photo_type")
        out.append((ext, data))
    if out and not (s.MINIO_ENDPOINT and s.MINIO_ACCESS_KEY and s.MINIO_SECRET_KEY):
        raise AppError(503, "photo_storage_unavailable")
    return out


def sign_v4(method: str, url: str, headers: dict[str, str], payload: bytes, access_key: str, secret_key: str,
            now: datetime, region: str = REGION) -> dict[str, str]:
    """Thêm x-amz-date, x-amz-content-sha256, Authorization (AWS Signature Version 4, dịch vụ s3)."""
    u = urlsplit(url)
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    digest = hashlib.sha256(payload).hexdigest()
    h = {**{k.lower(): v for k, v in headers.items()}, "host": u.netloc, "x-amz-date": stamp,
         "x-amz-content-sha256": digest}
    signed = ";".join(sorted(h))
    canonical = "\n".join([method, u.path, u.query, *(f"{k}:{h[k].strip()}" for k in sorted(h)), "", signed, digest])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = f"AWS4{secret_key}".encode()
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    h["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={sig}"
    return h


def _send(method: str, key: str, data: bytes = b"", content_type: str | None = None) -> bytes:
    s = get_settings()
    url = f"{'https' if s.MINIO_SECURE else 'http'}://{s.MINIO_ENDPOINT}{quote(f'/{s.MINIO_BUCKET}/{key}')}"
    headers = sign_v4(method, url, {"content-type": content_type} if content_type else {}, data,
                      s.MINIO_ACCESS_KEY, s.MINIO_SECRET_KEY, datetime.now(UTC))
    with httpx.Client(timeout=30, transport=_transport) as c:
        r = c.request(method, url, content=data, headers=headers)
        r.raise_for_status()
        return r.content


def upload(report_id: UUID, photos: list[tuple[str, bytes]]) -> list[str]:
    """Gửi mọi ảnh lên MinIO, trả khoá. Một ảnh lỗi thì gỡ các ảnh đã gửi và báo lỗi."""
    keys: list[str] = []
    stamp = datetime.now(VN).strftime("%Y%m%d-%H%M%S")
    try:
        for i, (ext, data) in enumerate(photos, 1):
            key = f"{report_id}/{stamp}-{i:02d}-{secrets.token_hex(2)}.{ext}"
            _send("PUT", key, data, _MIME[ext])
            keys.append(key)
    except httpx.HTTPError as e:
        log.error("Không lưu được ảnh lên MinIO: %s", type(e).__name__)
        remove(keys)
        raise AppError(503, "photo_storage_unavailable")
    return keys


def remove(keys: list[str]) -> None:
    """Gỡ ảnh khỏi MinIO; lỗi chỉ ghi log (ảnh thừa không ảnh hưởng dữ liệu)."""
    for key in keys:
        try:
            _send("DELETE", key)
        except httpx.HTTPError as e:
            log.warning("Không gỡ được ảnh khỏi MinIO: %s", type(e).__name__)


def read(key: str) -> tuple[bytes, str]:
    """(nội dung, loại) của một ảnh; khoá phải lấy từ DB."""
    try:
        return _send("GET", key), _MIME.get(key.rsplit(".", 1)[-1], "application/octet-stream")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise AppError(404, "photo_not_found")
        log.error("Không đọc được ảnh từ MinIO: %s", e.response.status_code)
    except httpx.HTTPError as e:
        log.error("Không đọc được ảnh từ MinIO: %s", type(e).__name__)
    raise AppError(503, "photo_read_failed")


def photo_url(key: str) -> str:
    """Đường dẫn ảnh cho FE: GET /field-reports/{report_id}/photos/{tên}."""
    rid, name = key.split("/", 1)
    return f"{get_settings().API_V1_STR}/field-reports/{rid}/photos/{name}"
