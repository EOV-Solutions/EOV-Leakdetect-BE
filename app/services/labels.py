"""Nhãn tiếng Việt dùng trong câu lịch sử BE viết sẵn. Giữ khớp với EOV_LEAKDETECT_FE/src/core/labels.ts."""

PRIORITY = {"high": "Cao", "medium": "Trung bình", "normal": "Bình thường"}

CONCLUSION = {
    "confirmed_leak": "Xác nhận rò rỉ",
    "legit_demand": "Nhu cầu hợp lệ",
    "operational_change": "Thay đổi vận hành",
}

CLOSE_REASON = {
    "REPAIRED": "Đã sửa xong",
    "NO_LEAK_FOUND": "Không phát hiện rò rỉ",
    "OPERATIONAL_CHANGE": "Thay đổi vận hành",
    "LEGITIMATE_DEMAND": "Nhu cầu dùng nước hợp lệ",
    "METER_ERROR": "Lỗi số đo",
}

FIELD_RESULT = {
    "fixed": "Có rò rỉ, đã sửa xong",
    "leak_not_fixed": "Có rò rỉ, chưa sửa xong",
    "no_leak": "Không phát hiện rò rỉ",
}

OP_TYPE = {
    "flushing": "Súc xả",
    "shutoff": "Cắt nước",
    "valve": "Đóng mở van",
    "repair": "Sửa ống",
    "pump_change": "Đổi bơm",
    "construction": "Thi công",
    "other": "Khác",
}
