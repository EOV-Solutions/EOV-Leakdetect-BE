"""Đội hiện trường (chỉ operator). Đặc tả: API.md mục 7. Xoá mềm: lịch sử cảnh báo vẫn trỏ được tới đội."""

from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator

from app.api.deps import Principal, require_operator
from app.core.errors import AppError
from app.db.pool import fetch_all, transaction
from app.services.history import add_history
from app.services.shared_sql import OVERDUE_EXPR

router = APIRouter(tags=["teams"])


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


_SQL = f"""
SELECT t.team_id, t.name,
       ARRAY(SELECT u.user_id FROM app.users u
             WHERE u.company_id = t.company_id AND u.team_id = t.team_id AND u.role = 'field'
               AND u.is_active AND u.deleted_at IS NULL ORDER BY u.full_name) AS member_ids,
       (SELECT count(*) FROM app.alerts a
         WHERE a.company_id = t.company_id AND a.team_id = t.team_id AND a.state = 'assigned')::int AS open_task_count,
       (SELECT count(DISTINCT r.alert_id) FROM app.field_reports r
         WHERE r.company_id = t.company_id AND r.team_id = t.team_id)::int AS done_count,
       (SELECT count(*) FROM app.alerts a
         WHERE a.company_id = t.company_id AND a.team_id = t.team_id AND {OVERDUE_EXPR})::int AS overdue_count
FROM app.teams t
WHERE t.company_id = %(cid)s AND t.deleted_at IS NULL AND (%(tid)s::uuid IS NULL OR t.team_id = %(tid)s::uuid)
ORDER BY t.name
"""


def _log(conn: psycopg.Connection, p: Principal, team_id: UUID, action: str, text: str) -> None:
    add_history(conn, company_id=p.company_id, entity_type="team", entity_id=team_id, action=action, text=text,
                actor_user_id=p.user_id)


def _lock_team(conn: psycopg.Connection, p: Principal, team_id: UUID) -> dict:
    # FOR UPDATE: chờ cả lệnh giao việc đang trỏ khoá ngoại tới đội này.
    t = conn.execute(
        "SELECT * FROM app.teams WHERE company_id = %s AND team_id = %s AND deleted_at IS NULL FOR UPDATE",
        (p.company_id, team_id),
    ).fetchone()
    if t is None:
        raise AppError(404, "team_not_found")
    return t


@router.get("/teams")
def list_teams(p: Principal = Depends(require_operator)) -> list[dict]:
    return fetch_all(_SQL, {"cid": p.company_id, "tid": None})


@router.post("/teams", status_code=201)
def create_team(body: TeamIn, p: Principal = Depends(require_operator)) -> dict:
    try:
        with transaction() as conn:
            tid = conn.execute(
                "INSERT INTO app.teams (company_id, name) VALUES (%s, %s) RETURNING team_id", (p.company_id, body.name)
            ).fetchone()["team_id"]
            _log(conn, p, tid, "created", f"Tạo đội: {body.name}")
            return conn.execute(_SQL, {"cid": p.company_id, "tid": tid}).fetchone()
    except psycopg.errors.UniqueViolation:
        raise AppError(409, "team_name_taken")


@router.put("/teams/{team_id}")
def rename_team(team_id: UUID, body: TeamIn, p: Principal = Depends(require_operator)) -> dict:
    try:
        with transaction() as conn:
            t = _lock_team(conn, p, team_id)
            if body.name != t["name"]:
                conn.execute("UPDATE app.teams SET name = %s, updated_at = now() WHERE team_id = %s", (body.name, team_id))
                _log(conn, p, team_id, "renamed", f"Đổi tên đội: {t['name']} → {body.name}")
            return conn.execute(_SQL, {"cid": p.company_id, "tid": team_id}).fetchone()
    except psycopg.errors.UniqueViolation:
        raise AppError(409, "team_name_taken")


@router.delete("/teams/{team_id}", status_code=204)
def delete_team(team_id: UUID, p: Principal = Depends(require_operator)) -> None:
    with transaction() as conn:
        t = _lock_team(conn, p, team_id)
        if conn.execute(
            "SELECT 1 FROM app.alerts WHERE company_id = %s AND team_id = %s AND state <> 'closed' LIMIT 1",
            (p.company_id, team_id),
        ).fetchone():
            raise AppError(409, "team_has_open_tasks")
        conn.execute("UPDATE app.users SET team_id = NULL, updated_at = now() WHERE company_id = %s AND team_id = %s",
                     (p.company_id, team_id))
        conn.execute("UPDATE app.teams SET deleted_at = now(), updated_at = now() WHERE team_id = %s", (team_id,))
        _log(conn, p, team_id, "deleted", f"Xoá đội: {t['name']}")
