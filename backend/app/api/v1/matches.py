from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require_workspace_roles
from app.db.base import get_db
from app.models.reconciliation import (
    BankLine,
    LedgerEntry,
    Match,
    MatchStage,
    MatchStatus,
    WorkspaceRole,
)
from app.schemas.reconciliation import (
    BankLineDTO,
    LedgerEntryDTO,
    ManualMatchRequest,
    MatchDecisionRequest,
    MatchRecordDTO,
)
from app.services.reconciliation_service import (
    confirm_match,
    create_manual_match,
    reject_match,
)

router = APIRouter(prefix="/matches", tags=["Matching"])


def _to_bank_dto(row: BankLine) -> BankLineDTO:
    return BankLineDTO(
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


def _to_ledger_dto(row: LedgerEntry) -> LedgerEntryDTO:
    return LedgerEntryDTO(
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


def _hydrate_match_dtos(
    db: Session,
    workspace_id: uuid.UUID,
    matches: list[Match],
) -> list[MatchRecordDTO]:
    if not matches:
        return []
    bank_ids = list({m.bank_line_id for m in matches})
    ledger_ids = list({m.ledger_entry_id for m in matches if m.ledger_entry_id is not None})

    banks = {
        b.id: b
        for b in db.scalars(
            select(BankLine).where(BankLine.workspace_id == workspace_id, BankLine.id.in_(bank_ids))
        ).all()
    }
    ledgers = (
        {
            ledger_entry.id: ledger_entry
            for ledger_entry in db.scalars(
                select(LedgerEntry).where(
                    LedgerEntry.workspace_id == workspace_id, LedgerEntry.id.in_(ledger_ids)
                )
            ).all()
        }
        if ledger_ids
        else {}
    )

    dtos: list[MatchRecordDTO] = []
    for m in matches:
        bank_obj = banks.get(m.bank_line_id)
        if not bank_obj:
            continue
        ledger_obj = ledgers.get(m.ledger_entry_id) if m.ledger_entry_id else None
        dtos.append(
            MatchRecordDTO(
                id=m.id,
                bank_line=_to_bank_dto(bank_obj),
                ledger_entry=_to_ledger_dto(ledger_obj) if ledger_obj else None,
                match_stage=m.match_stage.value,  # type: ignore[arg-type]
                status=m.status.value,  # type: ignore[arg-type]
                confidence_score=m.confidence_score,
                evidence=m.evidence or {},
                decision_reason=m.decision_reason,
                reviewed_at=m.reviewed_at,
                created_at=m.created_at,
            )
        )
    return dtos


@router.get("", response_model=list[MatchRecordDTO])
def list_matches(
    status_filter: MatchStatus | None = Query(default=None, alias="status"),
    stage: MatchStage | None = Query(default=None),
    min_confidence: Decimal | None = Query(default=None, ge=0, le=100),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> list[MatchRecordDTO]:
    stmt = select(Match).where(Match.workspace_id == ctx.workspace.id)

    if status_filter is not None:
        stmt = stmt.where(Match.status == status_filter)
    if stage is not None:
        stmt = stmt.where(Match.match_stage == stage)
    if min_confidence is not None:
        stmt = stmt.where(Match.confidence_score >= min_confidence)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        matching_bank_ids = select(BankLine.id).where(
            BankLine.workspace_id == ctx.workspace.id,
            or_(
                BankLine.description_raw.ilike(pattern),
                BankLine.reference_number.ilike(pattern),
                BankLine.external_tx_id.ilike(pattern),
            ),
        )
        matching_ledger_ids = select(LedgerEntry.id).where(
            LedgerEntry.workspace_id == ctx.workspace.id,
            or_(
                LedgerEntry.counterparty_name.ilike(pattern),
                LedgerEntry.invoice_reference.ilike(pattern),
                LedgerEntry.entry_identifier.ilike(pattern),
            ),
        )
        stmt = stmt.where(
            or_(
                Match.bank_line_id.in_(matching_bank_ids),
                Match.ledger_entry_id.in_(matching_ledger_ids),
            )
        )

    rows = db.scalars(
        stmt.order_by(Match.confidence_score.desc(), Match.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return _hydrate_match_dtos(db, ctx.workspace.id, list(rows))


@router.post("/manual", response_model=MatchRecordDTO, status_code=status.HTTP_201_CREATED)
def manual_match(
    payload: ManualMatchRequest,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT, WorkspaceRole.REVIEWER
        )
    ),
    db: Session = Depends(get_db),
) -> MatchRecordDTO:
    match = create_manual_match(
        db,
        workspace_id=ctx.workspace.id,
        user_id=ctx.user.id,
        bank_line_id=payload.bank_line_id,
        ledger_entry_id=payload.ledger_entry_id,
        reason=payload.reason,
    )
    return _hydrate_match_dtos(db, ctx.workspace.id, [match])[0]


@router.get("/{match_id}", response_model=MatchRecordDTO)
def get_match_detail(
    match_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> MatchRecordDTO:
    match = db.scalar(
        select(Match).where(Match.id == match_id, Match.workspace_id == ctx.workspace.id)
    )
    if not match:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.")
    return _hydrate_match_dtos(db, ctx.workspace.id, [match])[0]


@router.post("/{match_id}/confirm", response_model=MatchRecordDTO)
def confirm_match_endpoint(
    match_id: uuid.UUID,
    payload: MatchDecisionRequest | None = None,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT, WorkspaceRole.REVIEWER
        )
    ),
    db: Session = Depends(get_db),
) -> MatchRecordDTO:
    match = confirm_match(
        db,
        workspace_id=ctx.workspace.id,
        user_id=ctx.user.id,
        match_id=match_id,
        reason=payload.reason if payload else None,
    )
    return _hydrate_match_dtos(db, ctx.workspace.id, [match])[0]


@router.post("/{match_id}/reject", response_model=MatchRecordDTO)
def reject_match_endpoint(
    match_id: uuid.UUID,
    payload: MatchDecisionRequest | None = None,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT, WorkspaceRole.REVIEWER
        )
    ),
    db: Session = Depends(get_db),
) -> MatchRecordDTO:
    match = reject_match(
        db,
        workspace_id=ctx.workspace.id,
        user_id=ctx.user.id,
        match_id=match_id,
        reason=payload.reason if payload else None,
    )
    return _hydrate_match_dtos(db, ctx.workspace.id, [match])[0]
