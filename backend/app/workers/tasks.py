from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager

from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.core.redis_client import get_redis_client
from app.db.base import build_session_factory
from app.models.reconciliation import ImportStatus
from app.services.ai_reconciliation_service import execute_ai_reconciliation_run
from app.services.audit_service import record_audit_event
from app.services.gemini_client import (
    GeminiRateLimitError,
    GeminiTimeoutError,
    GeminiTransientApiError,
)
from app.services.reconciliation_service import execute_reconciliation_run
from app.workers.celery_app import celery_app, mark_celery_task_duplicate_skipped

logger = logging.getLogger(__name__)


@contextmanager
def _redis_run_lock(run_id: str, *, lock_prefix: str = "reconcileiq:lock:run", timeout_seconds: int = 300):
    """Best-effort Redis distributed mutex preventing duplicate concurrent Celery execution."""
    settings = get_settings()
    if not settings.REDIS_URL:
        yield True
        return

    try:
        client = get_redis_client(
            settings.REDIS_URL,
            timeout_seconds=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
            max_connections=settings.REDIS_MAX_CONNECTIONS,
        )
        lock = client.lock(f"{lock_prefix}:{run_id}", timeout=timeout_seconds, blocking=False)
        acquired = bool(lock.acquire(blocking=False))
    except Exception as exc:  # pragma: no cover - relies on live Redis
        logger.warning("Redis lock unavailable for %s:%s (%s); falling back to DB row lock.", lock_prefix, run_id, exc)
        yield True
        return

    try:
        yield acquired
    finally:
        if acquired:
            try:
                lock.release()
            except Exception:
                pass


@celery_app.task(
    name="reconcileiq.run_reconciliation",
    bind=True,
    max_retries=3,
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    retry_jitter=True,
)
def run_reconciliation_task(self, run_id: str) -> dict[str, object]:
    """Execute deterministic Stages 1-3 reconciliation for a queued ReconciliationRun."""
    with _redis_run_lock(run_id, lock_prefix="reconcileiq:lock:run") as acquired:
        if not acquired:
            mark_celery_task_duplicate_skipped(getattr(self.request, "id", None))
            logger.info("Duplicate Celery delivery skipped for active run %s.", run_id)
            return {"run_id": run_id, "status": "duplicate_delivery_skipped"}

        session_factory = build_session_factory()
        with session_factory() as db:
            run = execute_reconciliation_run(db, uuid.UUID(run_id))

            ai_task_id: str | None = None
            settings = get_settings()
            if run.status == ImportStatus.COMPLETED and settings.is_gemini_configured:
                try:
                    ai_async = run_ai_reconciliation_task.delay(str(run.id))
                    ai_task_id = str(ai_async.id)
                    record_audit_event(
                        db,
                        workspace_id=run.workspace_id,
                        actor_user_id=None,
                        entity_type="reconciliation_run",
                        entity_id=run.id,
                        action="reconciliation.ai_queued",
                        previous_value={"ai_invoked_count": run.ai_invoked_count or 0},
                        updated_value={
                            "status": "queued",
                            "celery_task_id": ai_task_id,
                            "model_identifier": settings.GEMINI_MODEL,
                            "prompt_version": settings.AI_PROMPT_VERSION,
                            "auto_queued_by_worker": True,
                        },
                        reason="Stage 4 advisory Gemini AI disambiguation automatically queued by worker.",
                    )
                    db.commit()
                except Exception as exc:  # pragma: no cover - best-effort async trigger
                    db.rollback()
                    try:
                        record_audit_event(
                            db,
                            workspace_id=run.workspace_id,
                            actor_user_id=None,
                            entity_type="reconciliation_run",
                            entity_id=run.id,
                            action="reconciliation.ai_dispatch_failed",
                            previous_value={"status": run.status.value},
                            updated_value={
                                "status": "dispatch_failed",
                                "failure_stage": "worker_ai_auto_queue",
                                "error_message": str(exc)[:300],
                            },
                            reason="Worker failed to auto-enqueue Stage 4 Gemini AI task.",
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                    logger.warning(
                        "Deterministic run %s completed, but automatic Stage 4 queueing failed: %s",
                        run.id,
                        exc,
                    )

            return {
                "run_id": str(run.id),
                "status": run.status.value,
                "total_processed": run.total_processed,
                "auto_matched_count": run.auto_matched_count,
                "review_count": run.review_count,
                "unmatched_count": run.unmatched_count,
                "ai_task_id": ai_task_id,
            }


@celery_app.task(
    name="reconcileiq.run_ai_assisted_matching",
    bind=True,
    max_retries=3,
    autoretry_for=(
        GeminiRateLimitError,
        GeminiTimeoutError,
        GeminiTransientApiError,
        OperationalError,
    ),
    retry_backoff=True,
    retry_jitter=True,
)
def run_ai_reconciliation_task(self, run_id: str) -> dict[str, object]:
    """Execute advisory Stage 4 Gemini AI disambiguation for unresolved items in a completed run.

    Retries ONLY transient Gemini rate-limit, timeout, upstream 5xx, and DB connection errors.
    Permanent credential, schema, or candidate-allowlist errors are logged and never retried infinitely.
    """
    with _redis_run_lock(run_id, lock_prefix="reconcileiq:lock:ai_run") as acquired:
        if not acquired:
            mark_celery_task_duplicate_skipped(getattr(self.request, "id", None))
            logger.info("Duplicate AI Stage 4 Celery delivery skipped for run %s.", run_id)
            return {"run_id": run_id, "status": "duplicate_delivery_skipped"}

        session_factory = build_session_factory()
        with session_factory() as db:
            run = execute_ai_reconciliation_run(db, uuid.UUID(run_id))
            return {
                "run_id": str(run.id),
                "status": run.status.value,
                "ai_invoked_count": run.ai_invoked_count,
            }
