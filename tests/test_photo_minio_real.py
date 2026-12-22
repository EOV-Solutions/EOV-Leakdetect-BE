"""Ảnh hiện trường trên MinIO thật (deploy/minio), DB test. Chỉ chạy khi gọi rõ:

    REAL_MINIO=1 .venv/bin/pytest -q tests/test_photo_minio_real.py
KEEP_PHOTOS=1 thì để lại ảnh của kết quả vừa gửi để xem trên trang quản lý MinIO.
"""

import os
import struct
import zlib

import httpx
import pytest
from dotenv import dotenv_values

from app.core.config import get_settings
from app.core.errors import AppError
from app.services import photos
from tests.factories import insert_alert

pytestmark = pytest.mark.skipif(not os.environ.get("REAL_MINIO"), reason="cần REAL_MINIO=1")
API = "/v1/leakdetect"


def _png(rgb: tuple[int, int, int]) -> bytes:
    """Ảnh PNG 320×240 một màu."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + bytes(rgb) * 320) * 240
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 320, 240, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def test_photo_round_trip(db, team, field_client, op_client, monkeypatch):
    env, s = dotenv_values(".env"), get_settings()
    for k in ("MINIO_ENDPOINT", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY", "MINIO_BUCKET"):
        monkeypatch.setattr(s, k, env[k])
    monkeypatch.setattr(s, "MINIO_SECURE", env["MINIO_SECURE"] == "true")
    a = insert_alert(db, state="assigned", team_id=team["team_id"])
    imgs = [_png((29, 95, 138)), _png((232, 89, 12))]
    files = [("photos", (f"{i}.png", x, "image/png")) for i, x in enumerate(imgs)]

    r = field_client.post(f"{API}/alerts/{a['alert_id']}/field-reports", data={"result": "fixed"}, files=files)
    assert r.status_code == 201, r.text
    rid, urls = r.json()["report_id"], [p["url"] for p in r.json()["photos"]]
    assert [op_client.get(u).content for u in urls] == imgs

    # Bucket không công khai: không khoá thì không xem được.
    key = db.execute("SELECT photo_urls[1] AS k FROM app.field_reports").fetchone()["k"]
    assert httpx.get(f"http://{s.MINIO_ENDPOINT}/{s.MINIO_BUCKET}/{key}").status_code == 403

    # Sửa: bỏ ảnh đầu, thêm một ảnh.
    r = field_client.put(f"{API}/field-reports/{rid}", data={"result": "fixed", "remove_photo_urls": [urls[0]]},
                         files=[("photos", ("c.png", _png((46, 157, 91)), "image/png"))])
    now = [p["url"] for p in r.json()["photos"]]
    assert r.status_code == 200 and len(now) == 2 and now[0] == urls[1]
    with pytest.raises(AppError) as e:
        photos.read(key)
    assert e.value.code == "photo_not_found"
    keys = db.execute("SELECT photo_urls FROM app.field_reports").fetchone()["photo_urls"]
    print("\nẢnh trong bucket report:", *keys, sep="\n  ")
    if not os.environ.get("KEEP_PHOTOS"):
        photos.remove(keys)
