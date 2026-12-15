import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .api.routes.admin import router as admin_router
from .api.routes.attachments import router as attachments_router
from .api.routes.auth import router as auth_router
from .api.routes.sync import router as sync_router
from .api.routes.telegram import router as telegram_router
from .core.config import settings
from .core.logging import bind_request_context, configure_logging, reset_request_context
from .core.telemetry import setup_tracing
from .db.migrations import run_migrations

configure_logging()
logger = logging.getLogger(__name__)
_EXTENDED_LOGS = settings.log_profile == "extended"
_SENSITIVE_HEADERS = {"authorization", "cookie", "x-admin-token"}
_QUIET_PATHS = {"/metrics", "/health"}  # scrapes/healthchecks are not part of the measured workload


@asynccontextmanager
async def lifespan(curr_app: FastAPI):
    logger.info("Application startup initiated")
    if settings.run_migrations_on_startup:
        logger.info("Running database migrations on startup")
        run_migrations()
        logger.info("Database migrations finished")
    yield
    logger.info("Application shutdown completed")


app = FastAPI(
    title="StudyMate Server API",
    version="1.3.0",
    description="Server API for StudyMate",
    lifespan=lifespan,
)


def _log_response(logger_: logging.Logger, status_code: int, message: str, *args) -> None:
    if status_code >= 500:
        logger_.error(message, *args)
    elif status_code >= 400:
        logger_.warning(message, *args)
    else:
        logger_.info(message, *args)


def _headers_for_log(headers) -> str:
    return ", ".join(
        f"{name}={'***' if name.lower() in _SENSITIVE_HEADERS else value}" for name, value in headers.items()
    )


@app.middleware("http")
async def log_requests(request: Request, call_next):
    if request.url.path in _QUIET_PATHS:
        return await call_next(request)
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    start = time.perf_counter()
    client = request.client
    client_host = client.host if client is not None else "unknown"
    user_agent = request.headers.get("User-Agent", "-")

    context_tokens = bind_request_context(
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        client=client_host,
        user_agent=user_agent,
    )

    logger.info("Request started")
    if _EXTENDED_LOGS:
        logger.debug(
            "Request details | query=%s | content_length=%s | headers=%s",
            request.url.query or "-",
            request.headers.get("content-length", "-"),
            _headers_for_log(request.headers),
        )

    try:
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001
            duration_ms = (time.perf_counter() - start) * 1000
            logger.exception(
                "Request failed with unhandled exception | duration_ms=%.2f",
                duration_ms,
            )
            response = JSONResponse(
                status_code=500,
                content={"detail": "Internal server error", "requestId": request_id},
            )

        duration_ms = (time.perf_counter() - start) * 1000

        _log_response(
            logger,
            response.status_code,
            "Request completed | status=%s | duration_ms=%.2f",
            response.status_code,
            duration_ms,
        )

        if _EXTENDED_LOGS:
            logger.debug(
                "Response details | content_length=%s | content_type=%s",
                response.headers.get("content-length", "-"),
                response.headers.get("content-type", "-"),
            )
        response.headers["X-Request-ID"] = request_id
        return response

    finally:
        reset_request_context(context_tokens)


app.include_router(auth_router)
app.include_router(sync_router)
app.include_router(attachments_router)
app.include_router(admin_router)
app.include_router(telegram_router)


setup_tracing(app)


@app.get("/metrics", include_in_schema=False)
def metrics():
    """Prometheus self-metrics (LR6): CPU spent on logging/tracing, log volume, spans."""
    import os

    from fastapi.responses import Response
    from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, generate_latest

    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess

        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        registry = REGISTRY
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return {
        "name": "StudyMate Server API",
        "docs": "/docs",
        "health": "/health",
    }
