"""Khung kiểm thử: pytest chạy trên Postgres theo DB_* của .env, db riêng leakdetect_be_test (TEST_DB_NAME).

- Đầu phiên: tạo DB nếu chưa có, xoá schema app + ai, áp migration + bản sao schema ai của đội AI.
- Mỗi test: xoá sạch dữ liệu, nạp lại danh mục Hà Nội (uuid của đội AI). Không có tài khoản sẵn.
- Tệp chung, trưởng nhóm giữ. Gói nào cần fixture riêng thì để trong tệp test của gói đó.

Chạy trên database riêng có tên đuôi "_test" (leakdetect_be_test trên máy chủ chung; leakdetect_test là của đội AI), không bao giờ
vào database thật `leakdetect`: conftest xoá schema app, ai của database test (có chặn ở _database).
Database test phải có sẵn, hoặc tài khoản trong .env tạo được database.
"""

import os

# Đặt trước khi import app: biến môi trường thắng .env.
os.environ["DB_NAME"] = os.environ.get("TEST_DB_NAME", "leakdetect_be_test")
os.environ["SECRET_KEY"] = "test-secret-key-0123456789abcdef0123456789"
os.environ["AI_CALLBACK_KEY"] = "test-ai-callback-key"
os.environ["AI_SERVICE_URL"] = ""
os.environ["AI_SYNC_ENABLED"] = "true"
os.environ["MINIO_ENDPOINT"] = ""  # test không ghi vào kho ảnh thật
os.environ["MINIO_BUCKET"] = "report"
os.environ["MINIO_SECURE"] = "true"
os.environ["EKMAP_KEY_HANOI"] = "test-ekmap-key"

import psycopg  # noqa: E402
import psycopg.conninfo  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.factory import create_app  # noqa: E402
from app.db import seed_hanoi  # noqa: E402
from app.db.migrate import apply_migrations  # noqa: E402
from app.db.pool import close_pool, open_pool  # noqa: E402

from tests import catalog, factories  # noqa: E402

get_settings.cache_clear()


def _admin_conninfo(dbname: str) -> str:
    s = get_settings()
    return psycopg.conninfo.make_conninfo(
        host=s.DB_HOST, port=s.DB_PORT, user=s.DB_USER, password=s.DB_PASSWORD, dbname=dbname,
        options="-c timezone=Asia/Ho_Chi_Minh",
    )


# Test xoá schema app, ai: chỉ chạy trên database tên đuôi "_test".
TEST_DB_SUFFIX = "_test"
# Database test của bên khác trên cùng máy chủ: không bao giờ chạy vào.
FORBIDDEN_TEST_DBS = {"leakdetect_test"}


@pytest.fixture(scope="session", autouse=True)
def _database():
    s = get_settings()
    if not s.DB_NAME.endswith(TEST_DB_SUFFIX) or s.DB_NAME in FORBIDDEN_TEST_DBS:
        pytest.exit(f"Không chạy test vào {s.DB_HOST}/{s.DB_NAME}: test xoá schema app, ai.", returncode=2)
    with psycopg.connect(_admin_conninfo("postgres"), autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (s.DB_NAME,)).fetchone():
            c.execute(f'CREATE DATABASE "{s.DB_NAME}"')
    with psycopg.connect(_admin_conninfo(s.DB_NAME), autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS app CASCADE")
        c.execute("DROP SCHEMA IF EXISTS ai CASCADE")
        apply_migrations(c, with_ai_local=True)
    open_pool(wait=True)
    yield
    close_pool()


_TABLES_SQL = """
SELECT string_agg(format('%I.%I', schemaname, tablename), ', ')
FROM pg_tables
WHERE schemaname IN ('app', 'ai') AND tablename <> 'schema_migrations'
"""


@pytest.fixture(autouse=True)
def _clean(_database):
    """Mỗi test bắt đầu từ danh mục Hà Nội, không có gì khác."""
    s = get_settings()
    with psycopg.connect(_admin_conninfo(s.DB_NAME), autocommit=True, row_factory=dict_row) as c:
        tables = c.execute(_TABLES_SQL).fetchone()["string_agg"]
        c.execute(f"TRUNCATE {tables} RESTART IDENTITY CASCADE")
        with c.transaction():
            seed_hanoi.seed(c, dmas=catalog.DMAS, meters=catalog.METERS, links=catalog.LINKS)
    yield


@pytest.fixture
def db():
    """Kết nối riêng (autocommit, dict_row) để test đọc, ghi thẳng DB."""
    with psycopg.connect(_admin_conninfo(get_settings().DB_NAME), autocommit=True, row_factory=dict_row) as c:
        yield c


@pytest.fixture
def app():
    return create_app(with_lifespan=False)


@pytest.fixture
def client(app):
    """Chưa đăng nhập."""
    return TestClient(app)


@pytest.fixture
def company_id():
    return seed_hanoi.COMPANY_ID


@pytest.fixture
def team(db):
    return factories.make_team(db, name="Đội dò rò 1")


@pytest.fixture
def team2(db):
    return factories.make_team(db, name="Đội dò rò 2")


@pytest.fixture
def operator(db):
    return factories.make_user(db, email="dieuhanh@test.local", role="operator", full_name="Nguyễn Văn An")


@pytest.fixture
def operator2(db):
    return factories.make_user(db, email="dieuhanh2@test.local", role="operator", full_name="Trần Thị Bình")


@pytest.fixture
def field_user(db, team):
    return factories.make_user(db, email="hientruong1@test.local", role="field", team_id=team["team_id"], full_name="Phạm Quốc Bảo")


@pytest.fixture
def field_user2(db, team2):
    return factories.make_user(db, email="hientruong2@test.local", role="field", team_id=team2["team_id"], full_name="Lê Minh Châu")


@pytest.fixture
def op_client(app, operator):
    return factories.login(TestClient(app), operator)


@pytest.fixture
def field_client(app, field_user):
    return factories.login(TestClient(app), field_user)


@pytest.fixture
def field_client2(app, field_user2):
    return factories.login(TestClient(app), field_user2)
