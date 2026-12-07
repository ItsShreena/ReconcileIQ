from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any

from celery import Celery
from celery.signals import (
    before_task_publish,
    task_failure,
    task_postrun,
    task_prerun,
    task_retry,
    task_success,
    worker_process_shutdown,
    worker_ready,
)

from app.core.config import get_settings
from app.core.logging import (
    celery_task_id_ctx,
    configure_logging,
    redact_sensitive_text,
    request_id_ctx,
)
from app.core.metrics import (
    mark_multiprocess_worker_dead,
    record_celery_task_finished,
    record_celery_task_started,
    start_worker_metrics_http_server,
)
from app.core.redis_client import close_redis_clients, get_redis_client


@dataclass(frozen=True)
class RedisProbeResult:
    configured: bool
    healthy: bool
    latency_ms: float | None
    detail: str


_task_metrics_lock = threading.Lock()
_task_start_times: dict[str, tuple[float, str]] = {}
_duplicate_skipped_task_ids: set[str] = set()


def mark_celery_task_duplicate_skipped(task_id: str | None) -> None:
    if not task_id:
        return
    with _task_metrics_lock:
        _duplicate_skipped_task_ids.add(task_id)


def _complete_task_metrics(
    *,
    task_id: str | None,
    task_name: str | None,
    outcome: str,
) -> None:
    started_entry: tuple[float, str] | None = None
    final_outcome = outcome
    if task_id:
        with _task_metrics_lock:
            started_entry = _task_start_times.pop(task_id, None)
            if outcome == "succeeded" and task_id in _duplicate_skipped_task_ids:
                _duplicate_skipped_task_ids.discard(task_id)
                final_outcome = "duplicate_skipped"
            else:
                _duplicate_skipped_task_ids.discard(task_id)
    if started_entry is None:
        return
    started_at, recorded_name = started_entry
    record_celery_task_finished(
        task_name=task_name or recorded_name,
        outcome=final_outcome,
        duration_seconds=max(0.0, time.perf_counter() - started_at),
        decrement_in_progress=True,
    )


def create_celery_app() -> Celery:
    settings = get_settings()
    configure_logging(level=settings.LOG_LEVEL, use_json=settings.LOG_JSON)

    app = Celery(
        "reconcileiq",
        broker=settings.CELERY_BROKER_URL,
        backend=settings.CELERY_RESULT_BACKEND or settings.REDIS_URL,
        include=["app.workers.tasks"],
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        broker_connection_retry_on_startup=True,
        broker_transport_options={
            "visibility_timeout": 3600,
            "socket_timeout": settings.REDIS_SOCKET_TIMEOUT_SECONDS,
            "socket_connect_timeout": settings.REDIS_SOCKET_TIMEOUT_SECONDS,
            "retry_on_timeout": True,
        },
        task_soft_time_limit=300,
        task_time_limit=360,
        result_expires=3600,
        worker_hijack_root_logger=False,
    )
    return app


@before_task_publish.connect
def _propagate_request_id_header(headers: dict[str, Any] | None = None, **_: Any) -> None:
    if headers is None:
        return
    req_id = request_id_ctx.get()
    if req_id and "x_request_id" not in headers:
        headers["x_request_id"] = req_id


@task_prerun.connect
def _bind_worker_correlation_context(
    task_id: str | None = None,
    task: Any = None,
    **_: Any,
) -> None:
    celery_task_id_ctx.set(task_id)
    req_id: str | None = None
    if task is not None and getattr(task, "request", None) is not None:
        headers = getattr(task.request, "headers", None) or {}
        if isinstance(headers, dict):
            req_id = headers.get("x_request_id") or getattr(task.request, "x_request_id", None)
    request_id_ctx.set(str(req_id) if req_id else None)

    task_name = getattr(task, "name", None)
    if task_id:
        with _task_metrics_lock:
            _task_start_times[task_id] = (time.perf_counter(), str(task_name or ""))
    record_celery_task_started(task_name)


@task_success.connect
def _record_task_success_metrics(sender: Any = None, **_: Any) -> None:
    req = getattr(sender, "request", None)
    task_id = getattr(req, "id", None)
    task_name = getattr(sender, "name", None)
    _complete_task_metrics(
        task_id=str(task_id) if task_id else None,
        task_name=str(task_name) if task_name else None,
        outcome="succeeded",
    )


@task_retry.connect
def _record_task_retry_metrics(
    sender: Any = None,
    request: Any = None,
    **_: Any,
) -> None:
    req = request or getattr(sender, "request", None)
    task_id = getattr(req, "id", None)
    task_name = getattr(sender, "name", None)
    _complete_task_metrics(
        task_id=str(task_id) if task_id else None,
        task_name=str(task_name) if task_name else None,
        outcome="retried",
    )


@task_failure.connect
def _record_task_failure_metrics(
    sender: Any = None,
    task_id: str | None = None,
    **_: Any,
) -> None:
    req = getattr(sender, "request", None)
    effective_id = task_id or getattr(req, "id", None)
    task_name = getattr(sender, "name", None)
    _complete_task_metrics(
        task_id=str(effective_id) if effective_id else None,
        task_name=str(task_name) if task_name else None,
        outcome="failed",
    )


@task_postrun.connect
def _clear_worker_correlation_context(
    task_id: str | None = None,
    task: Any = None,
    **_: Any,
) -> None:
    # Fallback cleanup if a task exited without firing success/retry/failure
    _complete_task_metrics(
        task_id=task_id,
        task_name=getattr(task, "name", None),
        outcome="failed",
    )
    celery_task_id_ctx.set(None)
    request_id_ctx.set(None)


@worker_ready.connect
def _start_worker_prometheus_endpoint(**_: Any) -> None:
    if os.environ.get("ENABLE_WORKER_METRICS_SERVER", "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }:
        return
    settings = get_settings()
    start_worker_metrics_http_server(settings.WORKER_METRICS_PORT)


@worker_process_shutdown.connect
def _cleanup_worker_multiprocess_metrics(pid: int | None = None, **_: Any) -> None:
    close_redis_clients()
    mark_multiprocess_worker_dead(pid)


def probe_redis(timeout_seconds: float = 3.0) -> RedisProbeResult:
    """Probe Redis broker/cache availability with PING and redacted error reporting."""
    settings = get_settings()
    if not settings.REDIS_URL:
        return RedisProbeResult(
            configured=False,
            healthy=False,
            latency_ms=None,
            detail="REDIS_URL is not configured.",
        )

    started = time.perf_counter()
    try:
        client = get_redis_client(
            settings.REDIS_URL,
            timeout_seconds=timeout_seconds,
            max_connections=settings.REDIS_MAX_CONNECTIONS,
        )
        pong = bool(client.ping())
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return RedisProbeResult(
            configured=True,
            healthy=pong,
            latency_ms=latency_ms,
            detail="Redis PING succeeded." if pong else "Redis PING returned false.",
        )
    except Exception as exc:  # pragma: no cover - relies on live Redis failure
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        safe_msg = redact_sensitive_text(str(exc))[:200]
        return RedisProbeResult(
            configured=True,
            healthy=False,
            latency_ms=latency_ms,
            detail=f"Redis probe failed: {safe_msg}",
        )


celery_app = create_celery_app()
