"""Quản trị hệ thống (chỉ system_admin): công ty và người dùng của công ty. Đặc tả: API.md mục 10.

Không xoá cứng: công ty tắt bằng is_active = false (người dùng của công ty không đăng nhập được),
người dùng khoá bằng is_active = false. Mọi thay đổi ghi app.history.
"""

import os
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.api.deps import Principal, require_system_admin
from app.core.errors import AppError
from app.core.security import MIN_PASSWORD, hash_password, password_too_long
from app.db.pool import fetch_all, fetch_one, transaction
from app.schemas.common import EMAIL_PATTERN
from app.services.history import add_history

router = APIRouter(prefix="/system", tags=["system"])

ParamName = Literal["flow_fwd", "flow_rev", "pressure", "vol_fwd", "vol_rev"]
CODE = r"^[a-z0-9][a-z0-9_-]{1,29}$"
ENV_NAME = r"^[A-Z][A-Z0-9_]{1,63}$"


class EkmapParam(BaseModel):
    key: str = Field(min_length=1, max_length=100)  # tên kênh trên eKMap, ví dụ "Flow 1"
    alt: list[str] = Field(default_factory=list, max_length=10)  # tên khác của kênh ở vài đồng hồ, ví dụ "Foward Flow"
    factor: float = Field(default=1, gt=0)


class CompanyIn(BaseModel):
    code: str = Field(pattern=CODE)
    name: str = Field(min_length=1, max_length=200)
    alert_prefix: str = Field(default="C", pattern=r"^[A-Z]{1,5}$")
    ekmap_base_url: str = Field(default="https://api.ekgis.vn/iot/v1", min_length=1, max_length=300)
    ekmap_project_id: str | None = Field(default=None, max_length=100)
    ekmap_api_key_env: str | None = Field(default=None, pattern=ENV_NAME)
    ekmap_params: dict[ParamName, EkmapParam | None] = Field(default_factory=dict)
    ekmap_time_is_local: bool = True
    is_active: bool = True


class CompanyPatch(BaseModel):
    code: str | None = Field(default=None, pattern=CODE)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    alert_prefix: str | None = Field(default=None, pattern=r"^[A-Z]{1,5}$")
    ekmap_base_url: str | None = Field(default=None, min_length=1, max_length=300)
    ekmap_project_id: str | None = Field(default=None, max_length=100)
    ekmap_api_key_env: str | None = Field(default=None, pattern=ENV_NAME)
    ekmap_params: dict[ParamName, EkmapParam | None] | None = None
    ekmap_time_is_local: bool | None = None
    is_active: bool | None = None


# Cột không được để trống: gửi null là 422.
_NOT_NULL = {"code", "name", "alert_prefix", "ekmap_base_url", "ekmap_params", "ekmap_time_is_local", "is_active"}


class UserIn(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=MIN_PASSWORD)
    full_name: str = Field(min_length=1, max_length=200)
    role: Literal["operator", "field"]


class UserPatch(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    role: Literal["operator", "field"] | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=MIN_PASSWORD)


_COMPANY_SQL = """
SELECT c.company_id, c.code, c.name, c.alert_prefix, c.ekmap_base_url, c.ekmap_project_id, c.ekmap_api_key_env,
       c.ekmap_params, c.ekmap_time_is_local, c.is_active, c.created_at, c.updated_at,
       (SELECT count(*) FROM app.users u WHERE u.company_id = c.company_id AND u.deleted_at IS NULL)::int AS user_count
FROM app.companies c
"""

_USER_COLS = "user_id, company_id, email, full_name, role, team_id, is_active, last_login_at, created_at, updated_at"


def _company_out(r: dict) -> dict:
    env = r["ekmap_api_key_env"]
    return {**r, "ekmap_key_present": bool(env and os.environ.get(env))}


def _company(company_id: UUID) -> dict:
    r = fetch_one(_COMPANY_SQL + " WHERE c.company_id = %s", (company_id,))
    if not r:
        raise AppError(404, "company_not_found")
    return _company_out(r)


def _params_json(v: dict | None) -> Jsonb:
    """Không có tên khác thì không ghi `alt`."""
    return Jsonb({k: p and p.model_dump(exclude=None if p.alt else {"alt"}) for k, p in (v or {}).items()})


# ---------------------------------------------------------------- công ty


@router.get("/companies")
def list_companies(_: Principal = Depends(require_system_admin)) -> list[dict]:
    return [_company_out(r) for r in fetch_all(_COMPANY_SQL + " ORDER BY c.name")]


@router.get("/companies/{company_id}")
def get_company(company_id: UUID, _: Principal = Depends(require_system_admin)) -> dict:
    return _company(company_id)


@router.post("/companies", status_code=201)
def create_company(body: CompanyIn, p: Principal = Depends(require_system_admin)) -> dict:
    d = body.model_dump()
    d["ekmap_params"] = _params_json(body.ekmap_params)
    try:
        with transaction() as conn:
            row = conn.execute(
                """INSERT INTO app.companies (code, name, alert_prefix, ekmap_base_url, ekmap_project_id,
                       ekmap_api_key_env, ekmap_params, ekmap_time_is_local, is_active)
                   VALUES (%(code)s, %(name)s, %(alert_prefix)s, %(ekmap_base_url)s, %(ekmap_project_id)s,
                       %(ekmap_api_key_env)s, %(ekmap_params)s, %(ekmap_time_is_local)s, %(is_active)s)
                   RETURNING company_id""",
                d,
            ).fetchone()
            add_history(conn, company_id=row["company_id"], entity_type="company", entity_id=row["company_id"],
                        action="created", text=f"Tạo công ty {body.name}", actor_user_id=p.user_id,
                        data={"code": body.code})
    except psycopg.errors.UniqueViolation:
        raise AppError(409, "company_code_taken")
    return _company(row["company_id"])


@router.patch("/companies/{company_id}")
def update_company(company_id: UUID, body: CompanyPatch, p: Principal = Depends(require_system_admin)) -> dict:
    changes = body.model_dump(exclude_unset=True)
    if any(changes.get(k, 0) is None for k in _NOT_NULL):
        raise AppError(422, "invalid_input")
    _company(company_id)
    if not changes:
        return _company(company_id)
    if "ekmap_params" in changes:
        changes["ekmap_params"] = _params_json(body.ekmap_params)
    sets = ", ".join(f"{k} = %({k})s" for k in changes)
    try:
        with transaction() as conn:
            conn.execute(f"UPDATE app.companies SET {sets}, updated_at = now() WHERE company_id = %(cid)s",
                         {**changes, "cid": company_id})
            add_history(conn, company_id=company_id, entity_type="company", entity_id=company_id, action="updated",
                        text="Sửa công ty", actor_user_id=p.user_id,
                        data={k: v for k, v in body.model_dump(exclude_unset=True, mode="json").items()})
    except psycopg.errors.UniqueViolation:
        raise AppError(409, "company_code_taken")
    return _company(company_id)


# ---------------------------------------------------------------- người dùng của công ty


def _check_password(password: str) -> None:
    if password_too_long(password):
        raise AppError(422, "password_too_long")


def _user(company_id: UUID, user_id: UUID) -> dict:
    r = fetch_one(f"SELECT {_USER_COLS} FROM app.users WHERE company_id = %s AND user_id = %s AND deleted_at IS NULL",
                  (company_id, user_id))
    if not r:
        raise AppError(404, "user_not_found")
    return r


@router.get("/companies/{company_id}/users")
def list_users(company_id: UUID, _: Principal = Depends(require_system_admin)) -> list[dict]:
    _company(company_id)
    return fetch_all(
        f"SELECT {_USER_COLS} FROM app.users WHERE company_id = %s AND deleted_at IS NULL ORDER BY email",
        (company_id,),
    )


@router.post("/companies/{company_id}/users", status_code=201)
def create_user(company_id: UUID, body: UserIn, p: Principal = Depends(require_system_admin)) -> dict:
    _check_password(body.password)
    _company(company_id)
    email = body.email.strip().lower()
    try:
        with transaction() as conn:
            row = conn.execute(
                """INSERT INTO app.users (company_id, email, password_hash, full_name, role)
                   VALUES (%s, %s, %s, %s, %s) RETURNING user_id""",
                (company_id, email, hash_password(body.password), body.full_name.strip(), body.role),
            ).fetchone()
            add_history(conn, company_id=company_id, entity_type="user", entity_id=row["user_id"], action="created",
                        text=f"Tạo tài khoản {email}", actor_user_id=p.user_id,
                        data={"email": email, "role": body.role})
    except psycopg.errors.UniqueViolation:
        raise AppError(409, "email_taken")
    return _user(company_id, row["user_id"])


@router.patch("/companies/{company_id}/users/{user_id}")
def update_user(company_id: UUID, user_id: UUID, body: UserPatch, p: Principal = Depends(require_system_admin)) -> dict:
    changes = body.model_dump(exclude_unset=True)
    if any(v is None for v in changes.values()):
        raise AppError(422, "invalid_input")
    if "password" in changes:
        _check_password(changes["password"])
    _user(company_id, user_id)
    if not changes:
        return _user(company_id, user_id)
    sets, params, texts = [], {"cid": company_id, "uid": user_id}, []
    if "full_name" in changes:
        sets.append("full_name = %(full_name)s")
        params["full_name"] = changes["full_name"].strip()
    if "role" in changes:
        sets.append("role = %(role)s")
        if changes["role"] == "operator":
            sets.append("team_id = NULL")  # điều hành viên không thuộc đội
        params["role"] = changes["role"]
    if "is_active" in changes:
        sets.append("is_active = %(is_active)s")
        params["is_active"] = changes["is_active"]
        texts.append("Mở khoá tài khoản" if changes["is_active"] else "Khoá tài khoản")
    if "password" in changes:
        sets.append("password_hash = %(ph)s")
        params["ph"] = hash_password(changes["password"])
        texts.append("Đặt lại mật khẩu")
    if {"role", "is_active", "password"} & changes.keys():
        sets.append("token_version = token_version + 1")  # phiên cũ hết hiệu lực
    if {"full_name", "role"} & changes.keys():
        texts.insert(0, "Sửa tài khoản")
    with transaction() as conn:
        conn.execute(f"UPDATE app.users SET {', '.join(sets)}, updated_at = now() "
                     "WHERE company_id = %(cid)s AND user_id = %(uid)s", params)
        add_history(conn, company_id=company_id, entity_type="user", entity_id=user_id, action="updated",
                    text=", ".join(texts), actor_user_id=p.user_id,
                    data={k: v for k, v in changes.items() if k != "password"})
    return _user(company_id, user_id)
