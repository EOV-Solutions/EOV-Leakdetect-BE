"""/health/live, /health/ready cho k8s."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.db.pool import fetch_one

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
def live() -> dict:
    return {"status": "ok"}


@router.get("/ready")
def ready():
    try:
        fetch_one("SELECT 1 AS ok")
    except Exception:
        return JSONResponse(status_code=503, content={"status": "db_unavailable"})
    return {"status": "ok"}
