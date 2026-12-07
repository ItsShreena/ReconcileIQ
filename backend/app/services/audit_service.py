from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from app.models.reconciliation import AuditEvent, User
from app.schemas.reconciliation import AuditEventDTO, AuditEventListResponse
from app.services.audit_policy import (
    format_audit_for_role,
    infer_actor_type,
    parse_audit_date_range,
    role_allows_full_audit_diffs,
    sanitize_audit_payload,
    sanitize_audit_text,
)


def record_audit_event(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    previous_value: dict[str, Any] | None = None,
    updated_value: dict[str, Any] | None = None,
    reason: str | None = None,
    actor_type: str | None = None,
) -> AuditEvent:
    resolved_actor_type = infer_actor_type(actor_user_id, actor_type)
    safe_previous = sanitize_audit_payload(previous_value)
    safe_updated = sanitize_audit_payload(updated_value)
    safe_reason = sanitize_audit_text(reason, max_length=1000)

    event = AuditEvent(
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        actor_type=resolved_actor_type,
        entity_type=entity_type.strip()[:64],
        entity_id=entity_id,
        action=action.strip()[:80],
        previous_value=safe_previous,
        updated_value=safe_updated,
        reason=safe_reason,
    )
    db.add(event)
    return event


def list_workspace_audit_events(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    role: str,
    entity_type: str | None = None,
    action: str | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AuditEventListResponse:
    bounds = parse_audit_date_range(date_from, date_to)
    allow_diffs = role_allows_full_audit_diffs(role)

    filters = [AuditEvent.workspace_id == workspace_id]
    if entity_type and entity_type.strip():
        filters.append(AuditEvent.entity_type == entity_type.strip())
    if action and action.strip():
        filters.append(AuditEvent.action == action.strip())
    if actor_user_id is not None:
        filters.append(AuditEvent.actor_user_id == actor_user_id)
    if actor_type and actor_type.strip():
        filters.append(AuditEvent.actor_type == actor_type.strip().lower())
    if bounds.start_inclusive is not None:
        filters.append(AuditEvent.created_at >= bounds.start_inclusive)
    if bounds.end_exclusive is not None:
        filters.append(AuditEvent.created_at < bounds.end_exclusive)
    elif bounds.end_inclusive is not None:
        filters.append(AuditEvent.created_at <= bounds.end_inclusive)

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        search_clauses = [
            AuditEvent.action.ilike(pattern),
            AuditEvent.entity_type.ilike(pattern),
            cast(AuditEvent.entity_id, String).ilike(pattern),
            User.email.ilike(pattern),
        ]
        # Prevent viewers from using `q` as a search oracle against redacted reasons.
        if allow_diffs:
            search_clauses.append(AuditEvent.reason.ilike(pattern))
        filters.append(or_(*search_clauses))

    total_stmt = (
        select(func.count(AuditEvent.id))
        .select_from(AuditEvent)
        .outerjoin(User, User.id == AuditEvent.actor_user_id)
        .where(*filters)
    )
    total = int(db.scalar(total_stmt) or 0)

    rows = db.execute(
        select(AuditEvent, User.email)
        .outerjoin(User, User.id == AuditEvent.actor_user_id)
        .where(*filters)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    items = [
        AuditEventDTO(
            **format_audit_for_role(
                role=role,
                event_id=event.id,
                workspace_id=event.workspace_id,
                actor_user_id=event.actor_user_id,
                actor_type=event.actor_type,
                actor_email=actor_email,
                entity_type=event.entity_type,
                entity_id=event.entity_id,
                action=event.action,
                previous_value=event.previous_value,
                updated_value=event.updated_value,
                reason=event.reason,
                created_at=event.created_at,
            )
        )
        for event, actor_email in rows
    ]

    return AuditEventListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )
