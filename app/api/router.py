"""Gắn mọi router. Tệp chung (trưởng nhóm giữ): các gói chỉ sửa tệp router của mình trong app/api/routes/.

Mỗi router tự kiểm quyền bằng Depends(current_principal / require_operator / require_field) trên từng endpoint.
"""

from fastapi import APIRouter

from app.api import auth, stream
from app.api.routes import (
    admin_catalog,
    alerts,
    dmas,
    field_reports,
    map,
    meters,
    my_tasks,
    notifications,
    op_logs,
    overview,
    periods,
    series,
    system,
    teams,
    users,
)

# Dưới API_V1_STR (/v1/leakdetect)
api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(stream.router)
# Quản trị hệ thống
api_router.include_router(system.router)
# Gói A
api_router.include_router(dmas.router)
api_router.include_router(map.router)
api_router.include_router(meters.router)
api_router.include_router(series.router)
api_router.include_router(periods.router)
api_router.include_router(admin_catalog.router)
# Gói B
api_router.include_router(notifications.router)
api_router.include_router(overview.router)
api_router.include_router(users.router)
api_router.include_router(teams.router)
# Gói C
api_router.include_router(alerts.router)
api_router.include_router(field_reports.router)
api_router.include_router(my_tasks.router)
api_router.include_router(op_logs.router)
