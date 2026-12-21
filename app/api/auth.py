"""Đăng nhập, đăng xuất, người đang dùng. JWT để trong cookie httpOnly (SameSite=Strict)."""

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.api.deps import Principal, current_user
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import make_token, verify_password
from app.db.pool import fetch_one, transaction
from app.schemas.common import CompanyOut, MeOut

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=200)


def me_out(p: Principal) -> MeOut:
    return MeOut(
        user_id=str(p.user_id),
        email=p.email,
        full_name=p.full_name,
        role=p.role,
        team_id=str(p.team_id) if p.team_id else None,
        team_name=p.team_name,
        company=CompanyOut(company_id=str(p.company_id), name=p.company_name) if p.company_id else None,
    )


@router.post("/login", response_model=MeOut)
def login(body: LoginIn, response: Response) -> MeOut:
    row = fetch_one(
        """SELECT u.user_id, u.company_id, u.email, u.full_name, u.role, u.team_id, u.password_hash,
                  u.token_version, t.name AS team_name, c.name AS company_name
           FROM app.users u
           LEFT JOIN app.companies c ON c.company_id = u.company_id
           LEFT JOIN app.teams t ON t.team_id = u.team_id AND t.deleted_at IS NULL
           WHERE lower(u.email) = lower(%s) AND u.is_active AND u.deleted_at IS NULL
             AND (u.company_id IS NULL OR c.is_active)""",
        (body.email.strip(),),
    )
    if not verify_password(body.password, row["password_hash"] if row else None) or row is None:
        raise AppError(401, "invalid_credentials")
    with transaction() as conn:
        conn.execute("UPDATE app.users SET last_login_at = now() WHERE user_id = %s", (row["user_id"],))
    s = get_settings()
    response.set_cookie(
        s.SESSION_COOKIE,
        make_token(row["user_id"], row["company_id"], row["token_version"]),
        max_age=s.JWT_HOURS * 3600,
        httponly=True,
        secure=s.COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return me_out(
        Principal(
            user_id=row["user_id"],
            company_id=row["company_id"],
            email=row["email"],
            full_name=row["full_name"],
            role=row["role"],
            team_id=row["team_id"] if row["team_name"] is not None else None,
            team_name=row["team_name"],
            company_name=row["company_name"],
        )
    )


@router.post("/logout", status_code=204)
def logout(response: Response) -> Response:
    s = get_settings()
    response.delete_cookie(s.SESSION_COOKIE, path="/", httponly=True, secure=s.COOKIE_SECURE, samesite="strict")
    response.status_code = 204
    return response


@router.get("/me", response_model=MeOut)
def me(p: Principal = Depends(current_user)) -> MeOut:
    return me_out(p)
