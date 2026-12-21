-- EOV LeakDetect · schema app · 12 bảng nghiệp vụ (chốt 21/12, thiết kế v5 Phần 5)
-- companies, users, teams, dmas, meters, bulk_meter_scada, alerts, events, field_reports, op_logs,
-- notifications, history. (+ schema_migrations: kỹ thuật, do app.db.migrate tạo.)
-- Mã: company_id, dma_id, alert_id, op_log_id… là uuid do app cấp; meter_code = device_key eKMap (text);
-- event_code là mã của AI (text). Mọi bảng gắn company_id; khoá ngoại ghép (id, company_id) để
-- một dòng không thể trỏ sang dữ liệu của công ty khác.
-- Giờ: timestamptz; phiên kết nối đặt timezone = Asia/Ho_Chi_Minh.

CREATE SCHEMA IF NOT EXISTS app;

-- ---------------------------------------------------------------- 1. companies

CREATE TABLE app.companies (
    company_id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code                text NOT NULL UNIQUE,                 -- mã ngắn cho script, nhật ký; không hiện
    name                text NOT NULL,
    -- eKMap IoT. Khoá API KHÔNG lưu ở DB: ekmap_api_key_env là tên biến môi trường chứa khoá.
    ekmap_base_url      text NOT NULL DEFAULT 'https://api.ekgis.vn/iot/v1',
    ekmap_project_id    text,
    ekmap_api_key_env   text,
    -- {"flow_fwd":{"key":"Flow 1","factor":1}, "flow_rev":{...}, "pressure":{...}, "vol_fwd":null, "vol_rev":null}
    ekmap_params        jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- eKMap ghi "Z" nhưng thực là giờ VN: true = đọc như giờ VN.
    ekmap_time_is_local boolean NOT NULL DEFAULT true,
    alert_prefix        text NOT NULL DEFAULT 'C',            -- số cảnh báo hiện "C-0001"
    alert_seq           integer NOT NULL DEFAULT 0,           -- số cảnh báo đã cấp
    readings_until      timestamptz,                          -- số đo đã có tới đâu
    ai_read_seq         bigint NOT NULL DEFAULT 0,            -- kết quả AI đã đọc tới seq nào
    ai_read_at          timestamptz,                          -- lần gom gần nhất
    ai_notified_until   timestamptz,                          -- data_until đã báo AI gần nhất
    is_active           boolean NOT NULL DEFAULT true,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- 3. teams, 2. users

CREATE TABLE app.teams (
    team_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES app.companies,
    name       text NOT NULL,
    deleted_at timestamptz,                                   -- xoá mềm: lịch sử cảnh báo vẫn trỏ được
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (team_id, company_id)
);
CREATE UNIQUE INDEX teams_name ON app.teams (company_id, lower(name)) WHERE deleted_at IS NULL;

-- 2 vai: operator = điều hành viên (làm mọi việc trên web, kể cả quản trị); field = hiện trường.
CREATE TABLE app.users (
    user_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id    uuid NOT NULL REFERENCES app.companies,
    username      text NOT NULL,
    password_hash text NOT NULL,
    full_name     text NOT NULL,
    role          text NOT NULL CHECK (role IN ('operator', 'field')),
    team_id       uuid,                                       -- chỉ người hiện trường
    is_active     boolean NOT NULL DEFAULT true,
    token_version integer NOT NULL DEFAULT 0,                 -- tăng khi khoá, đổi mật khẩu: token cũ hết hiệu lực
    last_login_at timestamptz,
    deleted_at    timestamptz,                                -- xoá mềm
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (role = 'field' OR team_id IS NULL),
    UNIQUE (user_id, company_id),
    FOREIGN KEY (team_id, company_id) REFERENCES app.teams (team_id, company_id)
);
CREATE UNIQUE INDEX users_username ON app.users (lower(username)) WHERE deleted_at IS NULL;
CREATE INDEX users_team ON app.users (company_id, team_id) WHERE deleted_at IS NULL;

-- ---------------------------------------------------------------- 4. dmas

-- Vùng app quản lý (một vùng có thể gộp nhiều DMA trên GIS). Ranh lưu ở app; eKMap chỉ còn bản đồ nền.
CREATE TABLE app.dmas (
    dma_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES app.companies,
    name       text NOT NULL,
    boundary   jsonb CHECK (boundary IS NULL OR boundary->>'type' IN ('Polygon', 'MultiPolygon')),
                                                              -- GeoJSON geometry, WGS84 [kinh độ, vĩ độ]
    is_active  boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dma_id, company_id)
);
CREATE UNIQUE INDEX dmas_name ON app.dmas (company_id, lower(name));

-- ---------------------------------------------------------------- 5. meters

-- Một dòng = một đồng hồ tổng gắn với một vùng: chiều vào (+1) / ra (−1), hiệu lực.
-- Đồng hồ thuộc 2 vùng = 2 dòng (70201: vào 44.2, ra vùng gộp). Tên, vị trí, _id eKMap, monitored,
-- is_active, last_reading_at là của đồng hồ: BE sửa mọi dòng cùng meter_code một lượt.
-- Đổi vùng/chiều: đóng dòng cũ (valid_to) và thêm dòng mới; không sửa sign/valid_from của dòng đã có.
CREATE TABLE app.meters (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id      uuid NOT NULL REFERENCES app.companies,
    meter_code      text NOT NULL,                            -- device_key eKMap, ví dụ '70101'
    ekmap_device_id text,                                     -- _id eKMap, dùng gọi /history
    name            text NOT NULL,
    location        jsonb CHECK (location IS NULL OR location->>'type' = 'Point'),  -- GeoJSON Point, WGS84
    dma_id          uuid NOT NULL,
    sign            smallint NOT NULL CHECK (sign IN (1, -1)),
    valid_from      timestamptz NOT NULL,
    valid_to        timestamptz,
    monitored       boolean NOT NULL DEFAULT true,            -- thuộc diện phân tích
    is_active       boolean NOT NULL DEFAULT true,            -- còn lấy số đo
    last_reading_at timestamptz,                              -- điểm đo mới nhất; quá 1 giờ = Không gửi số
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (valid_to IS NULL OR valid_to > valid_from),
    FOREIGN KEY (dma_id, company_id) REFERENCES app.dmas (dma_id, company_id),
    UNIQUE (company_id, meter_code, dma_id, valid_from)
);
-- Mỗi cặp đồng hồ–vùng chỉ một dòng đang hiệu lực. Không chồng khoảng: kiểm ở BE.
CREATE UNIQUE INDEX meters_one_open ON app.meters (company_id, meter_code, dma_id) WHERE valid_to IS NULL;
CREATE INDEX meters_code ON app.meters (company_id, meter_code);
CREATE INDEX meters_dma ON app.meters (company_id, dma_id);

-- ---------------------------------------------------------------- 6. bulk_meter_scada

-- Số đo gốc từ eKMap: một dòng = một đồng hồ × một thời điểm, mỗi thông số một cột.
-- Không có số thì cột để trống; không bao giờ ghi 0 thay cho số thiếu. Không có khoá ngoại tới meters
-- (meters nhiều dòng cho một đồng hồ): worker chỉ ghi đồng hồ có trong meters.
-- Ghi: INSERT … ON CONFLICT (company_id, meter_code, measured_at) DO UPDATE chỉ điền cột còn trống
-- (shared_sql.READING_UPSERT_SQL). Khung 15 phút do v_ai_readings tính.
CREATE TABLE app.bulk_meter_scada (
    company_id  uuid NOT NULL REFERENCES app.companies,
    meter_code  text NOT NULL,
    measured_at timestamptz NOT NULL,
    flow_fwd    double precision CHECK (flow_fwd <> 'NaN' AND abs(flow_fwd) <> 'Infinity'),  -- m³/h; CHECK chặn NaN, vô cực
    flow_rev    double precision CHECK (flow_rev <> 'NaN' AND abs(flow_rev) <> 'Infinity'),  -- m³/h, chiều ngược
    vol_fwd     double precision CHECK (vol_fwd <> 'NaN' AND abs(vol_fwd) <> 'Infinity'),    -- m³, chỉ số cộng dồn
    vol_rev     double precision CHECK (vol_rev <> 'NaN' AND abs(vol_rev) <> 'Infinity'),
    pressure    double precision CHECK (pressure <> 'NaN' AND abs(pressure) <> 'Infinity'),  -- mét cột nước
    received_at timestamptz NOT NULL DEFAULT now(),           -- lúc app nhận (lần điền cột gần nhất)
    PRIMARY KEY (company_id, meter_code, measured_at),
    CHECK (num_nonnulls(flow_fwd, flow_rev, vol_fwd, vol_rev, pressure) > 0)
);
CREATE INDEX bulk_meter_scada_frame ON app.bulk_meter_scada
    (company_id, meter_code, date_bin('15 minutes'::interval, measured_at, '2000-01-01 00:00:00+07'::timestamptz));
CREATE INDEX bulk_meter_scada_received ON app.bulk_meter_scada (company_id, received_at);

-- ---------------------------------------------------------------- 7. alerts

-- Cảnh báo nghi rò: hồ sơ của một vùng, chứa nhiều sự kiện (Lần 1, Lần 2…). Người quyết vòng đời.
CREATE TABLE app.alerts (
    alert_id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id           uuid NOT NULL REFERENCES app.companies,
    alert_no             integer NOT NULL,                    -- hiện "C-0001"
    dma_id               uuid NOT NULL,
    dma_name             text NOT NULL,                       -- tên vùng lúc mở
    state                text NOT NULL DEFAULT 'unassigned'
                         CHECK (state IN ('unassigned', 'assigned', 'reported', 'concluded', 'closed')),
    priority             text NOT NULL DEFAULT 'normal' CHECK (priority IN ('high', 'medium', 'normal')),
    alerted_at           timestamptz NOT NULL,                -- thời điểm cảnh báo: không bao giờ đổi
    leak_started_at      timestamptz,                         -- bắt đầu nghi rò: của lần mới nhất
    latest_excess_m3h    double precision,
    event_count          integer NOT NULL DEFAULT 0,
    -- nhãn đi kèm (không đổi trạng thái). Quá hạn và Thiếu dữ liệu tính lúc đọc.
    flag_close_suggested boolean NOT NULL DEFAULT false,      -- Đề xuất đóng
    flag_new_event       boolean NOT NULL DEFAULT false,      -- Có lần mới
    flag_not_reduced     boolean NOT NULL DEFAULT false,      -- Chưa giảm sau sửa
    flag_urgent          boolean NOT NULL DEFAULT false,      -- Cần xử lý gấp
    team_id              uuid,
    due_date             date,
    assigned_at          timestamptz,
    assigned_by          uuid,
    overdue_notified_at  timestamptz,                         -- đã báo Quá hạn (một lần cho mỗi hạn)
    conclusion_code      text CHECK (conclusion_code IN ('confirmed_leak', 'legit_demand', 'operational_change')),
    conclusion_note      text,
    concluded_at         timestamptz,
    concluded_by         uuid,
    close_reason         text CHECK (close_reason IN ('REPAIRED', 'NO_LEAK_FOUND', 'OPERATIONAL_CHANGE',
                                                      'LEGITIMATE_DEMAND', 'METER_ERROR')),
    close_note           text,
    closed_at            timestamptz,
    closed_by            uuid,
    closed_while_ai_open boolean NOT NULL DEFAULT false,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),  -- mọi thay đổi (người hoặc AI); AI đọc v_ai_closures theo cột này
    UNIQUE (company_id, alert_no),
    UNIQUE (alert_id, company_id),
    FOREIGN KEY (dma_id, company_id) REFERENCES app.dmas (dma_id, company_id),
    FOREIGN KEY (team_id, company_id) REFERENCES app.teams (team_id, company_id),
    CHECK ((state = 'closed') = (closed_at IS NOT NULL)),
    CHECK (state <> 'closed' OR close_reason IS NOT NULL),
    CHECK (state <> 'unassigned' OR team_id IS NULL),
    CHECK (state NOT IN ('assigned', 'reported', 'concluded') OR (team_id IS NOT NULL AND due_date IS NOT NULL)),
    CHECK (state <> 'concluded' OR conclusion_code IS NOT NULL)
);
-- Một vùng chỉ một cảnh báo mở.
CREATE UNIQUE INDEX alerts_one_open_per_dma ON app.alerts (company_id, dma_id) WHERE state <> 'closed';
CREATE INDEX alerts_list ON app.alerts (company_id, state, alerted_at DESC);
CREATE INDEX alerts_team ON app.alerts (company_id, team_id) WHERE state <> 'closed';
CREATE INDEX alerts_updated ON app.alerts (company_id, updated_at);

-- ---------------------------------------------------------------- 8. events

-- Sự kiện chép từ AI: phiên bản mới nhất của mỗi event_code (mọi loại).
-- alert_id + seq_no ("Lần N"): cảnh báo đang chứa sự kiện (chỉ sự kiện nghi rò).
-- Không ràng buộc mã (kind, status…) để AI thêm mã mới không làm hỏng việc gom.
CREATE TABLE app.events (
    company_id         uuid NOT NULL REFERENCES app.companies,
    event_code         text NOT NULL,
    alert_id           uuid,
    seq_no             integer,                               -- "Lần N" trong cảnh báo
    version            integer NOT NULL,
    run_id             bigint NOT NULL,
    changed_at         timestamptz NOT NULL,
    change_reason      text NOT NULL,
    dma_id             uuid NOT NULL,
    meter_codes        text[] NOT NULL DEFAULT '{}',
    kind               text NOT NULL,
    stream             text NOT NULL,
    status             text NOT NULL,
    started_at_est     timestamptz NOT NULL,
    detected_at        timestamptz NOT NULL,
    close_suggested_at timestamptz,
    ended_at           timestamptz,
    retracted_at       timestamptz,
    excess_m3h         double precision,
    lost_m3            double precision,
    trend              text,
    urgent             boolean NOT NULL DEFAULT false,
    severity_reasons   text[] NOT NULL DEFAULT '{}',
    confidence         text NOT NULL,
    confidence_reasons text[] NOT NULL DEFAULT '{}',
    detected_by        text[] NOT NULL DEFAULT '{}',
    op_log_overlap     text[] NOT NULL DEFAULT '{}',
    note               text,
    data_basis         text NOT NULL DEFAULT 'FULL',
    first_copied_at    timestamptz NOT NULL DEFAULT now(),
    copied_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, event_code),
    FOREIGN KEY (alert_id, company_id) REFERENCES app.alerts (alert_id, company_id),
    CHECK ((alert_id IS NULL) = (seq_no IS NULL))
);
CREATE UNIQUE INDEX events_alert_seq ON app.events (alert_id, seq_no) WHERE alert_id IS NOT NULL;
CREATE INDEX events_dma ON app.events (company_id, dma_id);

-- ---------------------------------------------------------------- 9. field_reports

-- Kết quả hiện trường. Sửa được tới khi điều hành viên lưu kết luận (locked_at).
-- Ảnh lưu ở MinIO; bảng chỉ giữ URL.
CREATE TABLE app.field_reports (
    report_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id   uuid NOT NULL,
    alert_id     uuid NOT NULL,
    team_id      uuid NOT NULL,
    client_ref   uuid,                                        -- mã do máy gửi tạo: gửi lại khi mất sóng không tạo bản thứ hai
    result       text NOT NULL CHECK (result IN ('fixed', 'leak_not_fixed', 'no_leak')),
    item_code    text,
    cause_code   text,
    diameter_mm  numeric,
    material     text,
    loss_lpm     numeric,
    started_at   timestamptz,
    ended_at     timestamptz,                                 -- result = fixed: lúc sửa xong (repaired_at cho AI)
    note         text NOT NULL DEFAULT '',
    photo_urls   text[] NOT NULL DEFAULT '{}',
    submitted_at timestamptz NOT NULL DEFAULT now(),
    submitted_by uuid NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    updated_by   uuid,
    locked_at    timestamptz,
    FOREIGN KEY (alert_id, company_id) REFERENCES app.alerts (alert_id, company_id),
    FOREIGN KEY (team_id, company_id) REFERENCES app.teams (team_id, company_id),
    FOREIGN KEY (submitted_by, company_id) REFERENCES app.users (user_id, company_id),
    UNIQUE (company_id, client_ref),
    CHECK (ended_at IS NULL OR started_at IS NULL OR ended_at >= started_at)
);
CREATE INDEX field_reports_alert ON app.field_reports (alert_id, submitted_at);

-- ---------------------------------------------------------------- 10. op_logs

-- Nhật ký vận hành, một dòng cho mỗi nhật ký. Sửa = ghi đè dòng + tăng version + ghi history (bản trước
-- nằm trong history.data). Không xoá hẳn: chỉ huỷ có lý do. dma_ids, meter_codes không có khoá ngoại:
-- BE kiểm đúng công ty.
CREATE TABLE app.op_logs (
    op_log_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id    uuid NOT NULL REFERENCES app.companies,
    version       integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    op_type       text NOT NULL CHECK (op_type IN ('flushing', 'shutoff', 'valve', 'repair', 'pump_change',
                                                   'construction', 'other')),
    start_at      timestamptz NOT NULL,
    end_at        timestamptz NOT NULL,                       -- bắt buộc, có thể là giờ dự kiến
    dma_ids       uuid[] NOT NULL CHECK (cardinality(dma_ids) >= 1),
    meter_codes   text[] NOT NULL DEFAULT '{}',
    note          text NOT NULL DEFAULT '',
    recorded_at   timestamptz NOT NULL DEFAULT now(),         -- lúc ghi phiên bản hiện tại
    recorded_by   uuid NOT NULL,
    cancelled     boolean NOT NULL DEFAULT false,
    cancel_reason text,
    cancelled_at  timestamptz,
    cancelled_by  uuid,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (end_at > start_at),
    CHECK (cancelled = (cancelled_at IS NOT NULL)),
    CHECK (NOT cancelled OR coalesce(btrim(cancel_reason), '') <> '')
);
CREATE INDEX op_logs_dmas ON app.op_logs USING gin (dma_ids);
CREATE INDEX op_logs_time ON app.op_logs (company_id, start_at DESC);

-- ---------------------------------------------------------------- 11. notifications

-- Thông báo trong app, một dòng cho mỗi người nhận.
CREATE TABLE app.notifications (
    notification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id      uuid NOT NULL,
    user_id         uuid NOT NULL,
    kind            text NOT NULL,
    text            text NOT NULL,
    alert_id        uuid,
    created_at      timestamptz NOT NULL DEFAULT now(),
    read_at         timestamptz,
    FOREIGN KEY (user_id, company_id) REFERENCES app.users (user_id, company_id),
    FOREIGN KEY (alert_id, company_id) REFERENCES app.alerts (alert_id, company_id)
);
CREATE INDEX notifications_user ON app.notifications (user_id, created_at DESC);
CREATE INDEX notifications_unread ON app.notifications (user_id) WHERE read_at IS NULL;

-- ---------------------------------------------------------------- 12. history

-- Một bảng lịch sử chung: ai làm gì, lúc nào, với cảnh báo / nhật ký / danh mục nào.
CREATE TABLE app.history (
    history_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id    uuid NOT NULL REFERENCES app.companies,
    at            timestamptz NOT NULL DEFAULT now(),
    actor_user_id uuid,                                       -- trống = hệ thống (AI, việc nền)
    entity_type   text NOT NULL CHECK (entity_type IN ('alert', 'op_log', 'user', 'team', 'meter', 'dma', 'company')),
    entity_id     text NOT NULL,
    action        text NOT NULL,                              -- mã, ví dụ 'assigned', 'event_attached'
    text          text NOT NULL,                              -- câu tiếng Việt viết sẵn để hiện
    data          jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX history_entity ON app.history (company_id, entity_type, entity_id, at);

-- ---------------------------------------------------------------- trigger

-- alerts.updated_at luôn đổi khi cảnh báo hoặc phần v_ai_closures đọc (kết quả hiện trường, lần) đổi.
CREATE FUNCTION app.alerts_set_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$;

CREATE TRIGGER alerts_updated_at BEFORE UPDATE ON app.alerts
    FOR EACH ROW EXECUTE FUNCTION app.alerts_set_updated_at();

CREATE FUNCTION app.touch_parent_alert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.alert_id IS NOT NULL THEN
        UPDATE app.alerts SET updated_at = now() WHERE alert_id = NEW.alert_id;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.alert_id IS DISTINCT FROM NEW.alert_id AND OLD.alert_id IS NOT NULL THEN
        UPDATE app.alerts SET updated_at = now() WHERE alert_id = OLD.alert_id;
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER field_reports_touch_alert AFTER INSERT OR UPDATE ON app.field_reports
    FOR EACH ROW EXECUTE FUNCTION app.touch_parent_alert();

CREATE TRIGGER events_touch_alert AFTER INSERT OR UPDATE OF alert_id, seq_no ON app.events
    FOR EACH ROW EXECUTE FUNCTION app.touch_parent_alert();
