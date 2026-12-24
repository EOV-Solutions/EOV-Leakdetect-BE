"""Gọi eKMap IoT: /{deviceId}/history (lấy số đo theo khoảng thời gian).

Giờ eKMap ghi đuôi "Z" nhưng thực là giờ VN (companies.ekmap_time_is_local = true): đọc như giờ
Asia/Ho_Chi_Minh, không cộng 7 giờ; tham số from_time/to_time cũng gửi giờ VN kèm "Z".
Công ty có ekmap_time_is_local = false thì "Z" là giờ UTC thật.

Không ghi khoá API vào log hay câu báo lỗi: lỗi trả về chỉ có mã HTTP.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from app.core.config import TZ, get_settings

VN = ZoneInfo(TZ)
MAX_ROWS = 10_000  # /history trả tối đa chừng này dòng mỗi lần hỏi, phần sau bị cắt mà không báo


class EkmapError(Exception):
    """Gọi eKMap không được (mạng, mã HTTP khác 200, dữ liệu lạ). Câu báo không chứa khoá."""


def _zone(time_is_local: bool):
    return VN if time_is_local else UTC


def fmt_time(at: datetime, time_is_local: bool) -> str:
    """Thời điểm gửi lên eKMap: theo giờ của dự án, đuôi Z."""
    return at.astimezone(_zone(time_is_local)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_time(s: str, time_is_local: bool) -> datetime:
    """'2026-12-17T00:56:40.000Z' → datetime có múi giờ."""
    naive = datetime.fromisoformat(s.replace("Z", "")).replace(tzinfo=None)
    return naive.replace(tzinfo=_zone(time_is_local))


def history(
    client: httpx.Client,
    *,
    base_url: str,
    project_id: str,
    api_key: str,
    device_id: str,
    parameter_key: str,
    start: datetime,
    end: datetime,
    time_is_local: bool,
) -> list[tuple[datetime, float]]:
    """Số đo của một (thiết bị, thông số) trong [start, end]: [(thời điểm, giá trị)], bỏ điểm không có số."""
    url = f"{base_url.rstrip('/')}/{project_id}/{device_id}/history"
    params = {
        "api_key": api_key,
        "from_time": fmt_time(start, time_is_local),
        "to_time": fmt_time(end, time_is_local),
        "parameterkey": parameter_key,
    }
    try:
        r = client.get(url, params=params, timeout=get_settings().EKMAP_TIMEOUT_SECONDS)
    except httpx.HTTPError as e:
        raise EkmapError(f"eKMap không trả lời ({type(e).__name__})") from None
    if r.status_code != 200:
        raise EkmapError(f"eKMap trả mã {r.status_code}")
    try:
        rows = r.json()
    except ValueError:
        raise EkmapError("eKMap trả dữ liệu không đọc được") from None
    if not isinstance(rows, list):
        raise EkmapError("eKMap trả dữ liệu không phải danh sách")
    if len(rows) >= MAX_ROWS and end - start > timedelta(hours=1):  # bị cắt: hỏi lại từng nửa khoảng
        mid = start + (end - start) / 2
        ask = {"base_url": base_url, "project_id": project_id, "api_key": api_key, "device_id": device_id,
               "parameter_key": parameter_key, "time_is_local": time_is_local}
        return history(client, **ask, start=start, end=mid) + history(client, **ask, start=mid, end=end)
    out: list[tuple[datetime, float]] = []
    for x in rows:
        if not isinstance(x, dict) or x.get("time") is None or x.get("value") is None:
            continue
        try:
            out.append((parse_time(str(x["time"]), time_is_local), float(x["value"])))
        except (TypeError, ValueError):
            continue
    return out
