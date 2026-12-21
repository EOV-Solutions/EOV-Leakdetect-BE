-- EOV LeakDetect · schema app · 4 bản xem cho AI + tài khoản ai_reader
-- Căn cứ: hợp đồng AI – App 1.0 mục 3; tra-loi-doi-ai-ma-dinh-danh.md mục 3 (uuid, dma_id, dma_name).
-- ai_reader chỉ có SELECT trên 4 bản xem; bản xem chạy bằng quyền chủ schema nên không cần quyền trên bảng.

-- 3.1 Số đo theo khung 15 phút (khung tính từ measured_at, giờ VN).
-- Một dòng cho mỗi (đồng hồ, khung, lúc nhận): giá trị là trung bình các điểm của khung
-- đã nhận tới lúc đó. Điểm về sau trong cùng khung tạo thêm một dòng với received_at mới hơn,
-- nên AI chọn "dòng có received_at mới nhất không muộn hơn mốc" là đúng như "lúc đó biết gì".
-- Không có điểm nào thì không có dòng. Thông số không có điểm thì cột đó trống (không phải 0).
-- Chỉ đồng hồ thuộc diện phân tích (monitored).
CREATE VIEW app.v_ai_readings AS
SELECT s.company_id,
       s.meter_code,
       s.frame_at AS measured_at,
       a.flow_m3h,
       a.flow_rev_m3h,
       a.pressure,
       a.vol_fwd_m3,
       a.vol_rev_m3,
       s.received_at
FROM (
    SELECT DISTINCT b.company_id, b.meter_code,
           date_bin('15 minutes'::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz) AS frame_at,
           b.received_at
    FROM app.bulk_meter_scada b
    WHERE EXISTS (SELECT 1 FROM app.meters m
                  WHERE m.company_id = b.company_id AND m.meter_code = b.meter_code AND m.monitored)
) s
CROSS JOIN LATERAL (
    SELECT avg(p.flow_fwd) AS flow_m3h,
           avg(p.flow_rev) AS flow_rev_m3h,
           avg(p.pressure) AS pressure,
           avg(p.vol_fwd)  AS vol_fwd_m3,
           avg(p.vol_rev)  AS vol_rev_m3
    FROM app.bulk_meter_scada p
    WHERE p.company_id = s.company_id
      AND p.meter_code = s.meter_code
      AND date_bin('15 minutes'::interval, p.measured_at, '2000-01-01 00:00:00+07'::timestamptz) = s.frame_at
      AND p.received_at <= s.received_at
) a;

-- 3.2 Đồng hồ – vùng, đủ lịch sử (cả dòng đã đóng). Mỗi dòng của app.meters là một cặp.
CREATE VIEW app.v_ai_meter_dma AS
SELECT m.company_id,
       m.meter_code,
       m.dma_id,
       d.name AS dma_name,
       m.sign,
       m.valid_from,
       m.valid_to,
       m.monitored,
       m.name AS meter_name
FROM app.meters m
JOIN app.dmas d ON d.dma_id = m.dma_id;

-- 3.3 Nhật ký vận hành: một dòng cho mỗi (nhật ký, vùng), kể cả nhật ký đã huỷ. Chỉ phiên bản hiện tại
-- (version tăng mỗi lần sửa). meter_code: đồng hồ khi nhật ký chọn đúng một đồng hồ, trống khi không chọn
-- hoặc chọn nhiều; meter_codes: mọi đồng hồ đã chọn.
CREATE VIEW app.v_ai_op_logs AS
SELECT o.company_id,
       o.op_log_id,
       o.version,
       u.dma_id,
       d.name AS dma_name,
       CASE WHEN cardinality(o.meter_codes) = 1 THEN o.meter_codes[1] END AS meter_code,
       o.meter_codes,
       o.op_type,
       o.start_at,
       o.end_at,
       o.recorded_at,
       o.cancelled,
       o.cancel_reason,
       o.cancelled_at
FROM app.op_logs o
CROSS JOIN LATERAL unnest(o.dma_ids) AS u(dma_id)
LEFT JOIN app.dmas d ON d.dma_id = u.dma_id AND d.company_id = o.company_id;

-- 3.4 Kết luận và đóng: một dòng cho mỗi cảnh báo.
-- inspected/leak_found/cause theo kết quả hiện trường mới nhất; repaired_at theo kết quả "đã sửa xong" mới nhất.
CREATE VIEW app.v_ai_closures AS
SELECT a.company_id,
       a.alert_id,
       a.dma_id,
       coalesce((SELECT array_agg(e.event_code ORDER BY e.seq_no)
                 FROM app.events e WHERE e.alert_id = a.alert_id), '{}'::text[]) AS event_codes,
       (fr.report_id IS NOT NULL) AS inspected,
       CASE WHEN fr.report_id IS NULL THEN NULL ELSE fr.result IN ('fixed', 'leak_not_fixed') END AS leak_found,
       rp.repaired_at,
       fr.cause_code AS cause,
       a.conclusion_code AS conclusion,
       a.concluded_at,
       a.closed_at,
       a.close_reason,
       a.closed_while_ai_open,
       a.updated_at
FROM app.alerts a
LEFT JOIN LATERAL (
    SELECT r.report_id, r.result, r.cause_code
    FROM app.field_reports r
    WHERE r.alert_id = a.alert_id
    ORDER BY r.submitted_at DESC, r.report_id DESC
    LIMIT 1
) fr ON true
LEFT JOIN LATERAL (
    SELECT coalesce(r.ended_at, r.submitted_at) AS repaired_at
    FROM app.field_reports r
    WHERE r.alert_id = a.alert_id AND r.result = 'fixed'
    ORDER BY r.submitted_at DESC, r.report_id DESC
    LIMIT 1
) rp ON true;

-- Tài khoản cho AI. Tạo không mật khẩu; bên giữ máy chủ đặt: ALTER ROLE ai_reader PASSWORD '…';
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ai_reader') THEN
        CREATE ROLE ai_reader LOGIN;
    END IF;
END $$;

GRANT USAGE ON SCHEMA app TO ai_reader;
GRANT SELECT ON app.v_ai_readings, app.v_ai_meter_dma, app.v_ai_op_logs, app.v_ai_closures TO ai_reader;
