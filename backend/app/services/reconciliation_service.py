from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.metrics import record_matching_decision, record_reconciliation_run
from app.models.reconciliation import (
    BankLine,
    BankLineStatus,
    ImportStatus,
    LedgerEntry,
    LedgerPaymentStatus,
    Match,
    MatchStage,
    MatchStatus,
    ReconciliationRun,
    Workspace,
)
from app.services.audit_service import record_audit_event
from app.services.currency_policy import resolve_record_currency
from app.services.decision_policy import (
    DecisionReasonRequiredError,
    validate_decision_reason_policy,
)
from app.services.matching_engine import (
    BankCandidateInput,
    LedgerCandidateInput,
    MatchingConfig,
    run_deterministic_matching,
)
from app.services.reconciliation_safety import (
    apply_reconciliation_payment_state,
    find_unseen_competing_bank_ids,
    plan_bank_lock_ids,
    restore_payment_state_on_rejection,
)


def create_pending_reconciliation_run(
    db: Session,
    *,
    workspace: Workspace,
    user_id: uuid.UUID,
    idempotency_key: str | None = None,
) -> tuple[ReconciliationRun, bool]:
    """Create a pending ReconciliationRun or return existing idempotent run.

    Returns `(run, created_new)`.
    """
    clean_key = idempotency_key.strip()[:128] if idempotency_key and idempotency_key.strip() else None
    if clean_key:
        existing = db.scalar(
            select(ReconciliationRun).where(
                ReconciliationRun.workspace_id == workspace.id,
                ReconciliationRun.idempotency_key == clean_key,
            )
        )
        if existing:
            return existing, False

    active = db.scalar(
        select(ReconciliationRun).where(
            ReconciliationRun.workspace_id == workspace.id,
            ReconciliationRun.status.in_([ImportStatus.PENDING, ImportStatus.PROCESSING]),
        )
    )
    if active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A reconciliation run ({active.id}) is already active for this workspace.",
        )

    config_snapshot = {
        "date_window_days": workspace.date_window_days,
        "fuzzy_threshold": str(workspace.fuzzy_threshold),
        "auto_match_threshold": str(workspace.auto_match_threshold),
        "ambiguity_gap_threshold": str(workspace.ambiguity_gap_threshold),
        "stages_enabled": ["stage_1_exact", "stage_2_amount_date", "stage_3_fuzzy"],
    }

    run = ReconciliationRun(
        workspace_id=workspace.id,
        triggered_by=user_id,
        idempotency_key=clean_key,
        status=ImportStatus.PENDING,
        config_snapshot=config_snapshot,
    )
    try:
        db.add(run)
        db.flush()
        record_audit_event(
            db,
            workspace_id=workspace.id,
            actor_user_id=user_id,
            entity_type="reconciliation_run",
            entity_id=run.id,
            action="reconciliation.queued",
            previous_value=None,
            updated_value={"status": run.status.value, "config": config_snapshot},
            reason="Deterministic Stages 1-3 reconciliation run queued.",
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if clean_key:
            existing = db.scalar(
                select(ReconciliationRun).where(
                    ReconciliationRun.workspace_id == workspace.id,
                    ReconciliationRun.idempotency_key == clean_key,
                )
            )
            if existing:
                return existing, False
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Concurrent reconciliation run already exists for this workspace.",
        ) from exc

    db.refresh(run)
    return run, True


def execute_reconciliation_run(db: Session, run_id: uuid.UUID) -> ReconciliationRun:
    """Execute deterministic Stages 1-3 reconciliation inside a row-locked transaction.

    Idempotent: if the run is already COMPLETED, returns immediately without mutating state.
    """
    run = db.scalar(
        select(ReconciliationRun).where(ReconciliationRun.id == run_id).with_for_update()
    )
    if not run:
        raise RuntimeError(f"ReconciliationRun {run_id} does not exist.")

    if run.status == ImportStatus.COMPLETED:
        return run

    workspace = db.scalar(select(Workspace).where(Workspace.id == run.workspace_id))
    if not workspace:
        raise RuntimeError(f"Workspace {run.workspace_id} not found.")

    run.status = ImportStatus.PROCESSING
    run.error_message = None
    db.flush()
    started = time.perf_counter()

    try:
        # Exclude any bank_line or ledger_entry already bound to an active match.
        active_bank_ids = set(
            db.scalars(
                select(Match.bank_line_id).where(
                    Match.workspace_id == workspace.id,
                    Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
                )
            ).all()
        )
        active_ledger_ids = set(
            db.scalars(
                select(Match.ledger_entry_id).where(
                    Match.workspace_id == workspace.id,
                    Match.ledger_entry_id.is_not(None),
                    Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
                )
            ).all()
        )

        # Lock eligible BankLine and LedgerEntry rows in deterministic UUID order to avoid deadlocks.
        bank_rows = [
            b
            for b in db.scalars(
                select(BankLine)
                .where(
                    BankLine.workspace_id == workspace.id,
                    BankLine.reconciliation_status.in_(
                        [
                            BankLineStatus.UNMATCHED,
                            BankLineStatus.NEEDS_REVIEW,
                            BankLineStatus.AI_SUGGESTED,
                        ]
                    ),
                )
                .order_by(BankLine.id.asc())
                .with_for_update()
            ).all()
            if b.id not in active_bank_ids
        ]

        ledger_rows = [
            ledger_row
            for ledger_row in db.scalars(
                select(LedgerEntry)
                .where(
                    LedgerEntry.workspace_id == workspace.id,
                    LedgerEntry.is_reconciled.is_(False),
                )
                .order_by(LedgerEntry.id.asc())
                .with_for_update()
            ).all()
            if ledger_row.id not in active_ledger_ids
        ]

        rejected_pairs = {
            (str(b_id), str(l_id))
            for b_id, l_id in db.execute(
                select(Match.bank_line_id, Match.ledger_entry_id).where(
                    Match.workspace_id == workspace.id,
                    Match.status == MatchStatus.REJECTED,
                    Match.ledger_entry_id.is_not(None),
                )
            ).all()
        }

        bank_by_id = {str(b.id): b for b in bank_rows}
        ledger_by_id = {str(ledger_row.id): ledger_row for ledger_row in ledger_rows}

        stale_match_ids: list[uuid.UUID] = []
        if bank_rows:
            stale_match_ids = list(
                db.scalars(
                    select(Match.id)
                    .where(
                        Match.workspace_id == workspace.id,
                        Match.bank_line_id.in_([b.id for b in bank_rows]),
                        Match.status.in_(
                            [
                                MatchStatus.NEEDS_REVIEW,
                                MatchStatus.AI_SUGGESTED,
                                MatchStatus.UNMATCHED,
                            ]
                        ),
                    )
                    .order_by(Match.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).all()
            )
            if stale_match_ids:
                db.execute(delete(Match).where(Match.id.in_(stale_match_ids)))
            db.flush()

        cfg = MatchingConfig(
            date_window_days=workspace.date_window_days,
            fuzzy_threshold=workspace.fuzzy_threshold,
            auto_match_threshold=workspace.auto_match_threshold,
            ambiguity_gap_threshold=workspace.ambiguity_gap_threshold,
        )

        engine_result = run_deterministic_matching(
            [
                BankCandidateInput(
                    id=str(b.id),
                    account_identifier=b.account_identifier,
                    external_tx_id=b.external_tx_id,
                    tx_date=b.tx_date,
                    description_raw=b.description_raw,
                    description_normalized=b.description_normalized,
                    amount=b.amount,
                    direction=b.direction.value,  # type: ignore[arg-type]
                    reference_number=b.reference_number,
                    currency=resolve_record_currency(b.source_row, workspace.base_currency),
                )
                for b in bank_rows
            ],
            [
                LedgerCandidateInput(
                    id=str(ledger_row.id),
                    account_identifier=ledger_row.account_identifier,
                    entry_identifier=ledger_row.entry_identifier,
                    invoice_reference=ledger_row.invoice_reference,
                    counterparty_name=ledger_row.counterparty_name,
                    counterparty_normalized=ledger_row.counterparty_normalized,
                    tx_date=ledger_row.tx_date,
                    amount=ledger_row.amount,
                    direction=ledger_row.direction.value,  # type: ignore[arg-type]
                    payment_status=ledger_row.payment_status.value,
                    currency=resolve_record_currency(ledger_row.source_row, workspace.base_currency),
                )
                for ledger_row in ledger_rows
            ],
            config=cfg,
            rejected_pairs=rejected_pairs,
        )

        for decision in engine_result.decisions:
            bank_obj = bank_by_id[decision.bank_line_id]
            ledger_obj = (
                ledger_by_id[decision.ledger_entry_id] if decision.ledger_entry_id else None
            )

            status_enum = MatchStatus(decision.status)
            evidence_payload = dict(decision.evidence or {})
            prev_bank_status = bank_obj.reconciliation_status.value
            prev_ledger_payment = ledger_obj.payment_status.value if ledger_obj else None

            if status_enum == MatchStatus.AUTO_MATCHED:
                bank_obj.reconciliation_status = BankLineStatus.AUTO_MATCHED
                if ledger_obj:
                    payment_transition = apply_reconciliation_payment_state(
                        existing_evidence=evidence_payload,
                        current_ledger_payment_status=ledger_obj.payment_status.value,
                        bank_amount=bank_obj.amount,
                        ledger_amount=ledger_obj.amount,
                        bank_direction=bank_obj.direction.value,
                        ledger_direction=ledger_obj.direction.value,
                        match_already_active=False,
                    )
                    evidence_payload = payment_transition.updated_evidence
                    ledger_obj.is_reconciled = True
                    ledger_obj.payment_status = LedgerPaymentStatus(
                        payment_transition.target_payment_status
                    )
            elif status_enum == MatchStatus.NEEDS_REVIEW:
                bank_obj.reconciliation_status = BankLineStatus.NEEDS_REVIEW
            else:
                bank_obj.reconciliation_status = BankLineStatus.UNMATCHED

            new_match = Match(
                id=uuid.uuid4(),
                workspace_id=workspace.id,
                run_id=run.id,
                bank_line_id=bank_obj.id,
                ledger_entry_id=ledger_obj.id if ledger_obj else None,
                match_stage=MatchStage(decision.match_stage),
                status=status_enum,
                confidence_score=decision.confidence_score,
                evidence=evidence_payload,
            )
            db.add(new_match)

            if status_enum == MatchStatus.AUTO_MATCHED:
                record_audit_event(
                    db,
                    workspace_id=workspace.id,
                    actor_user_id=None,
                    entity_type="match",
                    entity_id=new_match.id,
                    action="match.auto_matched",
                    previous_value={
                        "bank_status": prev_bank_status,
                        "payment_status": prev_ledger_payment,
                    },
                    updated_value={
                        "status": MatchStatus.AUTO_MATCHED.value,
                        "match_stage": decision.match_stage,
                        "confidence_score": str(decision.confidence_score),
                        "bank_line_id": str(bank_obj.id),
                        "ledger_entry_id": str(ledger_obj.id) if ledger_obj else None,
                        "payment_status": ledger_obj.payment_status.value if ledger_obj else None,
                        "run_id": str(run.id),
                    },
                    reason=f"Deterministic {decision.match_stage} automatic match.",
                )

        run.total_processed = engine_result.total_processed
        run.auto_matched_count = engine_result.auto_matched_count
        run.review_count = engine_result.review_count
        run.unmatched_count = engine_result.unmatched_count
        run.ai_invoked_count = 0
        run.duration_ms = engine_result.duration_ms
        run.status = ImportStatus.COMPLETED
        run.completed_at = datetime.now(timezone.utc)

        record_audit_event(
            db,
            workspace_id=workspace.id,
            actor_user_id=run.triggered_by,
            entity_type="reconciliation_run",
            entity_id=run.id,
            action="reconciliation.completed",
            previous_value={"status": "processing"},
            updated_value={
                "status": "completed",
                "total_processed": run.total_processed,
                "auto_matched_count": run.auto_matched_count,
                "review_count": run.review_count,
                "unmatched_count": run.unmatched_count,
                "stale_open_proposals_cleared": len(stale_match_ids),
                "duration_ms": run.duration_ms,
                "fuzzy_backend": engine_result.fuzzy_backend,
            },
            reason="Deterministic Stages 1-3 reconciliation completed.",
        )
        db.commit()
        record_reconciliation_run(
            stage_group="deterministic",
            status="completed",
            duration_seconds=time.perf_counter() - started,
        )
        for decision in engine_result.decisions:
            record_matching_decision(
                match_stage=decision.match_stage,
                outcome=decision.status,
            )
    except Exception as exc:
        db.rollback()
        failed_run = db.scalar(
            select(ReconciliationRun).where(ReconciliationRun.id == run_id).with_for_update()
        )
        if failed_run and failed_run.status != ImportStatus.COMPLETED:
            failed_run.status = ImportStatus.FAILED
            failed_run.error_message = str(exc)[:1000]
            failed_run.completed_at = datetime.now(timezone.utc)
            record_audit_event(
                db,
                workspace_id=failed_run.workspace_id,
                actor_user_id=failed_run.triggered_by,
                entity_type="reconciliation_run",
                entity_id=failed_run.id,
                action="reconciliation.failed",
                previous_value={"status": "processing"},
                updated_value={"status": "failed", "error": failed_run.error_message},
                reason="Reconciliation execution failed and rolled back cleanly.",
            )
            db.commit()
        record_reconciliation_run(
            stage_group="deterministic",
            status="failed",
            duration_seconds=time.perf_counter() - started,
        )
        raise

    db.refresh(run)
    return run


def confirm_match(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    match_id: uuid.UUID,
    reason: str | None = None,
) -> Match:
    """Confirm a suggested match using strict global lock ordering and 1-to-1 constraints.

    Lock hierarchy matches execute_reconciliation_run():
    BankLine (id ASC) -> LedgerEntry (id ASC) -> Match (id ASC).
    """
    for attempt in range(2):
        initial = db.scalar(
            select(Match).where(Match.id == match_id, Match.workspace_id == workspace_id)
        )
        if not initial:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.")
        if not initial.ledger_entry_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Unmatched records without a ledger candidate cannot be confirmed directly.",
            )

        discovered_competing_bank_ids = list(
            db.scalars(
                select(Match.bank_line_id).where(
                    Match.workspace_id == workspace_id,
                    Match.id != match_id,
                    Match.ledger_entry_id == initial.ledger_entry_id,
                    Match.status.in_(
                        [
                            MatchStatus.NEEDS_REVIEW,
                            MatchStatus.AI_SUGGESTED,
                            MatchStatus.UNMATCHED,
                        ]
                    ),
                )
            ).all()
        )
        bank_ids_to_lock = plan_bank_lock_ids(
            initial.bank_line_id, discovered_competing_bank_ids
        )

        locked_banks = {
            b.id: b
            for b in db.scalars(
                select(BankLine)
                .where(
                    BankLine.workspace_id == workspace_id,
                    BankLine.id.in_(bank_ids_to_lock),
                )
                .order_by(BankLine.id.asc())
                .with_for_update()
            ).all()
        }
        ledger = db.scalar(
            select(LedgerEntry)
            .where(
                LedgerEntry.id == initial.ledger_entry_id,
                LedgerEntry.workspace_id == workspace_id,
            )
            .order_by(LedgerEntry.id.asc())
            .with_for_update()
        )
        bank = locked_banks.get(initial.bank_line_id)
        if not bank or not ledger:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Referenced bank transaction or ledger entry not found.",
            )

        related_matches = list(
            db.scalars(
                select(Match)
                .where(
                    Match.workspace_id == workspace_id,
                    (Match.id == match_id)
                    | (Match.bank_line_id == bank.id)
                    | (Match.ledger_entry_id == ledger.id),
                )
                .order_by(Match.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            ).all()
        )

        match = next((m for m in related_matches if m.id == match_id), None)
        if not match:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match proposal was superseded by a concurrent confirmation.",
            )

        if match.bank_line_id != bank.id or match.ledger_entry_id != ledger.id:
            db.rollback()
            if attempt == 0:
                continue
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match proposal changed concurrently; please retry.",
            )

        if match.status == MatchStatus.CONFIRMED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match is already confirmed.",
            )
        if match.status == MatchStatus.REJECTED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot confirm a previously rejected match; create a manual match instead.",
            )

        competing_active = next(
            (
                m
                for m in related_matches
                if m.id != match.id and m.status in (MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED)
            ),
            None,
        )
        if competing_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Bank line or ledger entry is already bound to another active match.",
            )

        competing_open_matches = [
            m
            for m in related_matches
            if m.id != match.id
            and m.status in (MatchStatus.NEEDS_REVIEW, MatchStatus.AI_SUGGESTED, MatchStatus.UNMATCHED)
        ]
        unseen_competing = find_unseen_competing_bank_ids(
            set(locked_banks.keys()),
            bank.id,
            [m.bank_line_id for m in competing_open_matches],
        )
        if unseen_competing:
            db.rollback()
            if attempt == 0:
                continue
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Competing match proposals changed concurrently; please retry.",
            )

        workspace_policy = db.scalar(
            select(Workspace.require_2fa_for_confirm).where(Workspace.id == workspace_id)
        )
        require_decision_reason = True if workspace_policy is None else bool(workspace_policy)
        try:
            validated_reason = validate_decision_reason_policy(
                require_decision_reason=require_decision_reason,
                match_stage=match.match_stage.value,
                match_status=match.status.value,
                reason=reason,
                action="confirm",
            )
        except DecisionReasonRequiredError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        prev_status = match.status.value
        prev_payment_status = ledger.payment_status.value
        payment_transition = apply_reconciliation_payment_state(
            existing_evidence=match.evidence,
            current_ledger_payment_status=prev_payment_status,
            bank_amount=bank.amount,
            ledger_amount=ledger.amount,
            bank_direction=bank.direction.value,
            ledger_direction=ledger.direction.value,
            match_already_active=(prev_status in (MatchStatus.AUTO_MATCHED.value, MatchStatus.CONFIRMED.value)),
        )

        try:
            match.status = MatchStatus.CONFIRMED
            match.reviewed_by = user_id
            match.reviewed_at = datetime.now(timezone.utc)
            match.decision_reason = validated_reason
            match.evidence = payment_transition.updated_evidence

            bank.reconciliation_status = BankLineStatus.CONFIRMED
            ledger.is_reconciled = True
            ledger.payment_status = LedgerPaymentStatus(payment_transition.target_payment_status)

            # Delete stale open proposals referencing claimed records and release already-locked competing bank lines.
            superseded_match_ids: list[str] = []
            released_bank_line_ids: list[str] = []
            for open_m in competing_open_matches:
                superseded_match_ids.append(str(open_m.id))
                if open_m.bank_line_id != bank.id:
                    competing_bank = locked_banks.get(open_m.bank_line_id)
                    if competing_bank and competing_bank.reconciliation_status in (
                        BankLineStatus.NEEDS_REVIEW,
                        BankLineStatus.AI_SUGGESTED,
                 ):
                        competing_bank.reconciliation_status = BankLineStatus.UNMATCHED
                        released_bank_line_ids.append(str(competing_bank.id))
                if open_m.status in (MatchStatus.NEEDS_REVIEW, MatchStatus.AI_SUGGESTED) or open_m.ledger_entry_id is not None:
                    record_audit_event(
                        db,
                        workspace_id=workspace_id,
                        actor_user_id=user_id,
                        entity_type="match",
                        entity_id=open_m.id,
                        action="match.superseded",
                        previous_value={
                            "status": open_m.status.value,
                            "bank_line_id": str(open_m.bank_line_id),
                            "ledger_entry_id": str(open_m.ledger_entry_id) if open_m.ledger_entry_id else None,
                        },
                        updated_value={
                            "status": "superseded_deleted",
                            "superseded_by_match_id": str(match.id),
                        },
                        reason="Open match proposal superseded upon confirmation of competing match.",
                    )
                db.delete(open_m)
            if competing_open_matches:
                db.flush()

            record_audit_event(
                db,
                workspace_id=workspace_id,
                actor_user_id=user_id,
                entity_type="match",
                entity_id=match.id,
                action="match.confirmed",
                previous_value={
                    "status": prev_status,
                    "payment_status": prev_payment_status,
                },
                updated_value={
                    "status": MatchStatus.CONFIRMED.value,
                    "bank_line_id": str(bank.id),
                    "ledger_entry_id": str(ledger.id),
                    "payment_status": ledger.payment_status.value,
                    "previous_ledger_payment_status": payment_transition.previous_payment_status,
                    "superseded_match_ids": superseded_match_ids,
                    "released_bank_line_ids": released_bank_line_ids,
                },
                reason=match.decision_reason or "Human match confirmation.",
            )
            db.commit()
            record_matching_decision(
                match_stage=match.match_stage.value,
                outcome="confirmed",
            )
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Concurrent confirmation conflict: record is already matched.",
            ) from exc

        db.refresh(match)
        return match

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Concurrent match confirmation conflict; please retry.",
    )


def reject_match(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    match_id: uuid.UUID,
    reason: str | None = None,
) -> Match:
    """Reject a proposed or active match using BankLine (ASC) -> LedgerEntry (ASC) -> Match (ASC)."""
    for attempt in range(2):
        initial = db.scalar(
            select(Match).where(Match.id == match_id, Match.workspace_id == workspace_id)
        )
        if not initial:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.")
        if not initial.ledger_entry_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Unmatched records without a ledger candidate cannot be rejected.",
            )
        initial_status = initial.status

        bank = db.scalar(
            select(BankLine)
            .where(BankLine.id == initial.bank_line_id, BankLine.workspace_id == workspace_id)
            .order_by(BankLine.id.asc())
            .with_for_update()
        )
        ledger = db.scalar(
            select(LedgerEntry)
            .where(
                LedgerEntry.id == initial.ledger_entry_id,
                LedgerEntry.workspace_id == workspace_id,
            )
            .order_by(LedgerEntry.id.asc())
            .with_for_update()
        )
        if not bank or not ledger:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Referenced bank transaction or ledger entry not found.",
            )

        match = db.scalar(
            select(Match)
            .where(Match.id == match_id, Match.workspace_id == workspace_id)
            .order_by(Match.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not match:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match was removed by a concurrent action.",
            )
        if match.bank_line_id != bank.id or match.ledger_entry_id != ledger.id:
            db.rollback()
            if attempt == 0:
                continue
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match references changed concurrently; please retry.",
            )
        if match.status == MatchStatus.REJECTED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match has already been rejected.",
            )
        if (
            initial_status != MatchStatus.CONFIRMED
            and match.status == MatchStatus.CONFIRMED
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Match was confirmed by a concurrent action.",
            )

        workspace_policy = db.scalar(
            select(Workspace.require_2fa_for_confirm).where(Workspace.id == workspace_id)
        )
        require_decision_reason = True if workspace_policy is None else bool(workspace_policy)
        try:
            validated_reason = validate_decision_reason_policy(
                require_decision_reason=require_decision_reason,
                match_stage=match.match_stage.value,
                match_status=match.status.value,
                reason=reason,
                action="reject",
            )
        except DecisionReasonRequiredError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        prev_status = match.status.value
        prev_payment_status = ledger.payment_status.value
        restore_res = restore_payment_state_on_rejection(
            existing_evidence=match.evidence,
            current_ledger_payment_status=prev_payment_status,
            previous_match_status=prev_status,
        )

        match.status = MatchStatus.REJECTED
        match.reviewed_by = user_id
        match.reviewed_at = datetime.now(timezone.utc)
        match.decision_reason = validated_reason
        match.evidence = restore_res.updated_evidence

        # Free bank line & ledger entry so valid alternatives can be matched on re-run or manually.
        bank.reconciliation_status = BankLineStatus.UNMATCHED
        if restore_res.release_ledger:
            ledger.is_reconciled = False
            ledger.payment_status = LedgerPaymentStatus(restore_res.restored_payment_status)

        record_audit_event(
            db,
            workspace_id=workspace_id,
            actor_user_id=user_id,
            entity_type="match",
            entity_id=match.id,
            action="match.rejected",
            previous_value={
                "status": prev_status,
                "payment_status": prev_payment_status,
            },
            updated_value={
                "status": MatchStatus.REJECTED.value,
                "bank_line_id": str(bank.id),
                "ledger_entry_id": str(ledger.id),
                "payment_status": ledger.payment_status.value,
                "payment_status_fallback_preserved": restore_res.fallback_used,
            },
            reason=match.decision_reason or "Candidate rejected by reviewer.",
        )
        db.commit()
        record_matching_decision(
            match_stage=match.match_stage.value,
            outcome="rejected",
        )
        db.refresh(match)
        return match

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Concurrent match rejection conflict; please retry.",
    )


def create_manual_match(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    bank_line_id: uuid.UUID,
    ledger_entry_id: uuid.UUID,
    reason: str,
) -> Match:
    """Manually link a BankLine and LedgerEntry 1-to-1 with strict global lock ordering.

    Lock hierarchy:
    BankLine (ascending ID, including competing bank lines) -> LedgerEntry (ASC) -> Match (ASC).
    """
    for attempt in range(2):
        discovered_competing_bank_ids = list(
            db.scalars(
                select(Match.bank_line_id).where(
                    Match.workspace_id == workspace_id,
                    Match.ledger_entry_id == ledger_entry_id,
                    Match.status.in_(
                        [
                            MatchStatus.NEEDS_REVIEW,
                            MatchStatus.AI_SUGGESTED,
                            MatchStatus.UNMATCHED,
                        ]
                    ),
                )
            ).all()
        )
        bank_ids_to_lock = plan_bank_lock_ids(bank_line_id, discovered_competing_bank_ids)

        locked_banks = {
            b.id: b
            for b in db.scalars(
                select(BankLine)
                .where(
                    BankLine.workspace_id == workspace_id,
                    BankLine.id.in_(bank_ids_to_lock),
                )
                .order_by(BankLine.id.asc())
                .with_for_update()
            ).all()
        }
        ledger = db.scalar(
            select(LedgerEntry)
            .where(LedgerEntry.id == ledger_entry_id, LedgerEntry.workspace_id == workspace_id)
            .order_by(LedgerEntry.id.asc())
            .with_for_update()
        )
        bank = locked_banks.get(bank_line_id)
        if not bank or not ledger:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Bank transaction or ledger entry not found in this workspace.",
            )

        related_matches = list(
            db.scalars(
                select(Match)
                .where(
                    Match.workspace_id == workspace_id,
                    (Match.bank_line_id == bank.id) | (Match.ledger_entry_id == ledger.id),
                )
                .order_by(Match.id.asc())
                .with_for_update()
            ).all()
        )
        active = next(
            (m for m in related_matches if m.status in (MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED)),
            None,
        )
        if (
            active
            or bank.reconciliation_status in (BankLineStatus.AUTO_MATCHED, BankLineStatus.CONFIRMED)
            or ledger.is_reconciled
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Either the bank line or ledger entry is already actively matched.",
            )

        competing_open_matches = [
            m
            for m in related_matches
            if m.status in (MatchStatus.NEEDS_REVIEW, MatchStatus.AI_SUGGESTED, MatchStatus.UNMATCHED)
        ]
        unseen_competing = find_unseen_competing_bank_ids(
            set(locked_banks.keys()),
            bank.id,
            [m.bank_line_id for m in competing_open_matches],
        )
        if unseen_competing:
            db.rollback()
            if attempt == 0:
                continue
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Competing match proposals changed concurrently; please retry.",
            )

        try:
            superseded_proposals: list[dict[str, str | None]] = []
            released_bank_line_ids: list[str] = []
            for open_m in competing_open_matches:
                if open_m.status in (MatchStatus.NEEDS_REVIEW, MatchStatus.AI_SUGGESTED) or open_m.ledger_entry_id is not None:
                    superseded_proposals.append(
                        {
                            "id": str(open_m.id),
                            "status": open_m.status.value,
                            "bank_line_id": str(open_m.bank_line_id),
                            "ledger_entry_id": str(open_m.ledger_entry_id) if open_m.ledger_entry_id else None,
                        }
                    )
                if open_m.bank_line_id != bank.id:
                    competing_bank = locked_banks.get(open_m.bank_line_id)
                    if competing_bank and competing_bank.reconciliation_status in (
                        BankLineStatus.NEEDS_REVIEW,
                        BankLineStatus.AI_SUGGESTED,
                 ):
                        competing_bank.reconciliation_status = BankLineStatus.UNMATCHED
                        released_bank_line_ids.append(str(competing_bank.id))
                db.delete(open_m)
            if competing_open_matches:
                db.flush()

            amount_exact_match = bank.amount == ledger.amount
            direction_match = bank.direction == ledger.direction
            b_acct = (bank.account_identifier or "").strip().lower()
            l_acct = (ledger.account_identifier or "").strip().lower()
            account_stream_matched = None if (not b_acct or not l_acct) else (b_acct == l_acct)
            mismatch_override = (
                not amount_exact_match
                or not direction_match
                or account_stream_matched is False
            )
            amount_delta = str(bank.amount - ledger.amount)
            prev_payment_status = ledger.payment_status.value

            base_evidence = {
                "stage": "manual",
                "manual_link": True,
                "signed_amount_bank": str(bank.amount),
                "signed_amount_ledger": str(ledger.amount),
                "amount_delta": amount_delta,
                "amount_exact_match": amount_exact_match,
                "bank_direction": bank.direction.value,
                "ledger_direction": ledger.direction.value,
                "direction_match": direction_match,
                "bank_account_identifier": bank.account_identifier,
                "ledger_account_identifier": ledger.account_identifier,
                "account_stream_matched": account_stream_matched,
                "mismatch_override": mismatch_override,
                "date_delta_days": abs((bank.tx_date - ledger.tx_date).days),
            }
            payment_transition = apply_reconciliation_payment_state(
                existing_evidence=base_evidence,
                current_ledger_payment_status=prev_payment_status,
                bank_amount=bank.amount,
                ledger_amount=ledger.amount,
                bank_direction=bank.direction.value,
                ledger_direction=ledger.direction.value,
                match_already_active=False,
            )

            match = Match(
                workspace_id=workspace_id,
                run_id=None,
                bank_line_id=bank.id,
                ledger_entry_id=ledger.id,
                match_stage=MatchStage.MANUAL,
                status=MatchStatus.CONFIRMED,
                confidence_score=100,
                evidence=payment_transition.updated_evidence,
                decision_reason=reason.strip(),
                reviewed_by=user_id,
                reviewed_at=datetime.now(timezone.utc),
            )
            db.add(match)
            db.flush()

            bank.reconciliation_status = BankLineStatus.CONFIRMED
            ledger.is_reconciled = True
            ledger.payment_status = LedgerPaymentStatus(payment_transition.target_payment_status)

            for sup in superseded_proposals:
                record_audit_event(
                    db,
                    workspace_id=workspace_id,
                    actor_user_id=user_id,
                    entity_type="match",
                    entity_id=uuid.UUID(sup["id"]),
                    action="match.superseded",
                    previous_value={
                        "status": sup["status"],
                        "bank_line_id": sup["bank_line_id"],
                        "ledger_entry_id": sup["ledger_entry_id"],
                    },
                    updated_value={
                        "status": "superseded_deleted",
                        "superseded_by_match_id": str(match.id),
                    },
                    reason="Open match proposal superseded by manual match creation.",
                )

            record_audit_event(
                db,
                workspace_id=workspace_id,
                actor_user_id=user_id,
                entity_type="match",
                entity_id=match.id,
                action="match.manual_created",
                previous_value={"payment_status": prev_payment_status},
                updated_value={
                    "status": MatchStatus.CONFIRMED.value,
                    "bank_line_id": str(bank.id),
                    "ledger_entry_id": str(ledger.id),
                    "signed_amount_bank": str(bank.amount),
                    "signed_amount_ledger": str(ledger.amount),
                    "amount_delta": amount_delta,
                    "bank_direction": bank.direction.value,
                    "ledger_direction": ledger.direction.value,
                    "direction_match": direction_match,
                    "account_stream_matched": account_stream_matched,
                    "mismatch_override": mismatch_override,
                    "previous_ledger_payment_status": payment_transition.previous_payment_status,
                    "payment_status": ledger.payment_status.value,
                    "superseded_match_ids": [sup["id"] for sup in superseded_proposals],
                    "released_bank_line_ids": released_bank_line_ids,
                },
                reason=reason.strip(),
            )
            db.commit()
            record_matching_decision(
                match_stage="manual",
                outcome="confirmed",
            )
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Concurrent manual match conflict: record is already matched.",
            ) from exc

        db.refresh(match)
        return match

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Concurrent manual match conflict; please retry.",
    )
