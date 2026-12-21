"""Tạo tài khoản quản trị hệ thống (đội phát triển, không thuộc công ty nào), đăng nhập bằng email.

    SYSADMIN_PASSWORD=... python -m app.db.create_system_admin --email admin@example.com [--full-name "Quản trị hệ thống"]

Mật khẩu chỉ đọc từ biến môi trường SYSADMIN_PASSWORD (không ghi tệp, không nhận qua tham số):
8 ký tự trở lên, tối đa 72 byte UTF-8. Email đã có tài khoản thì dừng, không sửa tài khoản cũ.
"""

import argparse
import os
import re

import psycopg
from psycopg.rows import dict_row

from app.core.security import MIN_PASSWORD, hash_password, password_too_long
from app.schemas.common import EMAIL_PATTERN


def create_system_admin(conn: psycopg.Connection, email: str, password: str, full_name: str) -> dict:
    email = email.strip().lower()
    if not re.match(EMAIL_PATTERN, email):
        raise ValueError(f"Email không hợp lệ: {email}")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Mật khẩu cần ít nhất {MIN_PASSWORD} ký tự")
    if password_too_long(password):
        raise ValueError("Mật khẩu quá 72 byte")
    if conn.execute(
        "SELECT 1 FROM app.users WHERE lower(email) = %s AND deleted_at IS NULL", (email,)
    ).fetchone():
        raise ValueError(f"Email {email} đã có tài khoản")
    return conn.execute(
        """INSERT INTO app.users (company_id, email, password_hash, full_name, role)
           VALUES (NULL, %s, %s, %s, 'system_admin') RETURNING user_id, email, role""",
        (email, hash_password(password), full_name.strip()),
    ).fetchone()


def main() -> None:
    from app.core.config import get_settings

    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--full-name", default="Quản trị hệ thống")
    a = ap.parse_args()
    pw = os.environ.get("SYSADMIN_PASSWORD", "")
    with psycopg.connect(get_settings().db_conninfo, row_factory=dict_row) as conn:
        with conn.transaction():
            try:
                row = create_system_admin(conn, a.email, pw, a.full_name)
            except ValueError as e:
                raise SystemExit(str(e))
    print("Đã tạo", row["email"], row["user_id"])


if __name__ == "__main__":
    main()
