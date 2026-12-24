"""Kết quả AI (ai.series, khung 15 phút) gom theo ngày cho màn Tổng quan: DMA nào bất thường lâu, đồng hồ nào tụt áp.

Chỉ đếm, chỉ lấy số nhỏ nhất. Điểm nào bất thường, khoảng bình thường ra sao đều là của AI.
Ngày gần nhất = ngày cuối cùng AI đã phân tích hết. Trước khi có số đo đầu tiên thì để trống, không tính là thiếu dữ liệu.
"""

from datetime import date, datetime, time, timedelta
from itertools import pairwise
from uuid import UUID

from app.api.scope import VN
from app.core.config import TZ
from app.db.pool import fetch_all, fetch_one

DAY = timedelta(days=1)
FRAME = timedelta(minutes=15)
FRAME_MIN = 15

_LAST = """
SELECT max(data_until) AS at FROM ai.run WHERE company_id = %s AND status IN ('SUCCEEDED', 'PARTIAL')
"""

# Mỗi đoạn g: từ a tới trước b, chuỗi của DMA là chuỗi theo đồng hồ (code) hay theo DMA (code trống).
_FLOW_DAYS = f"""
WITH g AS (
    SELECT * FROM unnest(%(dma)s::uuid[], %(code)s::text[], %(a)s::timestamptz[], %(b)s::timestamptz[]) AS g(dma_id, code, a, b)
), x AS (
    SELECT g.dma_id, s.ts, s.value, s.normal, s.is_anomaly FROM g JOIN ai.series s
      ON s.company_id = %(cid)s AND s.meter_code = g.code AND s.quantity = 'flow' AND s.grain = '15m' AND s.ts >= g.a AND s.ts < g.b
    UNION ALL
    SELECT g.dma_id, s.ts, s.value, s.normal, s.is_anomaly FROM g JOIN ai.series s
      ON g.code IS NULL AND s.company_id = %(cid)s AND s.dma_id = g.dma_id AND s.quantity = 'flow' AND s.grain = '15m'
     AND s.ts >= g.a AND s.ts < g.b
)
SELECT dma_id, (ts AT TIME ZONE '{TZ}')::date AS day, count(value)::int AS have,
       count(*) FILTER (WHERE value IS NOT NULL AND normal IS NOT NULL)::int AS judged,
       count(*) FILTER (WHERE is_anomaly)::int AS bad
FROM x GROUP BY 1, 2
"""

_PRESSURE_DAYS = f"""
WITH x AS (
    SELECT s.meter_code, (s.ts AT TIME ZONE '{TZ}')::date AS day, s.ts, s.value, s.lower, s.upper, s.is_anomaly
    FROM ai.series s
    WHERE s.company_id = %(cid)s AND s.meter_code = ANY(%(codes)s) AND s.quantity = 'pressure' AND s.grain = '15m'
      AND s.ts >= %(f)s AND s.ts < %(t)s AND s.value IS NOT NULL
), low AS (
    SELECT DISTINCT ON (meter_code, day) meter_code, day, ts, value, lower, upper FROM x ORDER BY meter_code, day, value, ts
), n AS (
    SELECT meter_code, day, count(lower)::int AS judged, count(*) FILTER (WHERE is_anomaly AND value < lower)::int AS below
    FROM x GROUP BY 1, 2
)
SELECT low.*, n.judged, n.below FROM low JOIN n USING (meter_code, day)
"""


def _midnight(d: date) -> datetime:
    return datetime.combine(d, time(), VN)


def _last_day(company_id: UUID) -> date | None:
    at = fetch_one(_LAST, (company_id,))["at"]
    return None if at is None else (at + FRAME).astimezone(VN).date() - DAY


def _segments(links: list[dict], start: datetime, end: datetime) -> list[tuple[str | None, datetime, datetime]]:
    """Các đoạn trong [start, end) mà AI có phân tích DMA: (mã đồng hồ khi DMA có một đồng hồ, trống khi có nhiều; từ; đến).

    Theo cách AI chọn chuỗi: DMA không có đồng hồ vào thì không phân tích."""
    cuts = {start, end} | {c for x in links for c in (x["valid_from"], x["valid_to"]) if c and start < c < end}
    out = []
    for a, b in pairwise(sorted(cuts)):
        on = [x for x in links if x["valid_from"] <= a and (x["valid_to"] is None or x["valid_to"] > a)]
        if any(x["sign"] > 0 for x in on):
            out.append((on[0]["meter_code"] if len(on) == 1 else None, a, b))
    return out


def _frames(a: datetime, b: datetime) -> int:
    """Số khung 15 phút bắt đầu trong [a, b)."""
    day = _midnight(a.astimezone(VN).date())
    up = lambda at: -((day - at) // FRAME)  # noqa: E731  làm tròn lên đầu khung
    return max(0, up(b) - up(a))


def dma_days(company_id: UUID, days: int) -> dict:
    """Mọi DMA, `days` ngày: số phút lưu lượng AI đánh dấu bất thường, số phút không có lưu lượng."""
    last = _last_day(company_id)
    if last is None:
        return {"day": None, "dmas": []}
    dmas = fetch_all(
        """SELECT d.dma_id, d.name,
                  (SELECT min(f.at) FROM app.meters m CROSS JOIN LATERAL (
                       SELECT b.measured_at AS at FROM app.bulk_meter_scada b
                       WHERE b.company_id = m.company_id AND b.meter_code = m.meter_code ORDER BY b.measured_at LIMIT 1) f
                   WHERE m.dma_id = d.dma_id) AS first_at
           FROM app.dmas d WHERE d.company_id = %s AND d.is_active ORDER BY d.name""", (company_id,))
    links: dict[UUID, list[dict]] = {d["dma_id"]: [] for d in dmas}
    for x in fetch_all("SELECT dma_id, meter_code, sign, valid_from, valid_to FROM app.meters WHERE company_id = %s", (company_id,)):
        if x["dma_id"] in links:
            links[x["dma_id"]].append(x)
    dates = [last - i * DAY for i in reversed(range(days))]
    segs = {k: _segments(v, _midnight(dates[0]), _midnight(last + DAY)) for k, v in links.items()}
    flat = [(k, *s) for k, v in segs.items() for s in v]
    got = {(r["dma_id"], r["day"]): r for r in fetch_all(_FLOW_DAYS, {
        "cid": company_id, "dma": [s[0] for s in flat], "code": [s[1] for s in flat],
        "a": [s[2] for s in flat], "b": [s[3] for s in flat]})}

    def day_of(d: dict, on: date) -> tuple[int | None, int | None]:
        r = got.get((d["dma_id"], on), {"have": 0, "judged": 0, "bad": 0})
        if d["first_at"] is None:
            return None, None
        first = d["first_at"] - (d["first_at"] - _midnight(on)) % FRAME  # cả khung có số đo đầu tiên
        a0, b0 = max(_midnight(on), first), _midnight(on + DAY)
        due = sum(_frames(max(a, a0), min(b, b0)) for _, a, b in segs[d["dma_id"]] if max(a, a0) < min(b, b0))
        return r["bad"] * FRAME_MIN if r["judged"] else None, max(0, due - r["have"]) * FRAME_MIN if due else None

    out = []
    for d in dmas:
        v = [day_of(d, on) for on in dates]
        out.append({"dma_id": d["dma_id"], "name": d["name"], "abnormal": [x[0] for x in v], "missing": [x[1] for x in v]})
    return {"day": last, "dmas": out}


def meter_pressure_days(company_id: UUID, days: int) -> dict:
    """Mọi đồng hồ đang dùng, `days` ngày: áp lực thấp nhất, số phút thấp hơn khoảng bình thường.

    `lowest_at`, `lower`, `upper`: lúc áp lực thấp nhất của ngày cuối và khoảng bình thường đúng lúc đó."""
    last = _last_day(company_id)
    if last is None:
        return {"day": None, "meters": []}
    meters = fetch_all(
        """SELECT DISTINCT ON (meter_code) meter_code, name FROM app.meters
           WHERE company_id = %s AND is_active ORDER BY meter_code, valid_from DESC""", (company_id,))
    dates = [last - i * DAY for i in reversed(range(days))]
    got = {(r["meter_code"], r["day"]): r for r in fetch_all(_PRESSURE_DAYS, {
        "cid": company_id, "codes": [m["meter_code"] for m in meters], "f": _midnight(dates[0]), "t": _midnight(last + DAY)})}
    out = []
    for m in meters:
        rows = [got.get((m["meter_code"], on)) for on in dates]
        end = rows[-1] or {}
        out.append({**m,
                    "lowest": [r and round(r["value"], 4) for r in rows],
                    "below": [r["below"] * FRAME_MIN if r and r["judged"] else None for r in rows],
                    "lowest_at": end.get("ts"), "lower": end.get("lower"), "upper": end.get("upper")})
    return {"day": last, "meters": out}
