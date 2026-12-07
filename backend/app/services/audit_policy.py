"""Pure-Python audit trail sanitization, actor attribution, role visibility, and query parsing helpers.

Kept dependency-free (stdlib only) so Phase 6A security and attribution invariants
can be verified directly in pure Python as well as inside PostgreSQL integration suites.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

ActorType = Literal["system", "user"]
ActorStatus = Literal["system", "user", "deleted_user"]
WorkspaceRoleName = Literal["owner", "accountant", "reviewer", "viewer"]

FULL_AUDIT_DIFF_ROLES: frozenset[str] = frozenset({"owner", "accountant", "reviewer"})
BASIC_AUDIT_METADATA_ROLES: frozenset[str] = frozenset({"viewer"})

SENSITIVE_AUDIT_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "password_hash",
        "hashed_password",
        "access_token",
        "refresh_token",
        "id_token",
        "jwt",
        "jwt_secret_key",
        "secret",
        "secret_key",
        "api_key",
        "gemini_api_key",
        "authorization",
        "cookie",
        "set_cookie",
        "source_row",
        "raw_row",
        "raw_csv_row",
        "owner_email",
    }
)

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "password",
    "secret",
    "api_key",
    "token",
    "authorization",
    "source_row",
)

_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_GEMINI_KEY_PATTERN = re.compile(r"\bAIza[0-9A-Za-z\-_]{15,}\b")
_SK_KEY_PATTERN = re.compile(r"\bsk-[A-Za-z0-9\-_]{12,}\b")
_DB_URI_CREDS_PATTERN = re.compile(r"(?i)\b(postgres(?:ql)?|redis|amqp)://[^:\s/@]+:[^@\s]+@")
_ISO_DATE_ONLY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

ACTION_SUMMARY_LABELS: dict[str, str] = {
    "workspace.created": "Workspace provisioned",
    "workspace.settings_updated": "Workspace preferences updated",
    "statement.imported": "CSV statement or ledger imported",
    "reconciliation.queued": "Deterministic reconciliation run queued",
    "reconciliation.completed": "Deterministic reconciliation run completed",
    "reconciliation.failed": "Deterministic reconciliation run failed",
    "reconciliation.ai_queued": "Stage 4 Gemini AI disambiguation queued",
    "reconciliation.ai_dispatch_failed": "Stage 4 Gemini AI dispatch failed",
    "reconciliation.ai_completed": "Stage 4 Gemini AI disambiguation completed",
    "reconciliation.ai_retry_scheduled": "Stage 4 Gemini AI transient failure scheduled for retry",
    "match.auto_matched": "Deterministic automatic match created",
    "match.confirmed": "Match confirmed by reviewer",
    "match.rejected": "Match rejected by reviewer",
    "match.manual_created": "Manual match created",
    "match.superseded": "Competing open match proposal superseded",
    "match.ai_suggested": "Stage 4 Gemini AI match suggestion recorded",
    "match.ai_review_suggested": "Stage 4 Gemini AI low-confidence review suggestion recorded",
    "match.ai_conflict_downgraded": "Competing Stage 4 AI suggestion downgraded to review",
    "match.ai_skipped": "Stage 4 AI evaluation skipped (no eligible candidates)",
    "match.ai_rejected_output": "Stage 4 AI output rejected by backend validation",
    "match.ai_failed": "Stage 4 AI evaluation failed",
    "match.ai_advisory_recorded": "Stage 4 AI advisory notes attached",
    "match.ai_no_match": "Stage 4 AI abstained (no match selected)",
}


@dataclass(frozen=True)
class ActorAttribution:
    actor_user_id: uuid.UUID | None
    actor_type: ActorType
    actor_status: ActorStatus
    actor_email: str | None
    actor_display: str


@dataclass(frozen=True)
class AuditDateBounds:
    start_inclusive: datetime | None
    end_inclusive: datetime | None
    end_exclusive: datetime | None


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    if lowered in SENSITIVE_AUDIT_KEYS:
        return True
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def sanitize_audit_text(value: str | None, *, max_length: int = 500) -> str | None:
    if value is None:
        return None
    cleaned = str(value)
    cleaned = _BEARER_PATTERN.sub("Bearer [REDACTED]", cleaned)
    cleaned = _GEMINI_KEY_PATTERN.sub("[REDACTED_API_KEY]", cleaned)
    cleaned = _SK_KEY_PATTERN.sub("[REDACTED_KEY]", cleaned)
    cleaned = _DB_URI_CREDS_PATTERN.sub(r"\1://[REDACTED]@", cleaned)
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 3] + "..."
    return cleaned


def _sanitize_json_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "[TRUNCATED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str):
        return sanitize_audit_text(value, max_length=1000)
    if isinstance(value, list):
        return [_sanitize_json_value(item, depth=depth + 1) for item in value[:100]]
    if isinstance(value, tuple):
        return [_sanitize_json_value(item, depth=depth + 1) for item in value[:100]]
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            key_str = str(raw_key)
            if _is_sensitive_key(key_str):
                continue
            sanitized[key_str] = _sanitize_json_value(raw_val, depth=depth + 1)
        return sanitized
    return sanitize_audit_text(str(value), max_length=500)


def sanitize_audit_payload(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise TypeError("Audit payload must be a dictionary or None.")
    cleaned = _sanitize_json_value(payload, depth=0)
    assert isinstance(cleaned, dict)
    return cleaned


def infer_actor_type(actor_user_id: uuid.UUID | None, actor_type: str | None = None) -> ActorType:
    if actor_type in ("system", "user"):
        return actor_type  # type: ignore[return-value]
    return "system" if actor_user_id is None else "user"


def resolve_actor_attribution(
    *,
    actor_user_id: uuid.UUID | None,
    actor_type: str | None,
    actor_email: str | None,
) -> ActorAttribution:
    """Distinguish system/automated events, active user events, and deleted-user events."""
    normalized_type = infer_actor_type(actor_user_id, actor_type)

    if actor_user_id is not None:
        if actor_email:
            return ActorAttribution(
                actor_user_id=actor_user_id,
                actor_type="user",
                actor_status="user",
                actor_email=actor_email,
                actor_display=actor_email,
            )
        return ActorAttribution(
            actor_user_id=actor_user_id,
            actor_type="user",
            actor_status="deleted_user",
            actor_email=None,
            actor_display="Deleted user",
        )

    if normalized_type == "user":
        return ActorAttribution(
            actor_user_id=None,
            actor_type="user",
            actor_status="deleted_user",
            actor_email=None,
            actor_display="Deleted user",
        )

    return ActorAttribution(
        actor_user_id=None,
        actor_type="system",
        actor_status="system",
        actor_email=None,
        actor_display="System / Automated",
    )


def build_audit_summary(entity_type: str, action: str) -> str:
    """Return a concise non-sensitive human-readable event summary."""
    if action in ACTION_SUMMARY_LABELS:
        return ACTION_SUMMARY_LABELS[action]
    clean_entity = entity_type.replace("_", " ").strip()
    clean_action = action.replace(".", " · ").replace("_", " ").strip()
    return f"{clean_entity.capitalize()}: {clean_action}"


def role_allows_full_audit_diffs(role: str) -> bool:
    cleaned = role.strip().lower()
    if cleaned in FULL_AUDIT_DIFF_ROLES:
        return True
    if cleaned in BASIC_AUDIT_METADATA_ROLES:
        return False
    raise ValueError(f"Unsupported workspace role for audit visibility: {role!r}")


def format_audit_for_role(
    *,
    role: str,
    event_id: uuid.UUID,
    workspace_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    actor_type: str | None,
    actor_email: str | None,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    previous_value: dict[str, Any] | None,
    updated_value: dict[str, Any] | None,
    reason: str | None,
    created_at: datetime,
) -> dict[str, Any]:
    """Build role-scoped audit payload, strictly redacting diffs & sensitive text for viewers."""
    allow_diffs = role_allows_full_audit_diffs(role)
    attribution = resolve_actor_attribution(
        actor_user_id=actor_user_id,
        actor_type=actor_type,
        actor_email=actor_email,
    )

    if allow_diffs:
        safe_previous = sanitize_audit_payload(previous_value)
        safe_updated = sanitize_audit_payload(updated_value)
        safe_reason = sanitize_audit_text(reason, max_length=1000)
        redacted = False
    else:
        safe_previous = None
        safe_updated = None
        safe_reason = None
        redacted = True

    return {
        "id": event_id,
        "workspace_id": workspace_id,
        "actor_user_id": attribution.actor_user_id,
        "actor_type": attribution.actor_type,
        "actor_status": attribution.actor_status,
        "actor_email": attribution.actor_email,
        "actor_display": attribution.actor_display,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "action": action,
        "summary": build_audit_summary(entity_type, action),
        "previous_value": safe_previous,
        "updated_value": safe_updated,
        "reason": safe_reason,
        "payload_redacted": redacted,
        "created_at": created_at,
    }


def parse_audit_date_bound(raw_value: str | None, *, is_end: bool) -> tuple[datetime | None, bool]:
    """Parse ISO-8601 date (`YYYY-MM-DD`) or datetime string into timezone-aware UTC.

    Returns `(dt, is_exclusive_upper_bound)`.
    For date-only upper bounds, uses midnight of the next UTC day as an exclusive bound
    so all events on `date_to` are included.
    """
    if raw_value is None:
        return None, False
    cleaned = raw_value.strip()
    if not cleaned:
        return None, False

    if _ISO_DATE_ONLY_PATTERN.match(cleaned):
        parsed_date = date.fromisoformat(cleaned)
        start_dt = datetime(
            parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=timezone.utc
        )
        if is_end:
            return start_dt + timedelta(days=1), True
        return start_dt, False

    normalized_iso = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
    parsed_dt = datetime.fromisoformat(normalized_iso)
    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
    else:
        parsed_dt = parsed_dt.astimezone(timezone.utc)
    return parsed_dt, False


def parse_audit_date_range(
    date_from: str | None,
    date_to: str | None,
) -> AuditDateBounds:
    start_dt, _ = parse_audit_date_bound(date_from, is_end=False)
    end_dt, end_is_exclusive = parse_audit_date_bound(date_to, is_end=True)

    if start_dt is not None and end_dt is not None:
        if end_is_exclusive and start_dt >= end_dt:
            raise ValueError("date_from cannot be after date_to.")
        if not end_is_exclusive and start_dt > end_dt:
            raise ValueError("date_from cannot be after date_to.")

    if end_is_exclusive:
        return AuditDateBounds(start_inclusive=start_dt, end_inclusive=None, end_exclusive=end_dt)
    return AuditDateBounds(start_inclusive=start_dt, end_inclusive=end_dt, end_exclusive=None)
