from __future__ import annotations

import logging
import time
from collections.abc import Generator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings
from app.core.logging import redact_sensitive_text

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """SQLAlchemy 2.0 declarative base for all ReconcileIQ PostgreSQL tables."""


@dataclass(frozen=True)
class DatabaseProbeResult:
    configured: bool
    healthy: bool
    latency_ms: float | None
    detail: str


_engine_ref: Engine | None = None


def _build_connect_args() -> dict[str, Any]:
    settings = get_settings()
    connect_args: dict[str, Any] = {}
    if settings.DB_SSL_MODE:
        connect_args["sslmode"] = settings.DB_SSL_MODE
    if settings.DB_SSL_ROOT_CERT:
        connect_args["sslrootcert"] = settings.DB_SSL_ROOT_CERT
    return connect_args


@lru_cache
def get_engine() -> Engine:
    global _engine_ref
    settings = get_settings()
    if not settings.DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is not configured. Configure PostgreSQL environment variables before starting the API."
        )
    connect_args = _build_connect_args()
    engine = create_engine(
        settings.DATABASE_URL,
        pool_pre_ping=True,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT,
        pool_recycle=settings.DB_POOL_RECYCLE,
        connect_args=connect_args,
    )
    _engine_ref = engine
    return engine


def dispose_engine() -> None:
    """Safely dispose active SQLAlchemy connection pool during graceful shutdown."""
    global _engine_ref
    if _engine_ref is not None:
        try:
            _engine_ref.dispose()
        finally:
            _engine_ref = None
    if hasattr(get_engine, "cache_clear"):
        get_engine.cache_clear()


def build_session_factory() -> sessionmaker[Session]:
    engine = get_engine()
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def probe_database(timeout_seconds: float = 3.0) -> DatabaseProbeResult:
    """Probe PostgreSQL readiness with SELECT 1 and redacted error reporting."""
    settings = get_settings()
    if not settings.is_database_configured:
        return DatabaseProbeResult(
            configured=False,
            healthy=False,
            latency_ms=None,
            detail="DATABASE_URL is not configured.",
        )

    started = time.perf_counter()
    try:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return DatabaseProbeResult(
            configured=True,
            healthy=True,
            latency_ms=latency_ms,
            detail="PostgreSQL connection verified.",
        )
    except Exception as exc:  # pragma: no cover - relies on live DB failure
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        safe_msg = redact_sensitive_text(str(exc))[:200]
        logger.warning("PostgreSQL readiness probe failed (%sms): %s", latency_ms, safe_msg)
        return DatabaseProbeResult(
            configured=True,
            healthy=False,
            latency_ms=latency_ms,
            detail=f"PostgreSQL probe failed: {safe_msg}",
        )


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a transaction-safe PostgreSQL session."""
    settings = get_settings()
    if not settings.is_database_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="PostgreSQL database is not configured in this environment.",
        )

    session_factory = build_session_factory()
    db = session_factory()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
