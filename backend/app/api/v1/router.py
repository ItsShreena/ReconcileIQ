from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.api.v1 import audit, auth, imports, matches, reconciliations, records, reports
from app.core.config import get_settings, validate_startup_configuration
from app.core.metrics import record_readiness_probe
from app.db.base import probe_database
from app.schemas.reconciliation import (
    HealthResponse,
    LivenessResponse,
    ProbeStatusDTO,
    ReadinessResponse,
    VersionResponse,
)
from app.workers.celery_app import probe_redis

api_router = APIRouter()

api_router.include_router(auth.router)
api_router.include_router(imports.router)
api_router.include_router(records.router)
api_router.include_router(reconciliations.router)
api_router.include_router(matches.router)
api_router.include_router(audit.router)
api_router.include_router(reports.router)


@api_router.get("/health", response_model=HealthResponse, tags=["System"])
def health_check() -> HealthResponse:
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service="reconcileiq-api",
        phase="phase-8-self-hosted-cd",
        version=settings.APP_VERSION,
        git_sha=settings.GIT_SHA,
        build_date=settings.BUILD_DATE,
        backend_configured={
            "database": settings.is_database_configured,
            "redis_celery": settings.is_worker_configured,
            "jwt_auth": settings.is_auth_configured,
            "gemini": settings.is_gemini_configured,
        },
    )


@api_router.get("/version", response_model=VersionResponse, tags=["System"])
def version_metadata() -> VersionResponse:
    settings = get_settings()
    return VersionResponse(
        service="reconcileiq-api",
        version=settings.APP_VERSION,
        git_sha=settings.GIT_SHA,
        build_date=settings.BUILD_DATE,
        environment=settings.ENVIRONMENT,
    )


@api_router.get("/health/live", response_model=LivenessResponse, tags=["System"])
def liveness_probe() -> LivenessResponse:
    settings = get_settings()
    return LivenessResponse(
        status="alive",
        service="reconcileiq-api",
        environment=settings.ENVIRONMENT,
        version=settings.APP_VERSION,
        git_sha=settings.GIT_SHA,
    )


@api_router.get("/health/ready", response_model=ReadinessResponse, tags=["System"])
def readiness_probe(response: Response) -> ReadinessResponse:
    settings = get_settings()
    config_check = validate_startup_configuration(settings, raise_on_deployed_error=False)
    db_probe = probe_database()
    redis_probe = probe_redis()
    record_readiness_probe("database", healthy=db_probe.healthy, latency_ms=db_probe.latency_ms)
    record_readiness_probe("redis", healthy=redis_probe.healthy, latency_ms=redis_probe.latency_ms)

    ready = config_check.valid and db_probe.healthy and redis_probe.healthy
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if ready else "degraded",
        service="reconcileiq-api",
        environment=settings.ENVIRONMENT,
        config_valid=config_check.valid,
        config_errors=list(config_check.errors),
        config_warnings=list(config_check.warnings),
        checks={
            "database": ProbeStatusDTO(
                configured=db_probe.configured,
                healthy=db_probe.healthy,
                latency_ms=db_probe.latency_ms,
                detail=db_probe.detail,
            ),
            "redis": ProbeStatusDTO(
                configured=redis_probe.configured,
                healthy=redis_probe.healthy,
                latency_ms=redis_probe.latency_ms,
                detail=redis_probe.detail,
            ),
        },
    )
