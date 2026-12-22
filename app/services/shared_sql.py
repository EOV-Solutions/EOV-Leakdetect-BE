"""Quy tắc tính lúc đọc, dùng chung cho mọi gói (tệp chung, trưởng nhóm giữ). Một quy tắc chỉ viết một chỗ.

- Quá hạn: cảnh báo 'assigned' (đội đang làm) có hạn trước hôm nay (ngày giờ VN).
- Mất tín hiệu: đồng hồ không có điểm đo nào (app.bulk_meter_scada) trong METER_NO_DATA_MINUTES (60) phút gần nhất.
- Trạng thái DMA trên bản đồ (chỉ 3): Nghi rò rỉ nếu DMA có cảnh báo đang mở; không thì Thiếu dữ liệu nếu
  ai.dma_status báo INSUFFICIENT, hoặc kết quả AI đã cũ (analysed_until quá METER_NO_DATA_MINUTES), hoặc có đồng hồ
  đang gắn (đang hiệu lực, monitored) Mất tín hiệu; còn lại Bình thường. Kết quả AI chỉ đúng tới analysed_until.
- Ghi số đo: READING_UPSERT_SQL, một dòng cho mỗi (đồng hồ, thời điểm); chỉ điền cột còn trống.
- Nhãn cảnh báo: 4 nhãn lưu ở bảng (do gom và thao tác người đặt) + Quá hạn, Thiếu dữ liệu tính lúc đọc.
"""

from app.core.config import TZ, get_settings

TODAY_VN = f"(now() AT TIME ZONE '{TZ}')::date"

# Dùng với bí danh bảng alerts là "a".
OVERDUE_EXPR = f"(a.state = 'assigned' AND a.due_date < {TODAY_VN})"


def _no_data_interval() -> str:
    return f"interval '{int(get_settings().METER_NO_DATA_MINUTES)} minutes'"


def sending_expr(last_at: str) -> str:
    """'ok' | 'no_data' theo thời điểm điểm đo mới nhất `last_at` (biểu thức SQL)."""
    return f"(CASE WHEN {last_at} >= now() - {_no_data_interval()} THEN 'ok' ELSE 'no_data' END)"


def last_reading_lateral(alias: str = "m", name: str = "lr") -> str:
    """LEFT JOIN LATERAL lấy lúc đo mới nhất (`{name}.at`) của đồng hồ có bí danh `alias` (dùng index khoá chính)."""
    return (
        f"LEFT JOIN LATERAL (SELECT max(b.measured_at) AS at FROM app.bulk_meter_scada b "
        f"WHERE b.company_id = {alias}.company_id AND b.meter_code = {alias}.meter_code) {name} ON true"
    )


# Điều kiện "đồng hồ đang gắn vùng d" (bí danh dòng meters: l).
LINK_CURRENT = "l.valid_from <= now() AND (l.valid_to IS NULL OR l.valid_to > now())"


# Kết quả AI của vùng (bí danh ds) đã cũ: chỉ nói được tình trạng tới analysed_until. AI chưa có dòng: false.
AI_STALE_EXPR = (
    f"(ds.dma_id IS NOT NULL AND (ds.analysed_until IS NULL OR ds.analysed_until < now() - {_no_data_interval()}))"
)


# Mọi DMA của một công ty, kèm trạng thái bản đồ. Tham số: %(cid)s. Dùng như bảng con: SELECT … FROM (DMA_STATUS_SQL) x.
DMA_STATUS_SQL = f"""
SELECT d.dma_id, d.company_id, d.name, d.is_active,
       CASE WHEN oa.alert_id IS NOT NULL THEN 'leak'
            WHEN ds.data_status = 'INSUFFICIENT' OR {AI_STALE_EXPR} OR nd.missing THEN 'insufficient'
            ELSE 'normal' END AS map_status,
       CASE WHEN ds.data_status = 'INSUFFICIENT' THEN coalesce(ds.insufficient_reason, 'MISSING')
            WHEN {AI_STALE_EXPR} OR nd.missing THEN 'MISSING' END AS insufficient_reason,
       ds.analysed_until,
       (SELECT count(DISTINCT l.meter_code) FROM app.meters l
         WHERE l.company_id = d.company_id AND l.dma_id = d.dma_id AND {LINK_CURRENT})::int AS meter_count,
       oa.alert_id AS open_alert_id, oa.alert_no AS open_alert_seq, c.alert_prefix
FROM app.dmas d
JOIN app.companies c ON c.company_id = d.company_id
LEFT JOIN app.alerts oa ON oa.company_id = d.company_id AND oa.dma_id = d.dma_id AND oa.state <> 'closed'
LEFT JOIN ai.dma_status ds ON ds.company_id = d.company_id AND ds.dma_id = d.dma_id
CROSS JOIN LATERAL (
    SELECT EXISTS (
        SELECT 1 FROM app.meters l
        WHERE l.company_id = d.company_id AND l.dma_id = d.dma_id AND {LINK_CURRENT} AND l.monitored AND l.is_active
          AND NOT EXISTS (SELECT 1 FROM app.bulk_meter_scada b
                          WHERE b.company_id = l.company_id AND b.meter_code = l.meter_code
                            AND b.measured_at >= now() - {_no_data_interval()})
    ) AS missing
) nd
WHERE d.company_id = %(cid)s
"""

# Nhãn của cảnh báo (bí danh "a"), trả mảng text theo thứ tự hiển thị. Cần LEFT JOIN ai.dma_status ds theo DMA.
ALERT_FLAGS_EXPR = f"""
array_remove(ARRAY[
    CASE WHEN a.state <> 'closed' AND a.flag_urgent THEN 'urgent' END,
    CASE WHEN {OVERDUE_EXPR} THEN 'overdue' END,
    CASE WHEN a.state <> 'closed' AND a.flag_new_event THEN 'new_event' END,
    CASE WHEN a.state <> 'closed' AND a.flag_not_reduced THEN 'not_reduced_after_repair' END,
    CASE WHEN a.state <> 'closed' AND a.flag_close_suggested THEN 'close_suggested' END,
    CASE WHEN a.state <> 'closed' AND (ds.data_status = 'INSUFFICIENT' OR {AI_STALE_EXPR}) THEN 'insufficient_data' END
], NULL)
"""


READING_COLUMNS = ("flow_fwd", "flow_rev", "vol_fwd", "vol_rev", "pressure")

# Ghi một điểm đo. Tham số: company_id, meter_code, measured_at, 5 cột (None = không có số),
# received_at (None = now(); chỉ test truyền giờ khác).
# Đã có dòng cùng thời điểm: chỉ điền cột còn trống (không ghi đè số đã có), và chỉ khi đó mới đổi received_at.
# Dòng không có cột nào (cả 5 là None) bị CHECK chặn: worker bỏ qua trước khi ghi.
READING_UPSERT_SQL = (
    "INSERT INTO app.bulk_meter_scada AS b (company_id, meter_code, measured_at, "
    + ", ".join(READING_COLUMNS)
    + ", received_at) VALUES (%(company_id)s, %(meter_code)s, %(measured_at)s, "
    + ", ".join(f"%({c})s" for c in READING_COLUMNS)
    + ", coalesce(%(received_at)s::timestamptz, now())) ON CONFLICT (company_id, meter_code, measured_at) DO UPDATE SET "
    + ", ".join(f"{c} = coalesce(b.{c}, EXCLUDED.{c})" for c in READING_COLUMNS)
    + ", received_at = EXCLUDED.received_at WHERE "
    + " OR ".join(f"(b.{c} IS NULL AND EXCLUDED.{c} IS NOT NULL)" for c in READING_COLUMNS)
)
