-- Tài khoản quản trị hệ thống (đội phát triển): không thuộc công ty nào; đăng nhập bằng email.
-- role = 'system_admin' ⇔ company_id trống. Chỉ đổi bảng app.users.

ALTER TABLE app.users ALTER COLUMN company_id DROP NOT NULL;
ALTER TABLE app.users DROP CONSTRAINT users_role_check;
ALTER TABLE app.users ADD CONSTRAINT users_role_check CHECK (role IN ('operator', 'field', 'system_admin'));
ALTER TABLE app.users ADD CONSTRAINT users_system_admin_no_company CHECK ((role = 'system_admin') = (company_id IS NULL));

-- Đăng nhập bằng email: cột username đổi tên thành email (không phân biệt hoa thường, BE lưu chữ thường).
ALTER TABLE app.users RENAME COLUMN username TO email;
ALTER INDEX app.users_username RENAME TO users_email;
