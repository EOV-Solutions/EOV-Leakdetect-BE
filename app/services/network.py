"""Số đo của nhiều DMA, nhiều đồng hồ tổng đặt cạnh nhau (màn Tổng quan). Chỉ cộng trừ, trung bình; không kết luận.

- Khung 15 phút: trung bình các điểm trong khung. Lưu lượng đồng hồ = lưu lượng thuận − lưu lượng nghịch, như AI
  (đối chiếu 23/12 với ai.series: khớp ở mọi khung).
- Lưu lượng DMA: tổng đồng hồ vào − tổng đồng hồ ra, theo hiệu lực của từng dòng app.meters tại khung đó.
  Không có đồng hồ nào gắn, hoặc một đồng hồ thiếu số: khung đó trống.
- Sản lượng ngày (m³) = lưu lượng trung bình × 24. Lưu lượng ban đêm (m³/h) = trung vị các khung 01:00–05:00.
  Có số ở dưới 90% số khung thì để trống.
"""

from datetime import date, datetime, time, timedelta
from statistics import fmean, median
from uuid import UUID

from app.api.scope import VN
from app.db.pool import fetch_all, fetch_one

FRAME = timedelta(minutes=15)
DAY = timedelta(days=1)
PER_DAY = 96
NIGHT = range(4, 20)  # khung 01:00 tới trước 05:00
ENOUGH = 0.9
COMPARE_DAYS = 7  # so với trung bình 7 ngày trước
COMPARE_MIN = 4  # ít hơn chừng này ngày có số thì không so

_FRAMES = """
SELECT b.meter_code, date_bin('15 minutes'::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz) AS ts,
       avg(b.flow_fwd) - coalesce(avg(b.flow_rev), 0) AS q, avg(b.pressure) AS p
FROM app.bulk_meter_scada b
WHERE b.company_id = %(cid)s AND b.meter_code = ANY(%(codes)s) AND b.measured_at >= %(f)s AND b.measured_at < %(t)s
GROUP BY 1, 2
"""

_LINKS = """
SELECT m.meter_code, m.name, m.dma_id, m.sign, m.valid_from, m.valid_to, m.is_active, d.name AS dma_name
FROM app.meters m JOIN app.dmas d ON d.dma_id = m.dma_id
WHERE m.company_id = %(cid)s AND d.is_active
ORDER BY d.name, m.sign DESC, m.meter_code, m.valid_from
"""

Values = list[float | None]


def _floor(at: datetime) -> datetime:
    at = at.astimezone(VN)
    return at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)


def _midnight(d: date) -> datetime:
    return datetime.combine(d, time(), VN)


class Network:
    """Số đo của mọi đồng hồ một công ty trong [start, end), xếp theo khung 15 phút."""

    def __init__(self, company_id: UUID, start: datetime, end: datetime):
        self.start, self.n = start, int((end - start) / FRAME)
        self.links = fetch_all(_LINKS, {"cid": company_id})
        codes = sorted({x["meter_code"] for x in self.links})
        self.q: dict[str, Values] = {c: [None] * self.n for c in codes}
        self.p: dict[str, Values] = {c: [None] * self.n for c in codes}
        for r in fetch_all(_FRAMES, {"cid": company_id, "codes": codes, "f": start, "t": end}):
            i = int((r["ts"] - start) / FRAME)
            self.q[r["meter_code"]][i], self.p[r["meter_code"]][i] = r["q"], r["p"]
        self.dmas = fetch_all(
            "SELECT dma_id, name FROM app.dmas WHERE company_id = %s AND is_active ORDER BY name", (company_id,)
        )

    def _index(self, at: datetime | None) -> int:
        """Khung đầu tiên không sớm hơn `at` (None: hết khoảng)."""
        if at is None:
            return self.n
        return max(0, min(self.n, -((self.start - at) // FRAME)))

    def dma_flow(self, dma_id: UUID) -> Values:
        total: Values = [None] * self.n
        missing = [False] * self.n
        for x in self.links:
            if x["dma_id"] != dma_id:
                continue
            q = self.q[x["meter_code"]]
            for i in range(self._index(x["valid_from"]), self._index(x["valid_to"])):
                if q[i] is None:
                    missing[i] = True
                else:
                    total[i] = (total[i] or 0.0) + x["sign"] * q[i]
        return [None if m else v for v, m in zip(total, missing, strict=True)]

    def meters(self) -> list[dict]:
        """Đồng hồ đang dùng. Thứ tự theo DMA mà đồng hồ đang cấp vào, để màu của đồng hồ khớp màu của DMA đó."""
        rows: dict[str, dict] = {}
        for x in sorted(self.links, key=lambda x: (x["sign"] < 0, x["valid_to"] is not None)):  # sắp ổn định
            if x["is_active"]:
                rows.setdefault(x["meter_code"], {"meter_code": x["meter_code"], "name": x["name"]})
        return list(rows.values())


def _out(values: Values) -> Values:
    return [None if v is None else round(v, 4) for v in values]


def _until(company_id: UUID) -> datetime | None:
    return fetch_one("SELECT readings_until AS at FROM app.companies WHERE company_id = %s", (company_id,))["at"]


def compare_series(company_id: UUID, days: int) -> dict:
    """Lưu lượng của mọi DMA; lưu lượng, áp lực của mọi đồng hồ tổng: `days` ngày tới khung có số mới nhất."""
    at = _until(company_id)
    if at is None:
        return {"from": None, "to": None, "dmas": [], "meters": []}
    end = _floor(at) + FRAME
    net = Network(company_id, end - days * DAY, end)
    return {
        "from": net.start,
        "to": end,
        "dmas": [{**d, "flow": _out(net.dma_flow(d["dma_id"]))} for d in net.dmas],
        "meters": [{**m, "flow": _out(net.q[m["meter_code"]]), "pressure": _out(net.p[m["meter_code"]])}
                   for m in net.meters()],
    }


def _enough(values: Values, want: int) -> list[float]:
    have = [v for v in values if v is not None]
    return have if len(have) >= ENOUGH * want else []


def _latest(values: Values) -> dict:
    """Ngày cuối và trung bình các ngày trước đó."""
    before = [v for v in values[-1 - COMPARE_DAYS:-1] if v is not None]
    return {"value": values[-1], "before": round(fmean(before), 4) if len(before) >= COMPARE_MIN else None}


def dma_days(company_id: UUID, days: int) -> dict:
    """Sản lượng ngày và lưu lượng ban đêm của mọi DMA, `days` ngày tới ngày (đêm) đã qua hết gần nhất."""
    at = _until(company_id)
    if at is None:
        return {"day": None, "night": None, "dmas": []}
    end = _floor(at) + FRAME
    today = end.date()  # ngày chưa hết (hoặc 00:00 của ngày kế khi ngày trước vừa đủ)
    last_day = today - DAY
    last_night = today if end >= _midnight(today) + NIGHT.stop * FRAME else last_day
    first = last_day - (days - 1) * DAY
    net = Network(company_id, _midnight(first), _midnight(today + DAY))
    out = []
    for d in net.dmas:
        flow = net.dma_flow(d["dma_id"])
        by_day = [flow[i:i + PER_DAY] for i in range(0, net.n, PER_DAY)]  # days + 1 ngày, ngày cuối là hôm nay
        volume = [round(fmean(v) * 24, 1) if (v := _enough(x, PER_DAY)) else None for x in by_day[:days]]
        nights = [round(median(v), 4) if (v := _enough([x[i] for i in NIGHT], len(NIGHT))) else None for x in by_day]
        nights = nights[1:] if last_night == today else nights[:-1]
        out.append({**d, "volume": volume, "night": nights, "volume_last": _latest(volume), "night_last": _latest(nights)})
    return {"day": last_day, "night": last_night, "dmas": out}
