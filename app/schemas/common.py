"""Kiểu dùng chung giữa các gói. Tên trường theo FE (src/api/types.ts), snake_case."""

from typing import Literal

from pydantic import BaseModel

Role = Literal["operator", "field", "system_admin"]
AlertState = Literal["unassigned", "assigned", "reported", "concluded", "closed"]
AlertFlag = Literal["overdue", "close_suggested", "new_event", "not_reduced_after_repair", "insufficient_data", "urgent"]
Priority = Literal["high", "medium", "normal"]
CloseReason = Literal["REPAIRED", "NO_LEAK_FOUND", "OPERATIONAL_CHANGE", "LEGITIMATE_DEMAND", "METER_ERROR"]
ConclusionCode = Literal["confirmed_leak", "legit_demand", "operational_change"]
FieldResult = Literal["fixed", "leak_not_fixed", "no_leak"]
OpType = Literal["flushing", "shutoff", "valve", "repair", "pump_change", "construction", "other"]
DmaMapStatus = Literal["leak", "normal", "insufficient"]
MeterSending = Literal["ok", "no_data"]
Grain = Literal["15m", "night"]
Parameter = Literal["flow_fwd", "flow_rev", "pressure", "vol_fwd", "vol_rev"]


class CompanyOut(BaseModel):
    company_id: str
    name: str


class MeOut(BaseModel):
    user_id: str
    email: str
    full_name: str
    role: Role
    team_id: str | None
    team_name: str | None
    company: CompanyOut | None  # None: quản trị hệ thống


EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def alert_no(prefix: str, n: int) -> str:
    """Số cảnh báo để hiện: C-0007."""
    return f"{prefix}-{n:04d}"
