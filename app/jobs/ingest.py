"""Việc nền 1: lấy số đo từ eKMap (5 phút một lần, 24/7).

Mỗi (đồng hồ, thông số) lấy tiếp từ điểm cuối đã có trong DB tới hiện tại, nên đồng hồ ngừng gửi rồi gửi
lại, hay số trong DB bị xoá từ một mốc tới hết, thì đoạn thiếu cũng được lấy về (lùi tối đa GAP_DAYS). Xoá một
đoạn ở giữa thì không tự lấy lại. Thông số chưa có điểm nào thì lấy từ đầu (lùi INGEST_FIRST_DAYS).

Cùng một thông số, mỗi loại đồng hồ đặt tên kênh một khác: "Flow 1" hay "Foward Flow" (đúng chữ trên eKMap).
companies.ekmap_params: `key` là tên thường gặp, `alt` là các tên khác; kênh này không có số thì hỏi tên kế.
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

GAP_DAYS = 60  # đồng hồ đã có số mà ngừng quá chừng này ngày: chỉ hỏi chừng này ngày gần nhất
FUTURE_SLACK = timedelta(minutes=10)  # điểm có giờ quá hiện tại chừng này thì bỏ (đồng hồ lệch giờ)

_COMPANIES = """
SELECT company_id, code, ekmap_base_url, ekmap_project_id, ekmap_api_key_env, ekmap_params, ekmap_time_is_local,
       readings_until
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


# (công ty, đồng hồ, thông số) đã hỏi từ đầu mà eKMap không có số: các vòng sau chỉ hỏi INGEST_BACKFILL_DAYS ngày.
_empty: set[tuple[UUID, str, str]] = set()


def _watermark_sql(col: str) -> str:
    # Mốc riêng từng thông số: một thông số lỗi không kéo mốc của thông số khác.
    return (
        f"SELECT max(measured_at) AS at FROM app.bulk_meter_scada "
        f"WHERE company_id = %(cid)s AND meter_code = %(code)s AND {col} IS NOT NULL"
    )


# Điểm đo mới nhất đang có trong DB, của các đồng hồ đang theo dõi (theo khoá chính, không quét bảng).
_READINGS_UNTIL = """
SELECT max(b.at) AS at
FROM (SELECT DISTINCT meter_code FROM app.meters WHERE company_id = %(cid)s AND is_active AND monitored) m
CROSS JOIN LATERAL (SELECT max(measured_at) AS at FROM app.bulk_meter_scada
                    WHERE company_id = %(cid)s AND meter_code = m.meter_code) b
"""


def readings_until(company_id: UUID) -> datetime | None:
    """Số đo đang có tới đâu, đọc thẳng từ số đo nên số bị xoá thì mốc cũng lùi."""
    return fetch_all(_READINGS_UNTIL, {"cid": company_id})[0]["at"]


def _save_marks(company_id: UUID) -> None:
    """companies.readings_until, meters.last_reading_at theo đúng số đang có trong DB."""
    with transaction() as conn:
        conn.execute(
            f"""UPDATE app.companies c SET readings_until = r.at, updated_at = now() FROM ({_READINGS_UNTIL}) r
                WHERE c.company_id = %(cid)s AND c.readings_until IS DISTINCT FROM r.at""",
            {"cid": company_id},
        )
        conn.execute(
            """UPDATE app.meters m SET last_reading_at = r.at, updated_at = now()
               FROM (SELECT x.meter_code, (SELECT max(measured_at) FROM app.bulk_meter_scada b
                                           WHERE b.company_id = %(cid)s AND b.meter_code = x.meter_code) AS at
                     FROM (SELECT DISTINCT meter_code FROM app.meters WHERE company_id = %(cid)s) x) r
               WHERE m.company_id = %(cid)s AND m.meter_code = r.meter_code AND m.last_reading_at IS DISTINCT FROM r.at""",
            {"cid": company_id},
        )


def hm(at: datetime | None) -> str:
    return f"{at.astimezone(ekmap.VN):%d/%m %H:%M}" if at else "(chưa có)"


def _ingest_meter(client: httpx.Client, c: dict, key: str, meter: dict, now: datetime) -> bool:
    """Lấy số một đồng hồ, mọi thông số. Trả False nếu có thông số eKMap trả lỗi (lấy chưa đủ)."""
    s = get_settings()
    params: dict = c["ekmap_params"] or {}
    floor = now - timedelta(days=GAP_DAYS)
    rows: dict[datetime, dict] = {}
    ok, last = True, None  # last: điểm cuối đang có của đồng hồ
    for col in READING_COLUMNS:
        p = params.get(col)
        if not p or not p.get("key"):
            continue
        wm = fetch_all(_watermark_sql(col), {"cid": c["company_id"], "code": meter["meter_code"]})[0]["at"]
        last = max(filter(None, (last, wm)), default=None)
        chan = (c["company_id"], meter["meter_code"], col)
        first_days = s.INGEST_BACKFILL_DAYS if chan in _empty else s.INGEST_FIRST_DAYS
        start = max(wm, floor) if wm else now - timedelta(days=first_days)
        got = False
        factor = float(p.get("factor") or 1)
        while start < now:
            end = min(start + timedelta(hours=s.INGEST_CHUNK_HOURS), now)
            try:
                for name in [p["key"], *(p.get("alt") or [])]:
                    pts = ekmap.history(
                        client,
                        base_url=c["ekmap_base_url"],
                        project_id=c["ekmap_project_id"],
                        api_key=key,
                        device_id=meter["device_id"],
                        parameter_key=name,
                        start=start,
                        end=end,
                        time_is_local=c["ekmap_time_is_local"],
                    )
                    if pts:
                        break
            except ekmap.EkmapError as e:
                log.warning("%s %s %s: %s", c["code"], meter["meter_code"], col, e)
                ok = False
                break  # thông số này để vòng sau; mốc chưa đổi nên không mất gì
            for at, v in pts:
                if at > now + FUTURE_SLACK or (wm is not None and at < wm):
                    continue
                rows.setdefault(at, {})[col] = v * factor
            got = got or bool(pts)
            start = end
        else:
            if wm is None and not got:
                _empty.add(chan)

    n = 0
    if rows:
        with transaction() as conn:
            for at in sorted(rows):
                row = {k: None for k in READING_COLUMNS} | rows[at]
                row |= {"company_id": c["company_id"], "meter_code": meter["meter_code"], "measured_at": at,
                        "received_at": None}
                n += conn.execute(READING_UPSERT_SQL, row).rowcount
    if n:
        log.info("%s %s: số trong DB tới %s, lấy thêm %s điểm từ eKMap, nay tới %s", c["code"], meter["meter_code"],
                 hm(last), n, hm(max(rows)))
    return ok


def run_company(c: dict, now: datetime | None = None) -> bool:
    """Một công ty. Trả False nếu lấy chưa đủ: thiếu khoá, hoặc có đồng hồ, thông số bị lỗi."""
    key = ekmap_api_key(c["ekmap_api_key_env"])
    if not key:
        log.error("%s: thiếu khoá eKMap (biến môi trường %s)", c["code"], c["ekmap_api_key_env"])
        return False
    now = now or datetime.now(ekmap.VN)
    had, have = c["readings_until"], readings_until(c["company_id"])
    if had and (have is None or have < had):
        log.warning("%s: số đo trong DB chỉ còn tới %s (trước đây tới %s), lấy bù từ eKMap", c["code"], hm(have), hm(had))
    todo = fetch_all(_METERS, {"cid": c["company_id"]})
    with httpx.Client() as client:
        for again in (False, True):  # đồng hồ nào lỗi thì gọi lại một lần, sau khi lấy xong các đồng hồ khác
            failed = []
            for m in todo:
                try:
                    ok = _ingest_meter(client, c, key, m, now)
                except Exception:
                    log.exception("%s %s: lỗi khi lấy số", c["code"], m["meter_code"])
                    ok = False
                if not ok:
                    failed.append(m)
            if not failed:
                break
            log.warning("%s: chưa lấy đủ số của %s, %s", c["code"], ", ".join(m["meter_code"] for m in failed),
                        "đã gọi lại vẫn lỗi, để vòng sau" if again else "gọi lại một lần")
            todo = failed
    _save_marks(c["company_id"])
    return not failed


def run_all() -> set[UUID]:
    """Chạy một vòng cho mọi công ty đang hoạt động có cấu hình eKMap.

    Trả các công ty lấy chưa đủ (eKMap lỗi): việc báo AI chờ vòng sau. Lỗi của một công ty, một đồng hồ
    hay một thông số không làm dừng phần còn lại.
    """
    incomplete = set()
    for c in fetch_all(_COMPANIES):
        try:
            ok = run_company(c)
        except Exception:
            log.exception("%s: lỗi khi lấy số", c["code"])
            ok = False
        if not ok:
            incomplete.add(c["company_id"])
    return incomplete
