"""Kênh đẩy tin (thiết kế Phần 3, ②): nhận pg_notify từ Postgres, chia cho các kết nối SSE của tiến trình này.

Mỗi tiến trình API có một luồng nền giữ một kết nối LISTEN. Tin dạng:
  {"type": "notification", "company_id", "user_id", "notification": {...}}  → chỉ gửi cho đúng người
  {"type": "alert_changed", "company_id", "alert_id"}                       → gửi cho mọi người của công ty
"""

import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field
from uuid import UUID

from app.db.pool import connect
from app.services.notify import CHANNEL

log = logging.getLogger(__name__)


@dataclass(eq=False)
class Subscriber:
    user_id: str
    company_id: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=100))


class Broker:
    def __init__(self) -> None:
        self._subs: set[Subscriber] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- đăng ký (gọi trong event loop của FastAPI)
    def subscribe(self, user_id: UUID, company_id: UUID) -> Subscriber:
        sub = Subscriber(str(user_id), str(company_id), asyncio.get_running_loop())
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    # --- chia tin (gọi từ luồng LISTEN; tách riêng để kiểm thử được)
    def dispatch(self, payload: dict) -> int:
        """Đưa tin vào hàng đợi của người nhận phù hợp. Trả số kết nối đã nhận."""
        kind = payload.get("type")
        cid = payload.get("company_id")
        with self._lock:
            targets = [
                s
                for s in self._subs
                if s.company_id == cid and (kind != "notification" or s.user_id == payload.get("user_id"))
            ]
        for s in targets:
            s.loop.call_soon_threadsafe(self._put, s, payload)
        return len(targets)

    @staticmethod
    def _put(sub: Subscriber, payload: dict) -> None:
        try:
            sub.queue.put_nowait(payload)
        except asyncio.QueueFull:  # màn không đọc kịp: bỏ tin, FE tải lại khi kết nối lại
            pass

    # --- luồng LISTEN
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ld-broker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                with connect() as conn:
                    conn.execute(f"LISTEN {CHANNEL}")
                    while not self._stop.is_set():
                        for n in conn.notifies(timeout=1.0):
                            try:
                                self.dispatch(json.loads(n.payload))
                            except (ValueError, TypeError):
                                log.warning("Tin pg_notify không đọc được: %s", n.payload[:200])
            except Exception:  # mất DB: thử lại sau 5 giây
                log.exception("Kênh đẩy tin mất kết nối, thử lại sau 5 giây")
                self._stop.wait(5)


broker = Broker()
