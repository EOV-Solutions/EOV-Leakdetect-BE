"""Mật khẩu (bcrypt) và JWT đăng nhập (HS256, để trong cookie httpOnly)."""

from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.core.config import get_settings

MIN_PASSWORD = 8
MAX_PASSWORD_BYTES = 72  # bcrypt chỉ băm 72 byte UTF-8 đầu: dài hơn thì từ chối (422), không cắt


def password_too_long(password: str) -> bool:
    return len(password.encode("utf-8")) > MAX_PASSWORD_BYTES
_DUMMY = bcrypt.hashpw(b"leakdetect-dummy", bcrypt.gensalt())


def hash_password(password: str) -> str:
    if password_too_long(password):
        raise ValueError("password_too_long")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str | None) -> bool:
    """Tên đăng nhập không tồn tại vẫn chạy bcrypt để thời gian trả lời như nhau."""
    if not hashed or password_too_long(password):
        bcrypt.checkpw(password.encode()[:MAX_PASSWORD_BYTES], _DUMMY)
        return False
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        bcrypt.checkpw(password.encode(), _DUMMY)
        return False


def _secret() -> str:
    key = get_settings().SECRET_KEY
    if len(key) < 32:
        raise RuntimeError("SECRET_KEY chưa đặt hoặc quá ngắn (cần ít nhất 32 ký tự)")
    return key


def make_token(user_id: str, company_id: str | None, token_version: int) -> str:
    """company_id None (quản trị hệ thống) ghi cid = ""."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "cid": str(company_id) if company_id else "",
        "tv": token_version,
        "iat": now,
        "exp": now + timedelta(hours=get_settings().JWT_HOURS),
    }
    return jwt.encode(payload, _secret(), algorithm="HS256")


def read_token(token: str) -> dict | None:
    """Payload nếu token hợp lệ và chưa hết hạn, không thì None."""
    try:
        return jwt.decode(token, _secret(), algorithms=["HS256"], options={"require": ["sub", "cid", "tv", "exp"]})
    except jwt.PyJWTError:
        return None
