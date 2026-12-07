from __future__ import annotations

import uuid

import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_current_user_token_payload
from app.core.config import get_settings
from app.core.rate_limit import rate_limit_by_ip
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.core.token_revocation import (
    extract_jti_and_exp,
    is_token_jti_revoked,
    revoke_token_jti,
)
from app.db.base import get_db
from app.models.reconciliation import (
    User,
    Workspace,
    WorkspaceMembership,
    WorkspaceRole,
)
from app.schemas.reconciliation import (
    LoginRequest,
    LogoutRequest,
    LogoutResponse,
    RefreshTokenRequest,
    RegisterRequest,
    TokenResponse,
    UserDTO,
    WorkspaceMembershipDTO,
)
from app.services.audit_service import record_audit_event

router = APIRouter(prefix="/auth", tags=["Auth"])

_auth_rate_limit = rate_limit_by_ip(scope="auth", limit_setting="RATE_LIMIT_AUTH_PER_MINUTE")


def _ensure_auth_configured() -> None:
    if not get_settings().is_auth_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="JWT_SECRET_KEY is not configured in this environment.",
        )


def _fetch_user_workspaces(db: Session, user_id: uuid.UUID) -> list[WorkspaceMembershipDTO]:
    rows = db.execute(
        select(WorkspaceMembership, Workspace)
        .join(Workspace, Workspace.id == WorkspaceMembership.workspace_id)
        .where(WorkspaceMembership.user_id == user_id)
        .order_by(Workspace.created_at.asc())
    ).all()
    return [
        WorkspaceMembershipDTO(
            workspace_id=ws.id,
            workspace_name=ws.name,
            business_name=ws.business_name,
            role=membership.role.value,  # type: ignore[arg-type]
        )
        for membership, ws in rows
    ]


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(_auth_rate_limit)],
)
def register_user(payload: RegisterRequest, db: Session = Depends(get_db)) -> TokenResponse:
    _ensure_auth_configured()

    normalized_email = payload.email.strip().lower()
    existing = db.scalar(select(User).where(User.email == normalized_email))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email address already exists.",
        )

    user = User(
        email=normalized_email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        is_active=True,
    )
    workspace = Workspace(
        name=payload.workspace_name.strip(),
        business_name=(payload.business_name or payload.workspace_name).strip(),
    )
    db.add(user)
    db.add(workspace)
    db.flush()

    membership = WorkspaceMembership(
        workspace_id=workspace.id,
        user_id=user.id,
        role=WorkspaceRole.OWNER,
    )
    db.add(membership)

    record_audit_event(
        db,
        workspace_id=workspace.id,
        actor_user_id=user.id,
        entity_type="workspace",
        entity_id=workspace.id,
        action="workspace.created",
        previous_value=None,
        updated_value={"name": workspace.name, "business_name": workspace.business_name},
        reason="Initial user registration and workspace provisioning.",
    )
    db.commit()
    db.refresh(user)
    db.refresh(workspace)

    return TokenResponse(
        access_token=create_access_token(user.id),
        refresh_token=create_refresh_token(user.id),
        user=UserDTO(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
        ),
        workspaces=[
            WorkspaceMembershipDTO(
                workspace_id=workspace.id,
                workspace_name=workspace.name,
                business_name=workspace.business_name,
                role="owner",
            )
        ],
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(_auth_rate_limit)],
)
def login_user(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    _ensure_auth_configured()

    normalized_email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is deactivated.",
        )

    workspaces = _fetch_user_workspaces(db, user.id)
    return TokenResponse(
        access_token=create_access_token(user.id),
        refresh_token=create_refresh_token(user.id),
        user=UserDTO(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
        ),
        workspaces=workspaces,
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    dependencies=[Depends(_auth_rate_limit)],
)
def refresh_tokens(payload: RefreshTokenRequest, db: Session = Depends(get_db)) -> TokenResponse:
    _ensure_auth_configured()
    try:
        decoded = decode_token(payload.refresh_token, expected_type="refresh")
        user_id = uuid.UUID(str(decoded["sub"]))
        jti, exp_ts = extract_jti_and_exp(decoded)
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token.",
        ) from exc

    if is_token_jti_revoked(jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked.",
        )

    user = db.scalar(select(User).where(User.id == user_id, User.is_active.is_(True)))
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive.",
        )

    # Rotate refresh token so replayed refresh tokens are rejected
    revoke_token_jti(jti, exp_ts)

    return TokenResponse(
        access_token=create_access_token(user.id),
        refresh_token=create_refresh_token(user.id),
        user=UserDTO(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
        ),
        workspaces=_fetch_user_workspaces(db, user.id),
    )


@router.post("/logout", response_model=LogoutResponse)
def logout_session(
    payload: LogoutRequest | None = None,
    token_payload: dict[str, object] = Depends(get_current_user_token_payload),
) -> LogoutResponse:
    revoked_count = 0
    access_jti, access_exp = extract_jti_and_exp(token_payload)
    revoke_token_jti(access_jti, access_exp)
    revoked_count += 1

    if payload and payload.refresh_token:
        try:
            decoded_refresh = decode_token(payload.refresh_token, expected_type="refresh")
            if str(decoded_refresh.get("sub")) == str(token_payload.get("sub")):
                ref_jti, ref_exp = extract_jti_and_exp(decoded_refresh)
                revoke_token_jti(ref_jti, ref_exp)
                revoked_count += 1
        except (jwt.PyJWTError, ValueError, KeyError):
            # Ignore expired/malformed optional refresh token on logout while still revoking access token
            pass

    return LogoutResponse(status="logged_out", revoked_tokens=revoked_count)


@router.get("/me", response_model=dict)
def get_me(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {
        "user": UserDTO(
            id=current_user.id,
            email=current_user.email,
            full_name=current_user.full_name,
            is_active=current_user.is_active,
        ),
        "workspaces": _fetch_user_workspaces(db, current_user.id),
    }
