"""Hình học cho Bản đồ (ranh vùng, vị trí đồng hồ lưu ở app): GET /map/geo. Đặc tả: API.md mục 3."""

from fastapi import APIRouter, Depends

from app.api.deps import Principal, current_principal
from app.api.scope import visible_dma_ids
from app.db.pool import fetch_all

router = APIRouter(tags=["map"])

DEFAULT_CENTER = [21.03, 105.85]  # [vĩ độ, kinh độ], Hà Nội


def _points(coords) -> list[tuple[float, float]]:
    """Mọi cặp [kinh độ, vĩ độ] trong mảng toạ độ GeoJSON lồng nhau."""
    if coords and isinstance(coords[0], (int, float)):
        return [(coords[0], coords[1])]
    out: list[tuple[float, float]] = []
    for c in coords or []:
        out.extend(_points(c))
    return out


@router.get("/map/geo")
def map_geo(p: Principal = Depends(current_principal)) -> dict:
    ids = visible_dma_ids(p)
    params = {"cid": p.company_id, "ids": ids}
    dmas = fetch_all(
        """SELECT dma_id, name, boundary AS geometry FROM app.dmas
           WHERE company_id = %(cid)s AND is_active AND boundary IS NOT NULL
             AND (%(ids)s::uuid[] IS NULL OR dma_id = ANY(%(ids)s::uuid[]))
           ORDER BY name""",
        params,
    )
    meters = fetch_all(
        """SELECT DISTINCT ON (m.meter_code) m.meter_code, m.name, m.location
           FROM app.meters m
           WHERE m.company_id = %(cid)s AND m.is_active AND m.location IS NOT NULL
             AND (%(ids)s::uuid[] IS NULL OR EXISTS (
                  SELECT 1 FROM app.meters l
                  WHERE l.company_id = m.company_id AND l.meter_code = m.meter_code
                    AND l.dma_id = ANY(%(ids)s::uuid[])
                    AND l.valid_from <= now() AND (l.valid_to IS NULL OR l.valid_to > now())))
           ORDER BY m.meter_code, (m.valid_to IS NULL) DESC, m.valid_from DESC""",
        params,
    )
    pts = [pt for d in dmas for pt in _points(d["geometry"]["coordinates"])]
    out_meters = []
    for m in meters:
        lon, lat = m["location"]["coordinates"][:2]
        pts.append((lon, lat))
        out_meters.append({"meter_code": m["meter_code"], "name": m["name"], "lat": lat, "lon": lon})
    if pts:
        lons, lats = [x for x, _ in pts], [y for _, y in pts]
        bbox = [[min(lats), min(lons)], [max(lats), max(lons)]]
        center = [(bbox[0][0] + bbox[1][0]) / 2, (bbox[0][1] + bbox[1][1]) / 2]
    else:
        bbox, center = None, DEFAULT_CENTER
    return {
        "center": center,
        "bbox": bbox,
        "dmas": [{"dma_id": d["dma_id"], "name": d["name"], "geometry": d["geometry"]} for d in dmas],
        "meters": out_meters,
    }
