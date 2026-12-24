"""Nước vào, nước ra, còn lại của một DMA, từng khung 15 phút (màn Bản đồ, khung DMA). Chỉ cộng trừ, trung bình.

- Lưu lượng đồng hồ theo khung 15 phút, thuận − nghịch, như network.Frames. Đồng hồ chỉ tính trong lúc nó gắn với DMA.
- Khung thiếu số của bất kỳ đồng hồ nào đang gắn thì vào, ra, còn lại để trống; đồng hồ nào có số thì vẫn có số của nó.
- Trước khi DMA có đồng hồ thì chưa có khung. Khoảng chọn dài quá số cuối thì vẫn có khung tới hết khoảng, để trống.
"""

from datetime import datetime
from math import ceil, floor
from uuid import UUID

from app.db.pool import fetch_all
from app.services.network import FRAME, Frames, Values, _codes, _dmas, _floor, _until


def _ceil(at: datetime) -> datetime:
    down = _floor(at)
    return down if down == at else down + FRAME


def _side(meters: list[dict], values: Values, sign: int) -> float | None:
    """Tổng một chiều; không có đồng hồ nào ở chiều đó thì trống."""
    have = [v for m, v in zip(meters, values, strict=True) if m["sign"] == sign and v is not None]
    return round(sum(have), 2) if have else None


def _net(flow_in: float | None, flow_out: float | None) -> float | None:
    return None if flow_in is None and flow_out is None else round((flow_in or 0) - (flow_out or 0), 2)


def dma_balance(company_id: UUID, dma_id: UUID, start: datetime, end: datetime) -> dict:
    out = {"from": None, "meters": [], "flows": [], "in": [], "out": [], "net": [],
           "avg_in": None, "avg_out": None, "avg_net": None}
    dmas = _dmas(company_id, [dma_id])
    if _until(company_id) is None or not dmas or not dmas[0]["links"]:
        return out
    first, last = max(_floor(start), _ceil(min(x["valid_from"] for x in dmas[0]["links"]))), _ceil(end)
    if last <= first:
        return out
    links = [x for x in dmas[0]["links"]
             if x["valid_from"] < last and (x["valid_to"] is None or x["valid_to"] > first)]
    names = {r["meter_code"]: r["name"] for r in fetch_all(
        "SELECT meter_code, name FROM app.meters WHERE company_id = %s AND dma_id = %s", (company_id, dma_id))}
    # Vào trước, ra sau. Đồng hồ đổi chiều giữa chừng thì có hai dòng.
    keys = sorted({(-x["sign"], x["meter_code"]) for x in links})
    meters = [{"meter_code": code, "name": names[code], "sign": -neg} for neg, code in keys]

    f = Frames(company_id, _codes([{"links": links}]), first, last)
    flow: dict[tuple[int, str], Values] = {k: [None] * f.n for k in keys}
    linked, missing = [False] * f.n, [False] * f.n
    for x in links:
        q, mine = f.q[x["meter_code"]], flow[(-x["sign"], x["meter_code"])]
        a, b = f._at(x["valid_from"]), f._at(x["valid_to"])
        for i in range(floor(a), ceil(b)):
            linked[i] = True
            if q[i] is None or i < a or i + 1 > b:
                missing[i] = True
            else:
                mine[i] = q[i]

    flows = [[None if v is None else round(v, 2) for v in flow[key]] for key in keys]
    sides: dict[str, Values] = {"in": [], "out": [], "net": []}
    for i, values in enumerate(zip(*flows, strict=True)):
        whole = linked[i] and not missing[i]
        flow_in, flow_out = (_side(meters, values, 1), _side(meters, values, -1)) if whole else (None, None)
        sides["in"].append(flow_in)
        sides["out"].append(flow_out)
        sides["net"].append(_net(flow_in, flow_out))

    full = sum(v is not None for v in sides["net"])

    def average(side: str) -> float | None:
        have = [v for v in sides[side] if v is not None]
        return round(sum(have) / full, 2) if have else None

    avg_in, avg_out = average("in"), average("out")
    return {"from": first, "meters": meters, "flows": flows, **sides,
            "avg_in": avg_in, "avg_out": avg_out, "avg_net": _net(avg_in, avg_out)}
