"""Lỗi nghiệp vụ trả cho FE: {"detail": "<mã>", "message": "<một câu tiếng Việt>"}.

FE đọc `detail` (mã) để rẽ nhánh và có thể hiện `message` trong toast.
Câu báo lỗi: một câu, nói điều gì không làm được (EOV_LEAKDETECT/CLAUDE.md).
Mã mới: thêm vào MESSAGES (tệp chung, chỉ trưởng nhóm sửa) hoặc truyền `message` khi raise.
"""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

MESSAGES: dict[str, str] = {
    # chung
    "invalid_input": "Dữ liệu không hợp lệ.",
    "not_authenticated": "Chưa đăng nhập hoặc phiên đã hết hạn.",
    "forbidden": "Bạn không có quyền làm việc này.",
    "not_found": "Không tìm thấy dữ liệu.",
    "internal_error": "Máy chủ gặp lỗi, thử lại sau.",
    # đăng nhập
    "invalid_credentials": "Sai email hoặc mật khẩu.",
    # cảnh báo
    "alert_not_found": "Không tìm thấy cảnh báo.",
    "alert_updated": "Cảnh báo vừa được cập nhật.",
    "alert_closed": "Cảnh báo đã đóng.",
    "invalid_state": "Cảnh báo đang ở bước không làm được việc này.",
    "ai_still_open": "Vẫn còn lần nghi rò rỉ đang diễn ra.",
    "team_not_found": "Không tìm thấy đội.",
    "due_date_past": "Hạn không được trước hôm nay.",
    # kết quả hiện trường
    "report_not_found": "Không tìm thấy kết quả hiện trường.",
    "report_locked": "Kết quả đã khoá vì điều hành viên đã lưu kết luận.",
    "not_your_task": "Việc này không giao cho đội của bạn.",
    "photo_too_large": "Ảnh quá lớn.",
    "photo_type": "Chỉ nhận ảnh JPEG, PNG, WEBP hoặc HEIC.",
    "too_many_photos": "Quá nhiều ảnh.",
    "photo_not_found": "Không tìm thấy ảnh.",
    "photo_read_failed": "Không tải được ảnh.",
    "photo_storage_unavailable": "Chưa lưu được ảnh, kết quả chưa được gửi.",
    # nhật ký vận hành
    "op_log_not_found": "Không tìm thấy nhật ký vận hành.",
    "op_log_locked": "Nhật ký trùng cảnh báo đã đóng nên không sửa, không huỷ được.",
    "op_log_overlaps_closed_alert": "Nhật ký trùng giờ với cảnh báo đã đóng.",
    "op_log_updated": "Nhật ký vừa được người khác sửa.",
    "op_log_cancelled": "Nhật ký đã huỷ.",
    "end_before_start": "Giờ kết thúc phải sau giờ bắt đầu.",
    "dma_required": "Chọn ít nhất một DMA.",
    "dma_not_found": "Không tìm thấy DMA.",
    "meter_not_found": "Không tìm thấy đồng hồ tổng.",
    "meter_not_in_dma": "Đồng hồ tổng không thuộc DMA đã chọn.",
    "reason_required": "Cần ghi lý do.",
    # quản trị
    "user_not_found": "Không tìm thấy người dùng.",
    "email_taken": "Email đã có tài khoản.",
    "team_name_taken": "Tên đội đã có.",
    "team_has_open_tasks": "Đội đang có việc chưa xong.",
    "team_required": "Người hiện trường phải thuộc một đội.",
    "password_too_short": "Mật khẩu cần ít nhất 8 ký tự.",
    "password_too_long": "Mật khẩu quá dài.",
    "cannot_delete_self": "Không xoá được tài khoản đang dùng.",
    "cannot_change_self": "Không khoá, không đổi vai được tài khoản đang dùng.",
    "link_overlap": "Đồng hồ tổng đã thuộc DMA này trong khoảng thời gian đó.",
    "link_not_found": "Không tìm thấy liên kết đồng hồ – DMA.",
    "link_closed": "Liên kết đã kết thúc.",
    "dma_name_taken": "Mã DMA đã có.",
    # cổng AI
    "invalid_api_key": "Khoá không hợp lệ.",
    "company_not_found": "Không tìm thấy công ty.",
    # quản trị hệ thống
    "company_code_taken": "Mã công ty đã có.",
}


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str | None = None, **extra):
        self.status = status
        self.code = code
        self.message = message or MESSAGES.get(code, MESSAGES["invalid_input"])
        self.extra = extra
        super().__init__(code)


def not_found(code: str = "not_found") -> AppError:
    return AppError(404, code)


def conflict(code: str, **extra) -> AppError:
    return AppError(409, code, **extra)


def _body(code: str, message: str, **extra) -> dict:
    return {"detail": code, "message": message, **extra}


async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content=_body(exc.code, exc.message, **exc.extra))


async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "")} for e in exc.errors()]
    return JSONResponse(status_code=422, content=_body("invalid_input", MESSAGES["invalid_input"], errors=errors))


async def http_error_handler(_: Request, exc) -> JSONResponse:
    """HTTPException của Starlette/FastAPI (404 đường dẫn, 405…) cùng dạng lỗi."""
    code = exc.detail if isinstance(exc.detail, str) and exc.detail in MESSAGES else (
        "not_found" if exc.status_code == 404 else "invalid_input"
    )
    return JSONResponse(status_code=exc.status_code, content=_body(code, MESSAGES[code]), headers=getattr(exc, "headers", None))
