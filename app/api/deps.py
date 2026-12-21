"""Phụ thuộc dùng chung của API: người gọi, công ty, vai.

Mọi API nghiệp vụ nhận `Principal` và lọc theo `p.company_id`. Không bao giờ nhận company_id từ FE.
Vai (thiết kế Phần 7, "Ai được làm gì"):
  - operator (điều hành viên): mọi việc trên web, kể cả quản trị.
  - field (hiện trường): chỉ cảnh báo đang giao cho đội mình; gửi, sửa kết quả hiện trường.
  - system_admin (quản trị hệ thống, đội phát triển): không thuộc công ty; chỉ dùng /system/*.
"""

from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, Request

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import read_token
from app.db.pool import fetch_one


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    company_id: UUID | None  # None: quản trị hệ thống
    email: str
    full_name: str
    role: str  # 'operator' | 'field' | 'system_admin'
    team_id: UUID | None
    team_name: str | None
    company_name: str | None

    @property
    def is_operator(self) -> bool:
        return self.role == "operator"

    @property
    def is_field(self) -> bool:
        return self.role == "field"

    @property
    def is_system_admin(self) -> bool:
        return self.role == "system_admin"


_USER_SQL = """
SELECT u.user_id, u.company_id, u.email, u.full_name, u.role, u.team_id, u.token_version,
       t.name AS team_name, c.name AS company_name
FROM app.users u
LEFT JOIN app.companies c ON c.company_id = u.company_id
LEFT JOIN app.teams t ON t.team_id = u.team_id AND t.deleted_at IS NULL
WHERE u.user_id = %(uid)s AND u.company_id IS NOT DISTINCT FROM %(cid)s::uuid
  AND u.is_active AND u.deleted_at IS NULL
  AND (u.company_id IS NULL OR c.is_active)
"""


def _token_from(request: Request) -> str | None:
    token = request.cookies.get(get_settings().SESSION_COOKIE)
    if token:
        return token
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


def current_user(request: Request) -> Principal:
    """Người gọi từ cookie (hoặc Authorization: Bearer), mọi vai kể cả quản trị hệ thống. Hỏng ở bước nào cũng 401."""
    token = _token_from(request)
    claims = read_token(token) if token else None
    if not claims:
        raise AppError(401, "not_authenticated")
    try:
        uid, cid = UUID(claims["sub"]), (UUID(claims["cid"]) if claims["cid"] else None)
    except (TypeError, ValueError):
        raise AppError(401, "not_authenticated")
    row = fetch_one(_USER_SQL, {"uid": uid, "cid": cid})
    if row is None or row["token_version"] != claims["tv"]:
        raise AppError(401, "not_authenticated")
    return Principal(
        user_id=row["user_id"],
        company_id=row["company_id"],
        email=row["email"],
        full_name=row["full_name"],
        role=row["role"],
        team_id=row["team_id"] if row["team_name"] is not None else None,
        team_name=row["team_name"],
        company_name=row["company_name"],
    )


def current_principal(p: Principal = Depends(current_user)) -> Principal:
    """Người dùng của một công ty (operator, field). Quản trị hệ thống không dùng API nghiệp vụ: 403."""
    if p.company_id is None:
        raise AppError(403, "forbidden")
    return p


def require_system_admin(p: Principal = Depends(current_user)) -> Principal:
    if not p.is_system_admin:
        raise AppError(403, "forbidden")
    return p


def require_operator(p: Principal = Depends(current_principal)) -> Principal:
    if not p.is_operator:
        raise AppError(403, "forbidden")
    return p


def require_field(p: Principal = Depends(current_principal)) -> Principal:
    if not p.is_field:
        raise AppError(403, "forbidden")
    return p
