from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require_workspace_roles
from app.db.base import get_db
from app.models.reconciliation import (
    BankLine,
    BankLineStatus,
    LedgerEntry,
    LedgerPaymentStatus,
    TransactionDirection,
    WorkspaceRole,
)
from app.schemas.reconciliation import (
    BankLineDTO,
    LedgerEntryDTO,
    WorkspaceSettingsDTO,
    WorkspaceSettingsUpdateRequest,
)
from app.services.audit_service import record_audit_event

router = APIRouter(tags=["Workspace Records"])


@router.get("/transactions", response_model=list[BankLineDTO])
def list_bank_transactions(
    status_filter: BankLineStatus | None = Query(default=None, alias="status"),
    direction: TransactionDirection | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> list[BankLineDTO]:
    stmt = select(BankLine).where(BankLine.workspace_id == ctx.workspace.id)

    if status_filter is not None:
        stmt = stmt.where(BankLine.reconciliation_status == status_filter)
    if direction is not None:
        stmt = stmt.where(BankLine.direction == direction)
    if date_from is not None:
        stmt = stmt.where(BankLine.tx_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(BankLine.tx_date <= date_to)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                BankLine.description_raw.ilike(pattern),
                BankLine.reference_number.ilike(pattern),
                BankLine.external_tx_id.ilike(pattern),
            )
        )

    rows = db.scalars(
        stmt.order_by(BankLine.tx_date.desc(), BankLine.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return [
        BankLineDTO(
            id=row.id,
            statement_id=row.statement_id,
            account_identifier=row.account_identifier,
            external_tx_id=row.external_tx_id,
            tx_date=row.tx_date,
            description_raw=row.description_raw,
            description_normalized=row.description_normalized,
            amount=row.amount,
            raw_amount_str=row.raw_amount_str,
            direction=row.direction.value,  # type: ignore[arg-type]
            raw_direction_str=row.raw_direction_str,
            reference_number=row.reference_number,
            source_row_number=row.source_row_number,
            occurrence_index=row.occurrence_index,
            reconciliation_status=row.reconciliation_status.value,  # type: ignore[arg-type]
        )
        for row in rows
    ]


@router.get("/ledger", response_model=list[LedgerEntryDTO])
def list_ledger_entries(
    payment_status: LedgerPaymentStatus | None = Query(default=None),
    is_reconciled: bool | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> list[LedgerEntryDTO]:
    stmt = select(LedgerEntry).where(LedgerEntry.workspace_id == ctx.workspace.id)

    if payment_status is not None:
        stmt = stmt.where(LedgerEntry.payment_status == payment_status)
    if is_reconciled is not None:
        stmt = stmt.where(LedgerEntry.is_reconciled.is_(is_reconciled))
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                LedgerEntry.entry_identifier.ilike(pattern),
                LedgerEntry.invoice_reference.ilike(pattern),
                LedgerEntry.counterparty_name.ilike(pattern),
            )
        )

    rows = db.scalars(
        stmt.order_by(LedgerEntry.tx_date.desc(), LedgerEntry.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return [
        LedgerEntryDTO(
            id=row.id,
            statement_id=row.statement_id,
            account_identifier=row.account_identifier,
            entry_identifier=row.entry_identifier,
            invoice_reference=row.invoice_reference,
            counterparty_name=row.counterparty_name,
            tx_date=row.tx_date,
            amount=row.amount,
            raw_amount_str=row.raw_amount_str,
            direction=row.direction.value,  # type: ignore[arg-type]
            raw_direction_str=row.raw_direction_str,
            payment_status=row.payment_status.value,  # type: ignore[arg-type]
            source_row_number=row.source_row_number,
            occurrence_index=row.occurrence_index,
            is_reconciled=row.is_reconciled,
        )
        for row in rows
    ]


@router.get("/settings", response_model=WorkspaceSettingsDTO)
def get_workspace_settings(
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
) -> WorkspaceSettingsDTO:
    ws = ctx.workspace
    return WorkspaceSettingsDTO(
        workspace_id=ws.id,
        name=ws.name,
        business_name=ws.business_name,
        base_currency=ws.base_currency,
        date_format=ws.date_format,
        date_window_days=ws.date_window_days,
        fuzzy_threshold=ws.fuzzy_threshold,
        auto_match_threshold=ws.auto_match_threshold,
        ambiguity_gap_threshold=ws.ambiguity_gap_threshold,
        ai_suggested_threshold=ws.ai_suggested_threshold,
        ai_review_threshold=ws.ai_review_threshold,
        require_2fa_for_confirm=ws.require_2fa_for_confirm,
    )


@router.put("/settings", response_model=WorkspaceSettingsDTO)
def update_workspace_settings(
    payload: WorkspaceSettingsUpdateRequest,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT)
    ),
    db: Session = Depends(get_db),
) -> WorkspaceSettingsDTO:
    if payload.fuzzy_threshold > payload.auto_match_threshold:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="fuzzy_threshold cannot exceed auto_match_threshold.",
        )
    if payload.ai_review_threshold > payload.ai_suggested_threshold:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="ai_review_threshold cannot exceed ai_suggested_threshold.",
        )

    ws = ctx.workspace
    previous = {
        "name": ws.name,
        "business_name": ws.business_name,
        "base_currency": ws.base_currency,
        "date_format": ws.date_format,
        "date_window_days": ws.date_window_days,
        "fuzzy_threshold": str(ws.fuzzy_threshold),
        "auto_match_threshold": str(ws.auto_match_threshold),
        "ambiguity_gap_threshold": str(ws.ambiguity_gap_threshold),
        "ai_suggested_threshold": str(ws.ai_suggested_threshold),
        "ai_review_threshold": str(ws.ai_review_threshold),
        "require_2fa_for_confirm": ws.require_2fa_for_confirm,
    }

    ws.name = payload.name.strip()
    ws.business_name = payload.business_name.strip()
    ws.base_currency = payload.base_currency.upper()
    ws.date_format = payload.date_format
    ws.date_window_days = payload.date_window_days
    ws.fuzzy_threshold = payload.fuzzy_threshold
    ws.auto_match_threshold = payload.auto_match_threshold
    ws.ambiguity_gap_threshold = payload.ambiguity_gap_threshold
    ws.ai_suggested_threshold = payload.ai_suggested_threshold
    ws.ai_review_threshold = payload.ai_review_threshold
    if payload.require_2fa_for_confirm is not None:
        ws.require_2fa_for_confirm = payload.require_2fa_for_confirm

    updated = {
        "name": ws.name,
        "business_name": ws.business_name,
        "base_currency": ws.base_currency,
        "date_format": ws.date_format,
        "date_window_days": ws.date_window_days,
        "fuzzy_threshold": str(ws.fuzzy_threshold),
        "auto_match_threshold": str(ws.auto_match_threshold),
        "ambiguity_gap_threshold": str(ws.ambiguity_gap_threshold),
        "ai_suggested_threshold": str(ws.ai_suggested_threshold),
        "ai_review_threshold": str(ws.ai_review_threshold),
        "require_2fa_for_confirm": ws.require_2fa_for_confirm,
    }

    record_audit_event(
        db,
        workspace_id=ws.id,
        actor_user_id=ctx.user.id,
        entity_type="workspace",
        entity_id=ws.id,
        action="workspace.settings_updated",
        previous_value=previous,
        updated_value=updated,
        reason="Workspace preferences updated via settings API.",
    )
    db.commit()
    db.refresh(ws)

    return WorkspaceSettingsDTO(
        workspace_id=ws.id,
        name=ws.name,
        business_name=ws.business_name,
        base_currency=ws.base_currency,
        date_format=ws.date_format,
        date_window_days=ws.date_window_days,
        fuzzy_threshold=ws.fuzzy_threshold,
        auto_match_threshold=ws.auto_match_threshold,
        ambiguity_gap_threshold=ws.ambiguity_gap_threshold,
        ai_suggested_threshold=ws.ai_suggested_threshold,
        ai_review_threshold=ws.ai_review_threshold,
        require_2fa_for_confirm=ws.require_2fa_for_confirm,
    )
