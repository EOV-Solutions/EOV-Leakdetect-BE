"""Chạy migration schema app (sql/migrations/NNN_*.sql) theo thứ tự, mỗi tệp một giao dịch.

    python -m app.db.migrate                 # DB theo .env
    python -m app.db.migrate --with-ai-local # DB thử: tạo thêm schema ai (bản sao DDL của đội AI) nếu chưa có

Trên máy chủ chung của đội AI: KHÔNG dùng --with-ai-local (schema ai do đội AI giữ).
"""

import argparse
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "sql" / "migrations"
AI_LOCAL = ROOT / "sql" / "ai_local" / "ai_schema.sql"


def apply_migrations(conn: psycopg.Connection, with_ai_local: bool = False) -> list[str]:
    """Áp các migration chưa chạy. `conn` ở chế độ autocommit. Trả danh sách tệp vừa áp."""
    conn.execute("CREATE SCHEMA IF NOT EXISTS app")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app.schema_migrations (version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    if with_ai_local:
        exists = conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'ai'").fetchone()
        if not exists:
            with conn.transaction():
                conn.execute(AI_LOCAL.read_text(encoding="utf-8"))
    done = {r[0] for r in conn.execute("SELECT version FROM app.schema_migrations").fetchall()}
    applied = []
    for f in sorted(MIGRATIONS.glob("*.sql")):
        if f.name in done:
            continue
        with conn.transaction():
            conn.execute(f.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO app.schema_migrations (version) VALUES (%s)", (f.name,))
        applied.append(f.name)
    return applied


def main() -> None:
    from app.core.config import get_settings

    ap = argparse.ArgumentParser()
    ap.add_argument("--with-ai-local", action="store_true")
    a = ap.parse_args()
    with psycopg.connect(get_settings().db_conninfo, autocommit=True) as conn:
        for name in apply_migrations(conn, a.with_ai_local):
            print("Đã áp", name)
    print("Xong")


if __name__ == "__main__":
    main()
