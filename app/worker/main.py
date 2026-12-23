"""Tiến trình việc nền (chạy riêng với API): python -m app.worker.main

Mỗi INGEST_INTERVAL_SECONDS (5 phút), 24/7:
  1. Việc nền 1: lấy số đo eKMap (jobs.ingest.run_all).
  2. Đọc kết quả AI còn sót và gom (jobs.ai_catchup.run_all).
  3. Việc nền 2: từng khung 15 phút AI chưa phân tích → báo AI, chờ xong, gom, sang khung sau (jobs.ai_sync.run_all).
  4. Đánh dấu, báo cảnh báo quá hạn (jobs.overdue.run_once).
AI_SYNC_ENABLED=false thì bỏ bước 2, 3. Mỗi ngày một lần: đối chiếu danh sách đồng hồ với eKMap (jobs.catalog_sync.run_all).

Chạy nhiều bản cùng lúc vẫn an toàn: chỉ bản giữ khoá advisory làm việc, bản còn lại chờ.
Một việc lỗi không làm dừng các việc khác hay vòng sau.
"""

import logging
import signal
import threading
import time

from app.core.config import get_settings
from app.db.pool import close_pool, connect, open_pool
from app.jobs import ai_catchup, ai_sync, catalog_sync, ingest, overdue

log = logging.getLogger("worker")

LOCK_KEY = 0x1EA4_0001  # khoá advisory: chỉ một tiến trình việc nền chạy
CATALOG_EVERY_SECONDS = 24 * 3600

_stop = threading.Event()


def _safe(name: str, fn, *args):
    try:
        return fn(*args)
    except NotImplementedError:
        log.warning("Việc %s chưa làm", name)
    except Exception:
        log.exception("Việc %s lỗi", name)
    return None


def run_cycle() -> None:
    """Một vòng việc nền."""
    incomplete = _safe("lấy số đo", ingest.run_all) or set()
    if get_settings().AI_SYNC_ENABLED:
        _safe("đọc kết quả AI", ai_catchup.run_all)
        _safe("báo AI", ai_sync.run_all, _stop, incomplete)
    _safe("quá hạn", overdue.run_once)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx ghi cả URL (có api_key eKMap) ở mức INFO: tắt để khoá không vào log.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    s = get_settings()
    if s.AI_SYNC_ENABLED:
        log.info("AI_SYNC_ENABLED=true: đang BẬT báo AI và gom kết quả AI")
    else:
        log.warning("AI_SYNC_ENABLED=false: đang TẮT báo AI và gom, chỉ lấy số đo")
    signal.signal(signal.SIGTERM, lambda *_: _stop.set())
    signal.signal(signal.SIGINT, lambda *_: _stop.set())
    open_pool(wait=True)
    lock_conn = connect()
    try:
        while not _stop.is_set():
            if lock_conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_KEY,)).fetchone()["ok"]:
                break
            log.info("Đã có tiến trình việc nền khác, chờ 60 giây")
            _stop.wait(60)
        last_catalog = float("-inf")
        while not _stop.is_set():
            started = time.monotonic()
            if started - last_catalog >= CATALOG_EVERY_SECONDS:
                _safe("đối chiếu đồng hồ", catalog_sync.run_all)
                last_catalog = started
            run_cycle()
            log.info("Xong một vòng, %.1f giây", time.monotonic() - started)
            _stop.wait(max(5.0, s.INGEST_INTERVAL_SECONDS - (time.monotonic() - started)))
    finally:
        lock_conn.close()
        close_pool()


if __name__ == "__main__":
    main()
