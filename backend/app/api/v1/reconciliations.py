from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require_workspace_roles
from app.core.config import get_settings
from app.core.rate_limit import rate_limit_by_ip
from app.db.base import get_db
from app.models.reconciliation import (
    AISuggestionLog,
    ImportStatus,
    ReconciliationRun,
    WorkspaceRole,
)
from app.schemas.reconciliation import (
    AIAssistDispatchResponse,
    AISuggestionLogDTO,
    ReconciliationRunDTO,
    ReconciliationRunRequest,
)
from app.services.audit_service import record_audit_event
from app.services.reconciliation_service import create_pending_reconciliation_run
from app.workers.tasks import run_ai_reconciliation_task, run_reconciliation_task

router = APIRouter(prefix="/reconciliations", tags=["Reconciliations"])

_ai_rate_limit = rate_limit_by_ip(scope="ai_assist", limit_setting="RATE_LIMIT_AI_PER_MINUTE")


def _to_run_dto(run: ReconciliationRun) -> ReconciliationRunDTO:
    return ReconciliationRunDTO(
        id=run.id,
        workspace_id=run.workspace_id,
        triggered_by=run.triggered_by,
        celery_task_id=run.celery_task_id,
        idempotency_key=run.idempotency_key,
        status=run.status.value,  # type: ignore[arg-type]
        total_processed=run.total_processed,
        auto_matched_count=run.auto_matched_count,
        review_count=run.review_count,
        unmatched_count=run.unmatched_count,
        ai_invoked_count=run.ai_invoked_count,
        duration_ms=run.duration_ms,
        error_message=run.error_message,
        config_snapshot=run.config_snapshot or {},
        started_at=run.started_at,
        completed_at=run.completed_at,
    )


@router.post("/run", response_model=ReconciliationRunDTO, status_code=status.HTTP_202_ACCEPTED)
def trigger_reconciliation_run(
    payload: ReconciliationRunRequest | None = Body(default=None),
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT)
    ),
    db: Session = Depends(get_db),
) -> ReconciliationRunDTO:
    settings = get_settings()
    if not settings.is_worker_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis and Celery broker are not configured in this environment.",
        )

    effective_key = idempotency_key_header or (payload.idempotency_key if payload else None)
    run, created_new = create_pending_reconciliation_run(
        db,
        workspace=ctx.workspace,
        user_id=ctx.user.id,
        idempotency_key=effective_key,
    )

    if created_new:
        try:
            async_result = run_reconciliation_task.delay(str(run.id))
            run.celery_task_id = str(async_result.id)
            db.commit()
            db.refresh(run)
        except Exception as exc:
            run.status = ImportStatus.FAILED
            run.error_message = f"Failed to enqueue Celery task: {exc}"[:1000]
            run.completed_at = datetime.now(timezone.utc)
            record_audit_event(
                db,
                workspace_id=ctx.workspace.id,
                actor_user_id=ctx.user.id,
                entity_type="reconciliation_run",
                entity_id=run.id,
                action="reconciliation.failed",
                previous_value={"status": ImportStatus.PENDING.value},
                updated_value={
                    "status": ImportStatus.FAILED.value,
                    "failure_stage": "queue_dispatch",
                    "error_message": run.error_message[:300],
                },
                reason="Failed to enqueue Stages 1-3 reconciliation task on Celery broker.",
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to enqueue reconciliation task on Celery broker.",
            ) from exc

    return _to_run_dto(run)


@router.post(
    "/{run_id}/ai-assist",
    response_model=AIAssistDispatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_ai_rate_limit)],
)
def trigger_ai_assist_stage(
    run_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT)
    ),
    db: Session = Depends(get_db),
) -> AIAssistDispatchResponse:
    settings = get_settings()
    if not settings.is_worker_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis and Celery broker are not configured in this environment.",
        )
    if not settings.is_gemini_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="GEMINI_API_KEY is not configured on the server; Stage 4 AI assistance is disabled while deterministic matching remains active.",
        )
    if settings.is_gemini_model_deprecated:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                f"Configured GEMINI_MODEL '{settings.GEMINI_MODEL}' is deprecated/unsupported; "
                "update GEMINI_MODEL (for example 'gemini-4-hydrogen') to run Stage 4 AI assistance while deterministic matching remains active."
            ),
        )

    run = db.scalar(
        select(ReconciliationRun).where(
            ReconciliationRun.id == run_id,
            ReconciliationRun.workspace_id == ctx.workspace.id,
        )
    )
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reconciliation run not found.",
        )
    if run.status != ImportStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Deterministic Stages 1-3 must complete before Stage 4 AI disambiguation can run.",
        )

    try:
        async_result = run_ai_reconciliation_task.delay(str(run.id))
    except Exception as exc:
        record_audit_event(
            db,
            workspace_id=ctx.workspace.id,
            actor_user_id=ctx.user.id,
            entity_type="reconciliation_run",
            entity_id=run.id,
            action="reconciliation.ai_dispatch_failed",
            previous_value={"status": run.status.value},
            updated_value={
                "status": "dispatch_failed",
                "failure_stage": "ai_queue_dispatch",
                "error_message": str(exc)[:300],
            },
            reason="Failed to enqueue Stage 4 Gemini AI task on Celery broker.",
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to enqueue Stage 4 Gemini AI task on Celery broker.",
        ) from exc

    record_audit_event(
        db,
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        entity_type="reconciliation_run",
        entity_id=run.id,
        action="reconciliation.ai_queued",
        previous_value={"ai_invoked_count": run.ai_invoked_count or 0},
        updated_value={
            "status": "queued",
            "celery_task_id": str(async_result.id),
            "model_identifier": settings.GEMINI_MODEL,
            "prompt_version": settings.AI_PROMPT_VERSION,
        },
        reason="Stage 4 advisory Gemini AI disambiguation queued.",
    )
    db.commit()

    return AIAssistDispatchResponse(
        run_id=run.id,
        celery_task_id=str(async_result.id),
        status="queued",
        model_identifier=settings.GEMINI_MODEL,
        prompt_version=settings.AI_PROMPT_VERSION,
        message="Stage 4 advisory Gemini AI disambiguation queued for unresolved items.",
    )


@router.get("/{run_id}/ai-logs", response_model=list[AISuggestionLogDTO])
def list_run_ai_logs(
    run_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> list[AISuggestionLogDTO]:
    run = db.scalar(
        select(ReconciliationRun).where(
            ReconciliationRun.id == run_id,
            ReconciliationRun.workspace_id == ctx.workspace.id,
        )
    )
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reconciliation run not found.",
        )

    logs = db.scalars(
        select(AISuggestionLog)
        .where(
            AISuggestionLog.workspace_id == ctx.workspace.id,
            AISuggestionLog.run_id == run.id,
        )
        .order_by(AISuggestionLog.processed_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [
        AISuggestionLogDTO(
            id=item.id,
            run_id=item.run_id,
            bank_line_id=item.bank_line_id,
            match_id=item.match_id,
            status=item.status.value,  # type: ignore[arg-type]
            model_identifier=item.model_identifier,
            prompt_version=item.prompt_version,
            candidate_ids_supplied=list(item.candidate_ids_supplied or []),
            selected_candidate_id=item.selected_candidate_id,
            model_confidence_score=item.model_confidence_score,
            backend_confidence_score=item.backend_confidence_score,
            decision_status=item.decision_status,
            explanation=item.explanation,
            supporting_evidence=list(item.supporting_evidence or []),
            uncertainty_flags=list(item.uncertainty_flags or []),
            error_category=item.error_category,
            error_message=item.error_message,
            processed_at=item.processed_at,
        )
        for item in logs
    ]


@router.get("", response_model=list[ReconciliationRunDTO])
def list_reconciliation_runs(
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> list[ReconciliationRunDTO]:
    runs = db.scalars(
        select(ReconciliationRun)
        .where(ReconciliationRun.workspace_id == ctx.workspace.id)
        .order_by(ReconciliationRun.started_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [_to_run_dto(r) for r in runs]


@router.get("/{run_id}", response_model=ReconciliationRunDTO)
def get_reconciliation_run(
    run_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> ReconciliationRunDTO:
    run = db.scalar(
        select(ReconciliationRun).where(
            ReconciliationRun.id == run_id,
            ReconciliationRun.workspace_id == ctx.workspace.id,
        )
    )
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reconciliation run not found.",
        )
    return _to_run_dto(run)
