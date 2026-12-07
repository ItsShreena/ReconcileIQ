from __future__ import annotations

import uuid
from dataclasses import dataclass

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import workspace_id_ctx
from app.core.security import decode_token
from app.core.token_revocation import is_token_jti_revoked
from app.db.base import get_db
from app.models.reconciliation import User, Workspace, WorkspaceMembership, WorkspaceRole

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class WorkspaceContext:
    user: User
    workspace: Workspace
    membership: WorkspaceMembership


def get_current_user_token_payload(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, object]:
    settings = get_settings()
    if not settings.is_auth_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication signing key is not configured.",
        )

    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization Bearer token.",
        )

    try:
        payload = decode_token(credentials.credentials, expected_type="access")
        uuid.UUID(str(payload["sub"]))
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
        ) from exc

    if is_token_jti_revoked(str(payload.get("jti") or "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token has been revoked.",
        )
    return payload


def get_current_user(
    payload: dict[str, object] = Depends(get_current_user_token_payload),
    db: Session = Depends(get_db),
) -> User:
    user_id = uuid.UUID(str(payload["sub"]))
    user = db.scalar(select(User).where(User.id == user_id, User.is_active.is_(True)))
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found or inactive.",
        )
    return user


def require_workspace_roles(*allowed_roles: WorkspaceRole):
    """Dependency enforcing workspace-level membership and RBAC authorization."""

    def _dependency(
        x_workspace_id: str | None = Header(default=None, alias="X-Workspace-ID"),
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> WorkspaceContext:
        if not x_workspace_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing X-Workspace-ID header.",
            )

        try:
            workspace_uuid = uuid.UUID(x_workspace_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid X-Workspace-ID UUID format.",
            ) from exc

        row = db.execute(
            select(WorkspaceMembership, Workspace)
            .join(Workspace, Workspace.id == WorkspaceMembership.workspace_id)
            .where(
                WorkspaceMembership.workspace_id == workspace_uuid,
                WorkspaceMembership.user_id == current_user.id,
            )
        ).first()

        if not row:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User does not belong to the requested workspace.",
            )

        membership, workspace = row
        if allowed_roles and membership.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient workspace role ({membership.role.value}).",
            )

        workspace_id_ctx.set(str(workspace.id))
        return WorkspaceContext(user=current_user, workspace=workspace, membership=membership)

    return _dependency
