from __future__ import annotations

import logging
import re
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.v1.router import api_router
from app.core.config import get_settings, validate_startup_configuration
from app.core.logging import (
    configure_logging,
    redact_sensitive_text,
    request_id_ctx,
    workspace_id_ctx,
)
from app.core.metrics import (
    mark_multiprocess_worker_dead,
    record_http_request,
    render_prometheus_metrics,
    track_http_in_progress,
)
from app.core.redis_client import close_redis_clients
from app.db.base import dispose_engine

logger = logging.getLogger(__name__)

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    settings = get_settings()
    configure_logging(level=settings.LOG_LEVEL, use_json=settings.LOG_JSON)
    validation = validate_startup_configuration(settings, raise_on_deployed_error=True)
    for warning in validation.warnings:
        logger.warning("Startup config warning: %s", warning)
    logger.info(
        "ReconcileIQ API initialized (env=%s, db_configured=%s, worker_configured=%s, storage_backend=%s)",
        settings.ENVIRONMENT,
        settings.is_database_configured,
        settings.is_worker_configured,
        settings.STORAGE_BACKEND,
    )
    try:
        yield
    finally:
        logger.info("ReconcileIQ API shutting down; disposing database and Redis connection pools.")
        dispose_engine()
        close_redis_clients()
        mark_multiprocess_worker_dead()


def _resolve_request_id(raw_header: str | None) -> str:
    candidate = (raw_header or "").strip()
    if candidate and _SAFE_REQUEST_ID_RE.match(candidate):
        return candidate
    return str(uuid.uuid4())


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(level=settings.LOG_LEVEL, use_json=settings.LOG_JSON)

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description="ReconcileIQ bank-to-ledger reconciliation REST API",
        lifespan=_app_lifespan,
    )

    @app.middleware("http")
    async def request_context_and_security_middleware(request: Request, call_next):
        req_id = _resolve_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = req_id
        req_token = request_id_ctx.set(req_id)
        ws_token = workspace_id_ctx.set(None)
        started = time.perf_counter()
        is_metrics_scrape = request.url.path == "/metrics"
        tracked_in_progress = False

        if not is_metrics_scrape:
            track_http_in_progress(request.method, 1)
            tracked_in_progress = True

        try:
            content_length_raw = request.headers.get("Content-Length")
            if content_length_raw is not None:
                try:
                    content_length = int(content_length_raw)
                except ValueError:
                    elapsed_s = max(0.0, time.perf_counter() - started)
                    if not is_metrics_scrape:
                        record_http_request(
                            method=request.method,
                            route="middleware_rejected",
                            status_code=status.HTTP_400_BAD_REQUEST,
                            duration_seconds=elapsed_s,
                        )
                    return JSONResponse(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        content={"detail": "Invalid Content-Length header.", "request_id": req_id},
                        headers={"X-Request-ID": req_id},
                    )
                if content_length > settings.MAX_REQUEST_BODY_BYTES:
                    too_large_status = getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413)
                    elapsed_s = max(0.0, time.perf_counter() - started)
                    if not is_metrics_scrape:
                        record_http_request(
                            method=request.method,
                            route="middleware_rejected",
                            status_code=too_large_status,
                            duration_seconds=elapsed_s,
                        )
                    return JSONResponse(
                        status_code=too_large_status,
                        content={
                            "detail": (
                                f"Request body exceeds maximum allowed size of "
                                f"{settings.MAX_REQUEST_BODY_BYTES} bytes."
                            ),
                            "request_id": req_id,
                        },
                        headers={"X-Request-ID": req_id},
                    )

            response = await call_next(request)
            elapsed_s = max(0.0, time.perf_counter() - started)
            duration_ms = round(elapsed_s * 1000.0, 2)

            if not is_metrics_scrape:
                route_obj = request.scope.get("route")
                route_template = getattr(route_obj, "path", None) or "unmatched"
                record_http_request(
                    method=request.method,
                    route=route_template,
                    status_code=response.status_code,
                    duration_seconds=elapsed_s,
                )

            response.headers["X-Request-ID"] = req_id
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            response.headers.setdefault(
                "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
            )
            if settings.is_deployed_environment:
                response.headers.setdefault(
                    "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
                )

            if not is_metrics_scrape:
                logger.info(
                    "http_request",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": response.status_code,
                        "duration_ms": duration_ms,
                    },
                )
            return response
        except Exception:
            if not is_metrics_scrape:
                route_obj = request.scope.get("route")
                route_template = getattr(route_obj, "path", None) or "unmatched"
                record_http_request(
                    method=request.method,
                    route=route_template,
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    duration_seconds=max(0.0, time.perf_counter() - started),
                )
            raise
        finally:
            if tracked_in_progress:
                track_http_in_progress(request.method, -1)
            workspace_id_ctx.reset(ws_token)
            request_id_ctx.reset(req_token)

    trusted_hosts = settings.trusted_hosts_list
    if "*" not in trusted_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Workspace-ID",
            "Idempotency-Key",
            "X-Request-ID",
        ],
        expose_headers=["Content-Disposition", "X-Request-ID"],
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or request_id_ctx.get()
        headers = dict(exc.headers or {})
        if req_id:
            headers["X-Request-ID"] = req_id
        detail = redact_sensitive_text(exc.detail) if isinstance(exc.detail, str) else exc.detail
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail, **({"request_id": req_id} if req_id else {})},
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or request_id_ctx.get()
        sanitized_errors = [
            {
                "loc": err.get("loc"),
                "msg": redact_sensitive_text(str(err.get("msg", "Validation error"))),
                "type": err.get("type"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": sanitized_errors, **({"request_id": req_id} if req_id else {})},
            headers={"X-Request-ID": req_id} if req_id else None,
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or request_id_ctx.get()
        logger.exception(
            "Unhandled API exception on %s %s: %s",
            request.method,
            request.url.path,
            redact_sensitive_text(str(exc)),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "An internal server error occurred.",
                **({"request_id": req_id} if req_id else {}),
            },
            headers={"X-Request-ID": req_id} if req_id else None,
        )

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics() -> Response:
        if not get_settings().METRICS_ENABLED:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"detail": "Metrics endpoint is disabled."},
            )
        payload, content_type = render_prometheus_metrics()
        return Response(
            content=payload,
            media_type=content_type,
            headers={"Cache-Control": "no-store"},
        )

    app.include_router(api_router, prefix=settings.API_V1_PREFIX)
    return app


app = create_app()
