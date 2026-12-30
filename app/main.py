from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from app import demo, files, providers
from app.config import get_settings
from app.db import SessionLocal, engine
from app.errors import PROBLEM_RESPONSE, add_error_handlers
from app.jobs import backlog
from app.middleware import RequestMiddleware
from app.modules.accounts.api import client_address
from app.observability import JOBS_FAILED, JOBS_OLDEST, JOBS_WAITING, configure_logging
from app.providers.payments.demo import Demo
from app.providers.storage.local import Local
from app.ratelimit import limit
from app.redis_client import redis
from app.registry import import_all

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await redis.aclose()
    await engine.dispose()


async def _limit_client(request: Request) -> None:
    # Payment providers send many webhooks from few addresses, and those are signed.
    if "/webhooks/" not in request.url.path:
        await limit("api", client_address(request), 600)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.is_production)
    api = FastAPI(
        title="Modular backend platform",
        version="1.0.0",
        description="Sell files. Errors use the RFC 9457 `application/problem+json` format.",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    add_error_handlers(api)
    storage = providers.file_storage()
    api.add_middleware(
        RequestMiddleware,
        max_body_bytes=settings.max_body_bytes,
        upload_origin=storage.upload_origin,
    )

    v1 = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(_limit_client)],
        responses={"4XX": PROBLEM_RESPONSE, "5XX": PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
    )
    for module in import_all("api"):
        v1.include_router(module.router)
    api.include_router(v1)
    if isinstance(storage, Local):
        api.include_router(files.create_router(storage))
    pretend = providers.payment_providers().get("demo")
    if isinstance(pretend, Demo):
        api.include_router(demo.create_router(pretend))

    # These are for the network inside, so the proxy must not publish them.
    @api.get("/health/live", include_in_schema=False)
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/health/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        """Without Redis only the rate limits are missing, so it does not count."""
        try:
            async with SessionLocal() as db:
                await db.execute(text("SELECT 1"))
        except Exception:
            logger.warning("not_ready", exc_info=True)
            return JSONResponse({"status": "unavailable"}, 503)
        return JSONResponse({"status": "ok"})

    @api.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        # Measured here rather than in the worker, so that it still works when none is running.
        try:
            waiting, oldest, failed = await backlog()
            JOBS_WAITING.set(waiting)
            JOBS_OLDEST.set(oldest)
            JOBS_FAILED.set(failed)
        except Exception:
            logger.warning("backlog_unknown", exc_info=True)
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    api.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "web", html=True))
    return api
