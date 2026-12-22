"""Quản trị người dùng của công ty (chỉ operator). Đặc tả: API.md mục 7.

Không xoá cứng: xoá là deleted_at, lịch sử vẫn trỏ được. Đổi mật khẩu, đổi vai, khoá, xoá: phiên cũ hết hiệu lực.
"""

from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator

from app.api.deps import Principal, require_operator
from app.core.errors import AppError
from app.core.security import MIN_PASSWORD, hash_password, password_too_long
from app.db.pool import fetch_all, transaction
from app.schemas.common import EMAIL_PATTERN
from app.services.history import add_history

router = APIRouter(tags=["users"])


class UserIn(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL_PATTERN)
    full_name: str = Field(min_length=1, max_length=200)
    role: Literal["operator", "field"]
    team_id: UUID | None = None
    password: str | None = None  # bắt buộc khi tạo; khi sửa chỉ gửi để đặt lại

    @field_validator("email", "full_name", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class UserUpdate(UserIn):
    active: bool | None = None


class UserTeamIn(BaseModel):
    team_id: UUID | None


_SQL = """
SELECT u.user_id, u.email, u.full_name, u.role, u.team_id, t.name AS team_name, u.is_active AS active, u.last_login_at
FROM app.users u
LEFT JOIN app.teams t ON t.team_id = u.team_id AND t.deleted_at IS NULL
WHERE u.company_id = %(cid)s AND u.deleted_at IS NULL AND (%(uid)s::uuid IS NULL OR u.user_id = %(uid)s::uuid)
ORDER BY u.full_name, u.email
"""


def _out(conn: psycopg.Connection, p: Principal, user_id: UUID) -> dict:
    return conn.execute(_SQL, {"cid": p.company_id, "uid": user_id}).fetchone()


def _password_hash(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise AppError(422, "password_too_short")
    if password_too_long(password):
        raise AppError(422, "password_too_long")
    return hash_password(password)


def _lock_user(conn: psycopg.Connection, p: Principal, user_id: UUID) -> dict:
    u = conn.execute(
        "SELECT * FROM app.users WHERE company_id = %s AND user_id = %s AND deleted_at IS NULL FOR NO KEY UPDATE",
        (p.company_id, user_id),
    ).fetchone()
    if u is None:
        raise AppError(404, "user_not_found")
    return u


def _team_name(conn: psycopg.Connection, p: Principal, team_id: UUID | None) -> str | None:
    """Đội còn dùng của công ty (giữ khoá để không bị xoá giữa chừng); trống thì None."""
    if team_id is None:
        return None
    t = conn.execute(
        "SELECT name FROM app.teams WHERE company_id = %s AND team_id = %s AND deleted_at IS NULL FOR SHARE",
        (p.company_id, team_id),
    ).fetchone()
    if t is None:
        raise AppError(404, "team_not_found")
    return t["name"]


def _log(conn: psycopg.Connection, p: Principal, user_id: UUID, action: str, text: str, data: dict | None = None) -> None:
    add_history(conn, company_id=p.company_id, entity_type="user", entity_id=user_id, action=action, text=text,
                actor_user_id=p.user_id, data=data)


@router.get("/users")
def list_users(p: Principal = Depends(require_operator)) -> list[dict]:
    return fetch_all(_SQL, {"cid": p.company_id, "uid": None})


@router.post("/users", status_code=201)
def create_user(body: UserIn, p: Principal = Depends(require_operator)) -> dict:
    ph = _password_hash(body.password or "")
    email, team_id = body.email.lower(), body.team_id if body.role == "field" else None
    try:
        with transaction() as conn:
            _team_name(conn, p, team_id)
            uid = conn.execute(
                """INSERT INTO app.users (company_id, email, password_hash, full_name, role, team_id)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING user_id""",
                (p.company_id, email, ph, body.full_name, body.role, team_id),
            ).fetchone()["user_id"]
            _log(conn, p, uid, "created", f"Tạo tài khoản {email}",
                 {"email": email, "role": body.role, "team_id": str(team_id) if team_id else None})
            return _out(conn, p, uid)
    except psycopg.errors.UniqueViolation:
        raise AppError(409, "email_taken")


@router.put("/users/{user_id}")
def update_user(user_id: UUID, body: UserUpdate, p: Principal = Depends(require_operator)) -> dict:
    ph = _password_hash(body.password) if body.password is not None else None
    email, team_id = body.email.lower(), body.team_id if body.role == "field" else None
    try:
        with transaction() as conn:
            _team_name(conn, p, team_id)  # khoá đội trước, người sau: cùng thứ tự với xoá đội
            u = _lock_user(conn, p, user_id)
            active = u["is_active"] if body.active is None else body.active
            if user_id == p.user_id and (body.role != u["role"] or not active):
                raise AppError(409, "cannot_change_self")
            revoke = ph is not None or body.role != u["role"] or active != u["is_active"]
            conn.execute(
                """UPDATE app.users SET email = %(email)s, full_name = %(name)s, role = %(role)s, team_id = %(team)s,
                          is_active = %(active)s, password_hash = coalesce(%(ph)s, password_hash),
                          token_version = token_version + %(rev)s, updated_at = now()
                   WHERE user_id = %(uid)s""",
                {"email": email, "name": body.full_name, "role": body.role, "team": team_id, "active": active,
                 "ph": ph, "rev": int(revoke), "uid": user_id},
            )
            new = {"email": email, "full_name": body.full_name, "role": body.role, "team_id": team_id}
            changed = {k: str(v) if isinstance(v, UUID) else v for k, v in new.items() if v != u[k]}
            texts = ["Sửa tài khoản"] if changed else []
            if active != u["is_active"]:
                texts.append("Mở khoá tài khoản" if active else "Khoá tài khoản")
                changed["active"] = active
            if ph:
                texts.append("Đặt lại mật khẩu")
            if texts:
                _log(conn, p, user_id, "updated", ", ".join(texts), changed)
            return _out(conn, p, user_id)
    except psycopg.errors.UniqueViolation:
        raise AppError(409, "email_taken")


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: UUID, p: Principal = Depends(require_operator)) -> None:
    if user_id == p.user_id:
        raise AppError(409, "cannot_delete_self")
    with transaction() as conn:
        u = _lock_user(conn, p, user_id)
        conn.execute(
            """UPDATE app.users SET deleted_at = now(), is_active = false, team_id = NULL,
                      token_version = token_version + 1, updated_at = now() WHERE user_id = %s""",
            (user_id,),
        )
        _log(conn, p, user_id, "deleted", f"Xoá tài khoản {u['email']}")


@router.put("/users/{user_id}/team")
def set_user_team(user_id: UUID, body: UserTeamIn, p: Principal = Depends(require_operator)) -> dict:
    with transaction() as conn:
        name = _team_name(conn, p, body.team_id)
        u = _lock_user(conn, p, user_id)
        if u["role"] != "field":  # điều hành viên không thuộc đội
            raise AppError(422, "invalid_input")
        if body.team_id != u["team_id"]:
            conn.execute("UPDATE app.users SET team_id = %s, updated_at = now() WHERE user_id = %s",
                         (body.team_id, user_id))
            _log(conn, p, user_id, "team_changed", f"Chuyển vào {name}" if name else "Bỏ khỏi đội",
                 {"team_id": str(body.team_id) if body.team_id else None})
        return _out(conn, p, user_id)
