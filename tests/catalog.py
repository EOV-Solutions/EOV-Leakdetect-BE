"""Danh mục mẫu cho test: 3 vùng, có vùng gộp nhiều ranh (MultiPolygon) và đồng hồ vừa vào vừa ra.
Tách khỏi danh mục thật của Hà Nội (app/db/seed_hanoi.py) để đổi vùng thật không làm hỏng test logic."""

from uuid import UUID

from app.db.seed_hanoi import COMPANY_ID, DMA_34, DMA_442, FROM_START
from app.db.seed_hanoi import METERS as _ALL

__all__ = ["COMPANY_ID", "DMA_34", "DMA_44_GOP", "DMA_442", "DMAS", "LINKS", "METERS"]

DMA_44_GOP = UUID("3e548d9a-feb3-46d7-9f5f-dce650fa816d")

DMAS = [
    (DMA_34, "34-DMA1", ["34-DMA1"]),
    (DMA_442, "DMA 44.2", ["DMA 44.2"]),
    (DMA_44_GOP, "DMA 44.1 + 44.3 + 44.4", ["DMA 44.1", "DMA 44.3", "DMA 44.4"]),
]
METERS = {k: _ALL[k] for k in ("81087", "70101", "70201")}
LINKS = [
    ("81087", DMA_34, 1, FROM_START),
    ("70201", DMA_442, 1, FROM_START),
    ("70101", DMA_44_GOP, 1, FROM_START),
    ("70201", DMA_44_GOP, -1, FROM_START),
]
