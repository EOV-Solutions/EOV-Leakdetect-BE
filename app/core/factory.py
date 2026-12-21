import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.health import router as health_router
from app.api.router import api_router
from app.api.routes import ai_callback
from app.core.config import get_settings
from app.core.errors import AppError, app_error_handler, http_error_handler, validation_error_handler
from app.db.pool import close_pool, open_pool
from app.services.broker import broker


@asynccontextmanager
async def lifespan(_: FastAPI):
    open_pool()
    broker.start()
    yield
    broker.stop()
    close_pool()


def create_app(*, with_lifespan: bool = True) -> FastAPI:
    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = FastAPI(
        title=s.PROJECT_NAME,
        version=s.APP_VERSION,
        openapi_url=f"{s.API_V1_STR}/openapi.json",
        docs_url=f"{s.API_V1_STR}/docs",
        lifespan=lifespan if with_lifespan else None,
    )
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.include_router(health_router)
    app.include_router(api_router, prefix=s.API_V1_STR)
    # Cổng nhận tin AI theo hợp đồng: POST {BE}/api/ai/run-finished (không dưới /v1/leakdetect).
    app.include_router(ai_callback.router)
    return app
