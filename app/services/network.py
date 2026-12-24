"""Số đo của nhiều DMA, nhiều đồng hồ tổng đặt cạnh nhau (màn Tổng quan). Chỉ cộng trừ, trung bình; không kết luận.

- Khung 15 phút: trung bình các điểm trong khung. Lưu lượng đồng hồ = lưu lượng thuận − lưu lượng nghịch, như AI
  (đối chiếu 23/12 với ai.series: khớp ở mọi khung).
- Lưu lượng DMA: tổng đồng hồ vào − tổng đồng hồ ra, theo hiệu lực của từng dòng app.meters tại khung đó.
  Không có đồng hồ nào gắn, hoặc một đồng hồ thiếu số: khung đó trống.
- Lưu lượng ban đêm (m³/h) = trung vị các khung 01:00–05:00. Có số ở dưới 90% số khung thì để trống.
- "Mọi khi" = mức giữa (trung vị) của 7 ngày trước, cùng giờ. Không dùng trung bình: một ngày sự cố kéo lệch cả tuần sau.
- Một công ty có thể có vài chục DMA, đồng hồ: biểu đồ đường chỉ đọc số đo của những cái được hỏi (tối đa MAX_LINES),
  bảng ban đêm chỉ đọc số đo 01:00–05:00, bảng màu gom sẵn theo ô (HEAT_STEP) trong SQL.
"""

from datetime import date, datetime, time, timedelta
from math import ceil, floor
from statistics import median
from uuid import UUID

from app.api.scope import VN
from app.core.config import TZ
from app.db.pool import fetch_all, fetch_one

FRAME = timedelta(minutes=15)
DAY = timedelta(days=1)
PER_DAY = 96
NIGHT = range(4, 20)  # khung 01:00 tới trước 05:00
ENOUGH = 0.9
MAX_LINES = 8  # số DMA, số đồng hồ tối đa một lần hỏi
BEFORE_DAYS = 7  # "mọi khi": mức giữa 7 ngày (đêm) trước
BEFORE_MIN = 4  # ít hơn chừng này ngày có số thì không so
HEAT_STEP = {1: timedelta(minutes=30), 7: timedelta(hours=1), 30: timedelta(hours=4)}  # số ngày xem → bề rộng một ô

_FRAMES = """
SELECT b.meter_code, date_bin('15 minutes'::interval, b.measured_at, '2000-01-01 00:00:00+07'::timestamptz) AS ts,
       avg(b.flow_fwd) - coalesce(avg(b.flow_rev), 0) AS q, avg(b.pressure) AS p
FROM app.bulk_meter_scada b
WHERE b.company_id = %(cid)s AND b.meter_code = ANY(%(codes)s) AND b.measured_at >= %(f)s AND b.measured_at < %(t)s
"""
_AT_NIGHT = f"""
  AND (b.measured_at AT TIME ZONE '{TZ}')::time >= '01:00' AND (b.measured_at AT TIME ZONE '{TZ}')::time < '05:00'
"""

# Gom các khung 15 phút thành ô rộng hơn; ô có số ở dưới nửa số khung thì để trống.
_BINS = """
SELECT meter_code, date_bin(%(step)s, ts, '2000-01-01 00:00:00+07'::timestamptz) AS ts,
       CASE WHEN count(q) >= %(need)s THEN avg(q) END AS q, CASE WHEN count(p) >= %(need)s THEN avg(p) END AS p
FROM ({frames}) f GROUP BY 1, 2
"""

Values = list[float | None]


def _floor(at: datetime, step: timedelta = FRAME) -> datetime:
    day = at.astimezone(VN).replace(hour=0, minute=0, second=0, microsecond=0)
    return day + (at - day) // step * step


def _midnight(d: date) -> datetime:
    return datetime.combine(d, time(), VN)


class Frames:
    """Số đo của một số đồng hồ trong [start, end), xếp theo ô rộng `step` (mặc định khung 15 phút)."""

    def __init__(self, company_id: UUID, codes: set[str], start: datetime, end: datetime, *,
                 step: timedelta = FRAME, night_only: bool = False):
        self.start, self.step, self.n = start, step, int((end - start) / step)
        self.q: dict[str, Values] = {c: [None] * self.n for c in codes}
        self.p: dict[str, Values] = {c: [None] * self.n for c in codes}
        if not codes:
            return
        sql = _FRAMES + (_AT_NIGHT if night_only else "") + "GROUP BY 1, 2"
        if step > FRAME:
            sql = _BINS.replace("{frames}", sql)
        q = {"cid": company_id, "codes": list(codes), "f": start, "t": end, "step": step, "need": step / FRAME / 2}
        for r in fetch_all(sql, q):
            i = int((r["ts"] - start) / step)
            self.q[r["meter_code"]][i], self.p[r["meter_code"]][i] = r["q"], r["p"]

    def _at(self, at: datetime | None) -> float:
        """Vị trí của một thời điểm tính theo ô, trong 0..n (None: hết khoảng)."""
        return self.n if at is None else max(0, min(self.n, (at - self.start) / self.step))

    def net_flow(self, links: list[dict]) -> Values:
        """Tổng vào − tổng ra của các dòng app.meters thuộc một DMA. Dòng chỉ hiệu lực một phần ô thì ô đó trống."""
        total: Values = [None] * self.n
        missing = [False] * self.n
        for x in links:
            q = self.q[x["meter_code"]]
            a, b = self._at(x["valid_from"]), self._at(x["valid_to"])
            for i in range(floor(a), ceil(b)):
                if q[i] is None or i < a or i + 1 > b:
                    missing[i] = True
                else:
                    total[i] = (total[i] or 0.0) + x["sign"] * q[i]
        return [None if m else v for v, m in zip(total, missing, strict=True)]


def _dmas(company_id: UUID, only: list[UUID] | None = None) -> list[dict]:
    """DMA đang dùng, kèm các dòng app.meters của nó. DMA của công ty khác hoặc không có thì bỏ qua."""
    q = {"cid": company_id, "only": only}
    where = "" if only is None else "AND d.dma_id = ANY(%(only)s)"
    dmas = fetch_all(
        f"SELECT d.dma_id, d.name FROM app.dmas d WHERE d.company_id = %(cid)s AND d.is_active {where} ORDER BY d.name", q
    )
    links: dict[UUID, list[dict]] = {d["dma_id"]: [] for d in dmas}
    for x in fetch_all(
        f"""SELECT d.dma_id, d.meter_code, d.sign, d.valid_from, d.valid_to
            FROM app.meters d WHERE d.company_id = %(cid)s {where}""", q
    ):
        if x["dma_id"] in links:
            links[x["dma_id"]].append(x)
    return [{**d, "links": links[d["dma_id"]]} for d in dmas]


def _codes(dmas: list[dict]) -> set[str]:
    return {x["meter_code"] for d in dmas for x in d["links"]}


def _out(values: Values) -> Values:
    return [None if v is None else round(v, 4) for v in values]


def _usual(before: Values) -> float | None:
    have = [v for v in before if v is not None]
    return round(median(have), 4) if len(have) >= BEFORE_MIN else None


def _until(company_id: UUID) -> datetime | None:
    return fetch_one("SELECT readings_until AS at FROM app.companies WHERE company_id = %s", (company_id,))["at"]


def compare_series(company_id: UUID, days: int, dma_ids: list[UUID], meter_codes: list[str]) -> dict:
    """Lưu lượng của các DMA, lưu lượng và áp lực của các đồng hồ được hỏi: `days` ngày tới khung có số mới nhất."""
    at = _until(company_id)
    if at is None:
        return {"from": None, "to": None, "dmas": [], "meters": []}
    end = _floor(at) + FRAME
    dmas = _dmas(company_id, dma_ids) if dma_ids else []
    meters = fetch_all(
        """SELECT DISTINCT ON (meter_code) meter_code, name FROM app.meters
           WHERE company_id = %s AND meter_code = ANY(%s) ORDER BY meter_code, valid_from DESC""",
        (company_id, meter_codes),
    ) if meter_codes else []
    fr = Frames(company_id, _codes(dmas) | {m["meter_code"] for m in meters}, end - days * DAY, end)
    return {
        "from": fr.start,
        "to": end,
        "dmas": [{"dma_id": d["dma_id"], "name": d["name"], "flow": _out(fr.net_flow(d["links"]))} for d in dmas],
        "meters": [{**m, "flow": _out(fr.q[m["meter_code"]]), "pressure": _out(fr.p[m["meter_code"]])} for m in meters],
    }


def _night(flow: Values) -> float | None:
    have = [v for v in flow if v is not None]
    return round(median(have), 4) if len(have) >= ENOUGH * len(NIGHT) else None


def _night_band(company_id: UUID, night: datetime) -> dict:
    """Khoảng bình thường AI tính cho một đêm: {meter_code hoặc dma_id: (dưới, trên)}."""
    rows = fetch_all(
        """SELECT meter_code, dma_id, lower, upper FROM ai.series
           WHERE company_id = %s AND quantity = 'flow' AND grain = 'night' AND ts = %s""", (company_id, night)
    )
    return {r["meter_code"] or r["dma_id"]: (r["lower"], r["upper"]) for r in rows}


def dma_nights(company_id: UUID, nights: int) -> dict:
    """Lưu lượng ban đêm của mọi DMA, `nights` đêm tới đêm đã qua hết gần nhất; khoảng bình thường (AI) của đêm đó."""
    at = _until(company_id)
    if at is None:
        return {"night": None, "dmas": []}
    end = _floor(at) + FRAME
    last = end.date() if end >= _midnight(end.date()) + NIGHT.stop * FRAME else end.date() - DAY
    dmas = _dmas(company_id)
    fr = Frames(company_id, _codes(dmas), _midnight(last - (nights - 1) * DAY), _midnight(last + DAY), night_only=True)
    band, at = _night_band(company_id, _midnight(last)), _midnight(last) + NIGHT.start * FRAME
    out = []
    for d in dmas:
        flow = fr.net_flow(d["links"])
        values = [_night(flow[i + NIGHT.start:i + NIGHT.stop]) for i in range(0, fr.n, PER_DAY)]
        # AI lưu kết quả của DMA một đồng hồ theo meter_code, từ hai đồng hồ theo dma_id.
        on = [x["meter_code"] for x in d["links"] if x["valid_from"] <= at and (x["valid_to"] is None or x["valid_to"] > at)]
        low, up = band.get(on[0] if len(on) == 1 else d["dma_id"], (None, None))
        out.append({"dma_id": d["dma_id"], "name": d["name"], "nights": values,
                    "lower": None if low is None else max(0.0, round(low, 4)),  # như /series: lưu lượng không âm
                    "upper": None if up is None else round(up, 4)})
    return {"night": last, "dmas": out}


def against_usual(company_id: UUID, days: int, of: str) -> dict:
    """Mọi DMA (of = "dma_flow") hoặc mọi đồng hồ đang dùng ("meter_flow", "meter_pressure"): số từng ô và mọi khi cùng giờ."""
    at = _until(company_id)
    step = HEAT_STEP[days]
    out = {"from": None, "to": None, "step_minutes": int(step / timedelta(minutes=1)), "rows": []}
    if at is None:
        return out
    end = _floor(at + FRAME, step)  # chỉ những ô đã trọn
    start = end - days * DAY
    first = start - BEFORE_DAYS * DAY
    if of == "dma_flow":
        dmas = _dmas(company_id)
        fr = Frames(company_id, _codes(dmas), first, end, step=step)
        rows = [(d["dma_id"], d["name"], fr.net_flow(d["links"])) for d in dmas]
    else:
        meters = fetch_all(
            """SELECT DISTINCT ON (meter_code) meter_code, name FROM app.meters
               WHERE company_id = %s AND is_active ORDER BY meter_code, valid_from DESC""", (company_id,)
        )
        fr = Frames(company_id, {m["meter_code"] for m in meters}, first, end, step=step)
        have = fr.q if of == "meter_flow" else fr.p
        rows = [(m["meter_code"], m["name"], have[m["meter_code"]]) for m in meters]
    day = int(DAY / step)
    skip = BEFORE_DAYS * day
    out["from"], out["to"] = start, end
    out["rows"] = [
        {"id": i, "name": name, "values": _out(v[skip:]),
         "usual": [_usual(v[k - skip:k:day]) for k in range(skip, len(v))]}
        for i, name, v in rows
    ]
    return out
