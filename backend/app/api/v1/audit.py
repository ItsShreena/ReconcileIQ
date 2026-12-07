from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require_workspace_roles
from app.db.base import get_db
from app.schemas.reconciliation import AuditEventListResponse
from app.services.audit_service import list_workspace_audit_events

router = APIRouter(tags=["Audit"])


@router.get("/audit-events", response_model=AuditEventListResponse)
def list_audit_events(
    entity_type: str | None = Query(default=None, max_length=64),
    action: str | None = Query(default=None, max_length=80),
    actor_user_id: uuid.UUID | None = Query(default=None),
    actor_type: Literal["system", "user"] | None = Query(default=None),
    date_from: str | None = Query(default=None, max_length=64),
    date_to: str | None = Query(default=None, max_length=64),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> AuditEventListResponse:
    try:
        return list_workspace_audit_events(
            db,
            workspace_id=ctx.workspace.id,
            role=ctx.membership.role.value,
            entity_type=entity_type,
            action=action,
            actor_user_id=actor_user_id,
            actor_type=actor_type,
            date_from=date_from,
            date_to=date_to,
            q=q,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
