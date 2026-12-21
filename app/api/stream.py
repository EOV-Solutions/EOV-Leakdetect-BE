"""Kênh đẩy tin cho màn hình: GET /stream (Server-Sent Events).

FE mở bằng `new EventSource("/v1/leakdetect/stream")` (cookie đăng nhập đi kèm).
Sự kiện:
  event: notification   data: AppNotification (thông báo mới của chính người này)
  event: alert_changed  data: {"alert_id": "..."}  (một cảnh báo của công ty vừa đổi: tải lại nếu đang xem)
  ": ping" mỗi 25 giây để giữ kết nối qua proxy.
"""

import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.api.deps import Principal, current_principal
from app.services.broker import broker

router = APIRouter(tags=["stream"])

PING_SECONDS = 25


def format_sse(payload: dict) -> str:
    if payload.get("type") == "notification":
        return f"event: notification\ndata: {json.dumps(payload['notification'], ensure_ascii=False)}\n\n"
    return f"event: alert_changed\ndata: {json.dumps({'alert_id': payload.get('alert_id')})}\n\n"


@router.get("/stream")
async def stream(request: Request, p: Principal = Depends(current_principal)) -> StreamingResponse:
    sub = broker.subscribe(p.user_id, p.company_id)

    async def gen():
        try:
            yield "retry: 5000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(sub.queue.get(), timeout=PING_SECONDS)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield format_sse(payload)
        finally:
            broker.unsubscribe(sub)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
