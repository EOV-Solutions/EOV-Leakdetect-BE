"""Dữ liệu danh mục ban đầu của Hà Nội (Hawacom).

Chốt 22/12 (thay vùng gộp 44.1 + 44.3 + 44.4 ngày 21/12): 5 DMA độc lập, uuid của đội AI.
  - 34-DMA1: 81087 vào.
  - DMA 44.1: 70101 vào; 70201, 70301, 70401 ra.
  - DMA 44.2: 70201 vào. DMA 44.3: 70301 vào. DMA 44.4: 70401 vào.
  - 44.3, 44.4 tính từ 01/12/2026 09:00: trước đó đồng hồ Đông đo chung cho cả thôn Đoài.
app.meters: 8 dòng. Vị trí 70301, 70401 lấy từ danh sách thiết bị eKMap (GIS không vẽ). Hình học (ranh vùng, vị trí đồng hồ) đọc từ app/db/seed_data/
(chép từ GIS Hawacom, chỉ giữ hình học và tên). Chạy lại nhiều lần không sao.

    python -m app.db.seed_hanoi                 # danh mục

Tài khoản người dùng tạo qua API quản trị hệ thống (/system/companies/{id}/users), không có trong seed.
"""

import argparse
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

VN = ZoneInfo("Asia/Ho_Chi_Minh")
SEED_DATA = Path(__file__).resolve().parent / "seed_data"

COMPANY_ID = UUID("ce7b4808-94b8-4d04-80ba-d88a01f82c87")
COMPANY = {
    "company_id": COMPANY_ID,
    "code": "hanoi",
    "name": "Nước sạch Hà Nội",
    "ekmap_project_id": "677f402b3feebf1b3b2ead56",
    "ekmap_api_key_env": "EKMAP_KEY_HANOI",  # khoá nằm ở biến môi trường này, không ở DB
    "ekmap_params": {
        "flow_fwd": {"key": "Flow 1", "alt": ["Foward Flow"], "factor": 1},  # 70401 dùng tên thứ hai, đúng chữ eKMap
        "flow_rev": {"key": "Flow 2", "alt": ["Reverse Flow"], "factor": 1},
        "pressure": {"key": "Pressure 1", "factor": 1},
        "vol_fwd": None,
        "vol_rev": None,
    },
}

DMA_34 = UUID("f009ce97-452d-43f2-aef3-2b731d87f745")  # uuid đội AI
DMA_442 = UUID("87869270-acc5-4b05-9c97-2d2d8ac784d5")  # uuid đội AI
DMA_441 = UUID("0ac3bbb3-a231-44fc-8b20-bc7c695445f3")  # uuid đội AI
DMA_443 = UUID("6135e24d-cb8c-45f8-8470-538530abb5ca")  # uuid đội AI
DMA_444 = UUID("3652e898-5fcd-4836-9ea7-bc21534d2977")  # uuid đội AI

# (dma_id, tên hiển thị, các ranh GIS ghép thành vùng)
DMAS = [
    (DMA_34, "34-DMA1", ["34-DMA1"]),
    (DMA_441, "DMA 44.1", ["DMA 44.1"]),
    (DMA_442, "DMA 44.2", ["DMA 44.2"]),
    (DMA_443, "DMA 44.3", ["DMA 44.3"]),
    (DMA_444, "DMA 44.4", ["DMA 44.4"]),
]

# meter_code (device_key eKMap) → (tên, _id eKMap)
METERS = {
    "81087": ("BD75 - Ngõ 75 Yên Phụ", "6780a316ebce5bfc3baa0d1d"),
    "70101": ("Tổng cấp Kim Nỗ", "6780a31febce5bfc3baa0f83"),
    "70201": ("Thôn Thọ Đa - Bắc", "6780a31febce5bfc3baa0f85"),
    "70301": ("Thôn Đông", "6780a31febce5bfc3baa0f87"),
    "70401": ("Thôn Đoài", "6780a31febce5bfc3baa0f89"),
}

FROM_START = datetime(2026, 10, 1, 0, 0, tzinfo=VN)
FROM_SPLIT = datetime(2026, 12, 1, 9, 0, tzinfo=VN)  # Đoài bắt đầu có đồng hồ đo riêng

# Dòng của app.meters: (meter_code, dma_id, sign, valid_from)
LINKS = [
    ("81087", DMA_34, 1, FROM_START),
    ("70201", DMA_442, 1, FROM_START),
    ("70301", DMA_443, 1, FROM_SPLIT),
    ("70401", DMA_444, 1, FROM_SPLIT),
    ("70101", DMA_441, 1, FROM_START),
    ("70201", DMA_441, -1, FROM_START),
    ("70301", DMA_441, -1, FROM_START),
    ("70401", DMA_441, -1, FROM_START),
]


def _features(name: str) -> list[dict]:
    return json.loads((SEED_DATA / name).read_text(encoding="utf-8"))["features"]


def boundary_of(parts: list[str]) -> dict:
    """Ranh vùng: một ranh GIS → Polygon; nhiều ranh → MultiPolygon ghép các Polygon."""
    by_name = {f["properties"]["tenDoiTuong"]: f["geometry"] for f in _features("hanoi_ranh_dma.geojson")}
    geoms = [by_name[p] for p in parts]
    if len(geoms) == 1:
        return geoms[0]
    coords = []
    for g in geoms:
        coords.extend([g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"])
    return {"type": "MultiPolygon", "coordinates": coords}


def meter_locations() -> dict[str, dict]:
    return {f["properties"]["logger"]: f["geometry"] for f in _features("hanoi_dong_ho_tong.geojson")}


def seed(conn: psycopg.Connection, *, dmas=DMAS, meters=METERS, links=LINKS) -> None:
    """Nạp danh mục (mặc định: Hà Nội). Gọi trong một giao dịch."""
    c = COMPANY
    conn.execute(
        """INSERT INTO app.companies (company_id, code, name, ekmap_project_id, ekmap_api_key_env, ekmap_params)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (company_id) DO UPDATE SET name = EXCLUDED.name,
               ekmap_project_id = EXCLUDED.ekmap_project_id, ekmap_api_key_env = EXCLUDED.ekmap_api_key_env,
               ekmap_params = EXCLUDED.ekmap_params, updated_at = now()""",
        (c["company_id"], c["code"], c["name"], c["ekmap_project_id"], c["ekmap_api_key_env"], Jsonb(c["ekmap_params"])),
    )
    for dma_id, name, parts in dmas:
        conn.execute(
            """INSERT INTO app.dmas (dma_id, company_id, name, boundary) VALUES (%s, %s, %s, %s)
               ON CONFLICT (dma_id) DO UPDATE SET name = EXCLUDED.name, boundary = EXCLUDED.boundary, updated_at = now()""",
            (dma_id, COMPANY_ID, name, Jsonb(boundary_of(parts))),
        )
    locations = meter_locations()
    for code, dma_id, sign, valid_from in links:
        name, dev = meters[code]
        loc = locations.get(code)
        conn.execute(
            """INSERT INTO app.meters (company_id, meter_code, ekmap_device_id, name, location, dma_id, sign, valid_from)
               SELECT %(c)s, %(m)s, %(dev)s, %(n)s, %(loc)s, %(d)s, %(s)s, %(f)s
               WHERE NOT EXISTS (SELECT 1 FROM app.meters
                                 WHERE company_id = %(c)s AND meter_code = %(m)s AND dma_id = %(d)s)""",
            {"c": COMPANY_ID, "m": code, "dev": dev, "n": name, "loc": Jsonb(loc) if loc else None,
             "d": dma_id, "s": sign, "f": valid_from},
        )
    for code, (name, dev) in meters.items():
        loc = locations.get(code)
        conn.execute(
            """UPDATE app.meters SET name = %s, location = %s,
                   ekmap_device_id = coalesce(ekmap_device_id, %s), updated_at = now()
               WHERE company_id = %s AND meter_code = %s""",
            (name, Jsonb(loc) if loc else None, dev, COMPANY_ID, code),
        )


def main() -> None:
    from psycopg.rows import dict_row

    from app.core.config import get_settings

    argparse.ArgumentParser().parse_args()
    with psycopg.connect(get_settings().db_conninfo, row_factory=dict_row) as conn:
        with conn.transaction():
            seed(conn)
    print("Đã nạp danh mục Hà Nội")


if __name__ == "__main__":
    main()
