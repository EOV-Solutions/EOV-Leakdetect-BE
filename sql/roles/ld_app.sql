-- Tài khoản ld_app cho BE: đọc, ghi schema app; chỉ đọc schema ai. Thay cho ld_owner (ld_owner chỉ còn để chạy migration).
--
-- Chạy bằng psql, tài khoản tạo được role và là chủ (hoặc quản trị) của hai schema, trên đúng database leakdetect.
-- Mật khẩu truyền qua biến psql, không ghi vào tệp này:
--   read -rs LD_APP_PW
--   psql "host=… port=… dbname=leakdetect user=ld_owner" -v ld_app_password="$LD_APP_PW" -f sql/roles/ld_app.sql
-- Chạy lại nhiều lần được. Chạy lại thì mật khẩu đổi theo giá trị vừa truyền.
-- Sau đó đổi DB_USER, DB_PASSWORD trong .env của BE và khởi động lại API, việc nền.

\set ON_ERROR_STOP on

\if :{?ld_app_password}
\else
  \warn 'Thiếu mật khẩu: thêm -v ld_app_password=…'
  \quit
\endif

BEGIN;

-- Câu lệnh có mật khẩu không vào nhật ký máy chủ (chỉ có tác dụng khi người chạy là superuser).
SELECT 'SET LOCAL log_statement = ''none''' FROM pg_roles WHERE rolname = current_user AND rolsuper \gexec

SELECT 'CREATE ROLE ld_app' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ld_app') \gexec
ALTER ROLE ld_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'ld_app_password';

SELECT format('GRANT CONNECT ON DATABASE %I TO ld_app', current_database()) \gexec

-- schema app: đọc, ghi dữ liệu; không tạo, không đổi cấu trúc.
GRANT USAGE ON SCHEMA app TO ld_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO ld_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO ld_app;
-- Bảng ghi các migration đã chạy: chỉ tài khoản chạy migration ghi.
REVOKE INSERT, UPDATE, DELETE ON app.schema_migrations FROM ld_app;

-- schema ai: chỉ đọc.
GRANT USAGE ON SCHEMA ai TO ld_app;
GRANT SELECT ON ALL TABLES IN SCHEMA ai TO ld_app;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA ai FROM ld_app;

-- Bảng tạo sau này: quyền mặc định gắn với tài khoản tạo bảng, nên đặt cho đúng chủ của từng schema.
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA app GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ld_app', o.owner)
FROM (SELECT DISTINCT tableowner AS owner FROM pg_tables WHERE schemaname = 'app') o \gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA app GRANT USAGE, SELECT ON SEQUENCES TO ld_app', o.owner)
FROM (SELECT DISTINCT tableowner AS owner FROM pg_tables WHERE schemaname = 'app') o \gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA ai GRANT SELECT ON TABLES TO ld_app', o.owner)
FROM (SELECT DISTINCT tableowner AS owner FROM pg_tables WHERE schemaname = 'ai') o \gexec

COMMIT;

-- Kiểm: ai.* chỉ có SELECT; app.* có SELECT, INSERT, UPDATE, DELETE.
SELECT table_schema, privilege_type, count(*) AS tables
FROM information_schema.role_table_grants
WHERE grantee = 'ld_app'
GROUP BY 1, 2
ORDER BY 1, 2;
