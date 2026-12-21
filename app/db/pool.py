"""Pool kết nối Postgres cho cả tiến trình (psycopg 3, không ORM).

Cách dùng:
    with transaction() as conn:          # một giao dịch; lỗi thì rollback
        conn.execute("...", {...})
    rows = fetch_all("SELECT ...", {...}) # đọc nhanh, tự đóng

Kết nối dùng dict_row và timezone Asia/Ho_Chi_Minh: timestamptz trả về có +07:00.
SQL luôn ghi rõ schema (app.…, ai.…), không dựa vào search_path.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.core.config import get_settings

_pool: ConnectionPool | None = None


def open_pool(wait: bool = False) -> None:
    global _pool
    if _pool is not None:
        return
    s = get_settings()
    _pool = ConnectionPool(
        s.db_conninfo, min_size=1, max_size=s.DB_POOL_SIZE, open=False, kwargs={"row_factory": dict_row}
    )
    # Không chờ DB: mất DB thì app vẫn lên, /health/ready báo lỗi.
    _pool.open(wait=wait)


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_pool() -> ConnectionPool:
    if _pool is None:
        raise RuntimeError("Pool chưa mở")
    return _pool


@contextmanager
def transaction() -> Iterator[psycopg.Connection]:
    """Một giao dịch: commit khi khối chạy xong, rollback khi có lỗi."""
    with get_pool().connection() as conn:
        with conn.transaction():
            yield conn


def fetch_all(sql: str, params: dict | tuple | None = None) -> list[dict]:
    with get_pool().connection() as conn:
        return conn.execute(sql, params).fetchall()


def fetch_one(sql: str, params: dict | tuple | None = None) -> dict | None:
    with get_pool().connection() as conn:
        return conn.execute(sql, params).fetchone()


def connect() -> psycopg.Connection:
    """Kết nối riêng ngoài pool (việc nền, LISTEN). Người gọi tự đóng."""
    return psycopg.connect(get_settings().db_conninfo, row_factory=dict_row, autocommit=True)
