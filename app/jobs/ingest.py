"""Việc nền 1: lấy số đo từ eKMap (5 phút một lần, 24/7).

Mỗi (đồng hồ, thông số) lấy tiếp từ điểm cuối đã có trong DB tới hiện tại, nên đồng hồ ngừng gửi rồi gửi
lại thì đoạn thiếu cũng được lấy về (nếu eKMap còn giữ: eKMap chỉ giữ khoảng 60 ngày).
"""

import logging
from datetime import datetime, timedelta
from uuid import UUID

import httpx

from app.core.config import ekmap_api_key, get_settings
from app.db.pool import fetch_all, transaction
from app.integrations import ekmap
from app.services.shared_sql import READING_COLUMNS, READING_UPSERT_SQL

log = logging.getLogger("worker.ingest")

EKMAP_KEEP_DAYS = 60  # eKMap /history chỉ giữ chừng này ngày: mốc cũ hơn thì lấy từ đây
FUTURE_SLACK = timedelta(minutes=10)  # điểm có giờ quá hiện tại chừng này thì bỏ (đồng hồ lệch giờ)
FRAME = timedelta(minutes=15)

_COMPANIES = """
SELECT company_id, code, ekmap_base_url, ekmap_project_id, ekmap_api_key_env, ekmap_params, ekmap_time_is_local
FROM app.companies
WHERE is_active AND ekmap_project_id IS NOT NULL AND ekmap_api_key_env IS NOT NULL
ORDER BY code
"""

# Đồng hồ cần lấy số: đang dùng, đang theo dõi, có mã thiết bị eKMap (một đồng hồ có thể có nhiều dòng vùng).
_METERS = """
SELECT meter_code, min(ekmap_device_id) AS device_id
FROM app.meters
WHERE company_id = %(cid)s AND is_active AND monitored AND ekmap_device_id IS NOT NULL
GROUP BY meter_code
ORDER BY meter_code
"""


def _watermark_sql(col: str) -> str:
    # Mốc riêng từng thông số: một thông số lỗi không kéo mốc của thông số khác.
    return (
        f"SELECT max(measured_at) AS at FROM app.bulk_meter_scada "
        f"WHERE company_id = %(cid)s AND meter_code = %(code)s AND {col} IS NOT NULL"
    )


def data_until_of(last_at: datetime, now: datetime) -> datetime:
    """Đầu khung 15 phút gần nhất đã kết thúc và đã có số (mốc gửi AI)."""
    epoch = datetime(2000, 1, 1, tzinfo=last_at.tzinfo)
    last = epoch + ((last_at - epoch) // FRAME) * FRAME
    done = epoch + ((now - epoch) // FRAME) * FRAME - FRAME
    return min(last, done)


def pending_ai() -> list[tuple[UUID, datetime]]:
    """Công ty có số đo đi trước mốc đã báo AI: [(company_id, data_until)].

    Gồm lần báo trước chưa được, và khung lúc lấy số chưa kết thúc nay đã kết thúc (vòng này không có số mới)."""
    now = datetime.now(ekmap.VN)
    out = []
    for c in fetch_all("""SELECT company_id, readings_until, ai_notified_until FROM app.companies
                          WHERE is_active AND readings_until IS NOT NULL ORDER BY code"""):
        until = data_until_of(c["readings_until"].astimezone(ekmap.VN), now)
        if c["ai_notified_until"] is None or until > c["ai_notified_until"]:
            out.append((c["company_id"], until))
    return out


def _ingest_meter(client: httpx.Client, c: dict, key: str, meter: dict, now: datetime) -> datetime | None:
    """Lấy số một đồng hồ, mọi thông số. Trả thời điểm mới nhất vừa ghi (None = không có điểm mới)."""
    s = get_settings()
    params: dict = c["ekmap_params"] or {}
    floor = now - timedelta(days=EKMAP_KEEP_DAYS)
    rows: dict[datetime, dict] = {}
    for col in READING_COLUMNS:
        p = params.get(col)
        if not p or not p.get("key"):
            continue
        wm = fetch_all(_watermark_sql(col), {"cid": c["company_id"], "code": meter["meter_code"]})[0]["at"]
        start = max(wm or now - timedelta(days=s.INGEST_BACKFILL_DAYS), floor)
        factor = float(p.get("factor") or 1)
        while start < now:
            end = min(start + timedelta(hours=s.INGEST_CHUNK_HOURS), now)
            try:
                pts = ekmap.history(
                    client,
                    base_url=c["ekmap_base_url"],
                    project_id=c["ekmap_project_id"],
                    api_key=key,
                    device_id=meter["device_id"],
                    parameter_key=p["key"],
                    start=start,
                    end=end,
                    time_is_local=c["ekmap_time_is_local"],
                )
            except ekmap.EkmapError as e:
                log.warning("%s %s %s: %s", c["code"], meter["meter_code"], col, e)
                break  # thông số này để vòng sau; mốc chưa đổi nên không mất gì
            for at, v in pts:
                if at > now + FUTURE_SLACK or (wm is not None and at < wm):
                    continue
                rows.setdefault(at, {})[col] = v * factor
            start = end

    if not rows:
        return None
    newest = None
    with transaction() as conn:
        for at in sorted(rows):
            row = {k: None for k in READING_COLUMNS} | rows[at]
            row |= {"company_id": c["company_id"], "meter_code": meter["meter_code"], "measured_at": at,
                    "received_at": None}
            if conn.execute(READING_UPSERT_SQL, row).rowcount:
                newest = at
        if newest is not None:
            conn.execute(
                """UPDATE app.meters SET last_reading_at = greatest(last_reading_at, %(at)s), updated_at = now()
                   WHERE company_id = %(cid)s AND meter_code = %(code)s""",
                {"at": max(rows), "cid": c["company_id"], "code": meter["meter_code"]},
            )
    return newest


def run_company(c: dict, now: datetime | None = None) -> datetime | None:
    """Một công ty. Trả data_until nếu có điểm mới vào DB, không thì None."""
    key = ekmap_api_key(c["ekmap_api_key_env"])
    if not key:
        log.error("%s: thiếu khoá eKMap (biến môi trường %s)", c["code"], c["ekmap_api_key_env"])
        return None
    now = now or datetime.now(ekmap.VN)
    fresh: list[datetime] = []
    with httpx.Client() as client:
        for m in fetch_all(_METERS, {"cid": c["company_id"]}):
            try:
                at = _ingest_meter(client, c, key, m, now)
            except Exception:
                log.exception("%s %s: lỗi khi lấy số", c["code"], m["meter_code"])
                continue
            if at is not None:
                fresh.append(at)
                log.info("%s %s: có số mới tới %s", c["code"], m["meter_code"], at.isoformat())
    if not fresh:
        return None
    with transaction() as conn:
        until = conn.execute(
            """UPDATE app.companies SET readings_until = greatest(readings_until, %(at)s), updated_at = now()
               WHERE company_id = %(cid)s RETURNING readings_until""",
            {"at": max(fresh), "cid": c["company_id"]},
        ).fetchone()["readings_until"]
    return data_until_of(until.astimezone(ekmap.VN), now)


def run_all() -> list[tuple[UUID, datetime]]:
    """Chạy một vòng cho mọi công ty đang hoạt động có cấu hình eKMap.

    Trả [(company_id, data_until)] của các công ty vừa có điểm đo MỚI vào DB. Lỗi của một công ty,
    một đồng hồ hay một thông số không làm dừng phần còn lại.
    """
    out = []
    for c in fetch_all(_COMPANIES):
        try:
            until = run_company(c)
        except Exception:
            log.exception("%s: lỗi khi lấy số", c["code"])
            continue
        if until is not None:
            out.append((c["company_id"], until))
    return out
