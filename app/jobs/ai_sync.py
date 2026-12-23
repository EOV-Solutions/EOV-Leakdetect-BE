"""Việc nền 2: báo AI lần lượt từng khung 15 phút, chờ AI phân tích xong khung này, gom, rồi mới sang khung sau.

- Khung bắt đầu: ngay sau khung cuối AI đã phân tích xong, lấy từ ai.run (không giữ mốc riêng ở app). Nhờ vậy số đo
  bị xoá rồi lấy lại, hay AI đưa kết quả về mốc cũ, thì vòng sau tự làm tiếp đúng chỗ.
- Khung cuối: khung 15 phút gần nhất đã kết thúc và đã có số trong DB.
- Khung ở giữa không có số đo nào vẫn báo: dãy khung của AI phải liền nhau, thiếu số là việc AI tự kết luận.
- AI chưa có lần chạy nào của công ty: chỉ báo khung cuối.

Chưa báo được, lần chạy FAILED, hay quá hạn chờ thì dừng, vòng sau (5 phút) gọi lại đúng khung đó. Gọi lại khung
FAILED mà AI không chạy lại (hoặc chạy lại vẫn hỏng đủ MAX_TRIES lần) thì ghi lỗi và sang khung sau, không kẹt mãi.
"""

import logging
import threading
import time
from datetime import datetime, timedelta
from uuid import UUID

from app.db.pool import fetch_all, fetch_one
from app.integrations.ai_notify import AiNotifyError, notify_new_data
from app.integrations.ekmap import VN
from app.jobs.ingest import hm, readings_until
from app.services.gom import gom_company

log = logging.getLogger("worker.ai_sync")

FRAME = timedelta(minutes=15)
AI_LATE = timedelta(hours=1)  # hợp đồng mục 8: AI chậm quá 1 giờ thì báo đội phát triển
MAX_FRAMES = 200  # mỗi vòng báo tối đa chừng này khung (hơn 2 ngày số đo), còn lại để vòng sau
ROUND_SECONDS = 600  # AI chạy chậm: quá chừng này giây thì nghỉ, để vòng sau còn lấy số đo mới
RUN_WAIT_SECONDS = 300  # hạn chờ một lần chạy (hợp đồng mục 8); bình thường khoảng 1 giây
POLL_SECONDS = 0.25
RERUN_WAIT_SECONDS = 5  # gọi lại khung FAILED: chờ chừng này xem AI có chạy lại không
MAX_TRIES = 3  # AI chạy lại mà khung vẫn FAILED chừng này lần thì bỏ qua, sang khung sau
HOLD_ROUNDS = 6  # eKMap lỗi ở đồng hồ nào đó: chờ lấy đủ số tối đa chừng này vòng (30 phút) rồi mới báo AI

_tries: dict[tuple[UUID, datetime], int] = {}  # khung FAILED → số lần hỏng; đủ MAX_TRIES là bỏ qua
_held: dict[UUID, int] = {}  # công ty → số vòng liền lấy số chưa đủ

_LAST_DONE = """
SELECT max(data_until) AS at FROM ai.run
WHERE company_id = %s AND kind = 'DETECT' AND status IN ('SUCCEEDED', 'PARTIAL')
"""

# Chỉ để ghi log: sự kiện đổi trong một lần chạy, số cảnh báo đang mở.
_CHANGED = """
SELECT string_agg(format('%%s v%%s %%s %%s', event_code, version, kind, status), ', ' ORDER BY event_code, version) AS text
FROM ai.event_version WHERE company_id = %s AND run_id = %s
"""
_OPEN_ALERTS = "SELECT count(*) AS n FROM app.alerts WHERE company_id = %s AND state <> 'closed'"


def _floor(at: datetime) -> datetime:
    epoch = datetime(2000, 1, 1, tzinfo=VN)
    return epoch + ((at.astimezone(VN) - epoch) // FRAME) * FRAME


def data_until_of(last_at: datetime, now: datetime) -> datetime:
    """Đầu khung 15 phút gần nhất đã kết thúc và đã có số (mốc gửi AI)."""
    return min(_floor(last_at), _floor(now) - FRAME)


def _last_done(company_id: UUID) -> datetime | None:
    """Khung cuối AI đã phân tích xong."""
    return fetch_one(_LAST_DONE, (company_id,))["at"]


def pending_frames(company_id: UUID, now: datetime | None = None) -> list[datetime]:
    """Các khung có số mà AI chưa phân tích, cũ trước mới sau; bỏ khung đã hỏng MAX_TRIES lần."""
    last_at = readings_until(company_id)
    if last_at is None:
        return []
    target = data_until_of(last_at, now or datetime.now(VN))
    done = _last_done(company_id)
    first = target if done is None else _floor(done) + FRAME
    for k in [k for k in _tries if k[0] == company_id and k[1] < first]:
        del _tries[k]  # AI đã đi qua khung này
    frames = [first + i * FRAME for i in range((target - first) // FRAME + 1)]
    return [f for f in frames if _tries.get((company_id, f), 0) < MAX_TRIES]


def _failed_run(company_id: UUID, frame: datetime) -> dict | None:
    """Lần chạy FAILED đang có của khung này: {run_id, status, finished_at}."""
    return fetch_one(
        """SELECT run_id, status, finished_at FROM ai.run
           WHERE company_id = %s AND kind = 'DETECT' AND data_until = %s AND status = 'FAILED' ORDER BY run_id DESC LIMIT 1""",
        (company_id, frame),
    )


def _wait_run(company_id: UUID, run_id: int, old: dict | None, stop: threading.Event) -> dict | None:
    """Chờ AI ghi xong lần chạy, trả dòng ai.run lúc thôi chờ (None: ai.run không có dòng này).

    `old`: lần chạy FAILED có từ trước khi gọi. Còn nguyên như vậy sau RERUN_WAIT_SECONDS là AI không chạy lại."""
    started = time.monotonic()
    while True:
        r = fetch_one("SELECT run_id, status, finished_at FROM ai.run WHERE company_id = %s AND run_id = %s",
                      (company_id, run_id))
        if r and r["status"] != "RUNNING" and r != old:
            return r
        limit = RERUN_WAIT_SECONDS if r and r == old else RUN_WAIT_SECONDS
        if time.monotonic() - started >= limit or stop.wait(POLL_SECONDS):
            return r


def _hold(company_id: UUID, incomplete: bool) -> bool:
    """Vòng này lấy số chưa đủ thì khoan báo AI: khung đã phân tích rồi thì AI không chạy lại."""
    _held[company_id] = _held.get(company_id, 0) + 1 if incomplete else 0
    return 0 < _held[company_id] <= HOLD_ROUNDS


def sync_company(company_id: UUID, code: str, stop: threading.Event, incomplete: bool = False) -> int:
    """Một công ty. Trả số khung AI đã phân tích xong trong vòng này."""
    hold = _hold(company_id, incomplete)
    frames = pending_frames(company_id)
    if not frames:
        return 0
    done = _last_done(company_id)
    log.info("%s: AI đã phân tích tới %s; còn %s khung có số chưa phân tích, từ %s tới %s", code,
             hm(done), len(frames), hm(frames[0]), hm(frames[-1]))
    if hold:
        log.warning("%s: lấy số từ eKMap chưa đủ, chờ vòng sau rồi mới báo AI (%s/%s)", code, _held[company_id],
                    HOLD_ROUNDS)
        return 0

    started, ok = time.monotonic(), 0
    for i, frame in enumerate(frames[:MAX_FRAMES], start=1):
        if stop.is_set() or time.monotonic() - started > ROUND_SECONDS:
            break
        old = _failed_run(company_id, frame)
        try:
            run_id = notify_new_data(company_id, frame)
        except AiNotifyError as e:
            log.error("%s: chưa báo được AI khung %s: %s", code, hm(frame), e)
            break
        if run_id is None:
            log.warning("%s: AI đang bảo trì (503), khung %s để vòng sau báo lại", code, hm(frame))
            break
        log.info("%s: [%s/%s] đã báo AI khung %s, run_id %s", code, i, len(frames), hm(frame), run_id)

        sent = time.monotonic()
        run = _wait_run(company_id, run_id, old, stop)
        status = run["status"] if run else None
        took = time.monotonic() - sent
        if status == "FAILED" and not stop.is_set():
            if run == old:
                _tries[company_id, frame] = MAX_TRIES
                log.error("%s: khung %s đã FAILED, gọi lại AI vẫn trả run_id %s và không chạy lại: bỏ qua, sang khung sau",
                          code, hm(frame), run_id)
                continue
            n = _tries[company_id, frame] = _tries.get((company_id, frame), 0) + 1
            log.error("%s: khung %s, run_id %s: AI báo FAILED (lần %s/%s), %s", code, hm(frame), run_id, n, MAX_TRIES,
                      "bỏ qua khung này" if n >= MAX_TRIES else "vòng sau gọi lại")
            break
        if status not in ("SUCCEEDED", "PARTIAL"):
            if not stop.is_set():
                log.error("%s: khung %s, run_id %s: sau %.0f giây %s, vòng sau làm tiếp từ khung này", code, hm(frame),
                          run_id, took, "AI vẫn chưa chạy xong" if status else "ai.run vẫn không có lần chạy này")
            break
        gom_company(company_id)  # API có thể đã gom trước khi nhận run-finished: gọi lại vẫn an toàn
        ok += 1
        log.info("%s: AI xong khung %s, run_id %s, %s, %.1f giây; đã gom, %s", code, hm(frame), run_id, status, took,
                 fetch_one(_CHANGED, (company_id, run_id))["text"] or "không có sự kiện đổi")
    log.info("%s: vòng này AI phân tích xong %s/%s khung, %.0f giây; đang có %s cảnh báo mở%s", code, ok, len(frames),
             time.monotonic() - started, fetch_one(_OPEN_ALERTS, (company_id,))["n"],
             "" if ok == len(frames) else "; các khung còn lại để vòng sau")
    return ok


def _warn_late(company_id: UUID, code: str) -> None:
    done, last_at = _last_done(company_id), readings_until(company_id)
    if done and last_at and data_until_of(last_at, datetime.now(VN)) - done > AI_LATE:
        log.warning("%s: AI chậm quá 1 giờ, mới phân tích tới %s, số đo đã có tới %s", code, hm(done), hm(last_at))


def run_all(stop: threading.Event, incomplete: set[UUID] = frozenset()) -> None:
    """Mọi công ty đang hoạt động. `incomplete`: công ty mà vòng này lấy số chưa đủ (ingest.run_all trả)."""
    for c in fetch_all("SELECT company_id, code FROM app.companies WHERE is_active ORDER BY code"):
        if stop.is_set():
            return
        try:
            sync_company(c["company_id"], c["code"], stop, c["company_id"] in incomplete)
            _warn_late(c["company_id"], c["code"])
        except Exception:
            log.exception("%s: lỗi khi báo AI, gom kết quả", c["code"])
