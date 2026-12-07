from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Protocol

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.metrics import record_matching_decision, record_reconciliation_run
from app.models.reconciliation import (
    AISuggestionLog,
    AISuggestionStatus,
    BankLine,
    BankLineStatus,
    ImportStatus,
    LedgerEntry,
    Match,
    MatchStage,
    MatchStatus,
    ReconciliationRun,
    Workspace,
)
from app.services.ai_reconciliation import (
    AI_PROMPT_VERSION,
    DEFAULT_AI_DATE_WINDOW_DAYS,
    AIAdvisoryDecision,
    AIBankInput,
    AILedgerCandidateInput,
    ValidatedAIOutput,
    build_minimal_ai_request_payload,
    evaluate_ai_suggestion,
    prepare_ai_candidates_for_bank_line,
    resolve_competing_ai_ledger_suggestions,
    resolve_record_currency,
    validate_ai_raw_response,
)
from app.services.audit_service import record_audit_event
from app.services.gemini_client import (
    GeminiError,
    GeminiResponseValidationError,
    GoogleGeminiDisambiguationClient,
)


class GeminiDisambiguationProtocol(Protocol):
    @property
    def model_name(self) -> str: ...

    def generate_disambiguation_json(self, request_payload: dict[str, object]) -> str: ...


@dataclass
class _EvaluatedBankSuggestion:
    bank: BankLine
    bank_input: AIBankInput
    existing_match: Match | None
    candidate_ids: list[str]
    validated: ValidatedAIOutput
    decision: AIAdvisoryDecision


@dataclass
class _DeferredNonRetryableLog:
    bank_line_id: uuid.UUID
    match_id: uuid.UUID | None
    log_status: AISuggestionStatus
    candidate_ids: list[str]
    decision_status: str
    explanation: str | None = None
    error_category: str | None = None
    error_message: str | None = None


def execute_ai_reconciliation_run(
    db: Session,
    run_id: uuid.UUID,
    *,
    gemini_client: GeminiDisambiguationProtocol | None = None,
) -> ReconciliationRun:
    """Execute Phase 4 Stage 4 Gemini AI-assisted disambiguation after Stages 1-3 complete.

    Invariants:
    - Requires the deterministic ReconciliationRun to be COMPLETED first.
    - Never alters deterministic AUTO_MATCHED, CONFIRMED, or REJECTED records.
    - Never creates CONFIRMED matches or modifies monetary/ledger payment fields.
    - Prevents simultaneous `ai_suggested` records pointing to the same `LedgerEntry`
      by downgrading all competing suggestions to `needs_review` with explicit conflict flags.
    - Idempotent per `(run_id, bank_line_id)` via `ai_suggestion_logs`.
    - Preserves all deterministic Stages 1-3 results if Gemini fails or is unavailable.
    """
    run = db.scalar(
        select(ReconciliationRun).where(ReconciliationRun.id == run_id).with_for_update()
    )
    if not run:
        raise RuntimeError(f"ReconciliationRun {run_id} does not exist.")
    if run.status != ImportStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Deterministic Stages 1-3 must complete before Stage 4 AI disambiguation runs.",
        )

    workspace = db.scalar(select(Workspace).where(Workspace.id == run.workspace_id))
    if not workspace:
        raise RuntimeError(f"Workspace {run.workspace_id} not found.")

    settings = get_settings()
    client: GeminiDisambiguationProtocol = gemini_client or GoogleGeminiDisambiguationClient()
    prompt_version = settings.AI_PROMPT_VERSION or AI_PROMPT_VERSION
    max_date_window = max(DEFAULT_AI_DATE_WINDOW_DAYS, workspace.date_window_days + 7)

    # Exclude any bank line or ledger entry bound to active/confirmed matches.
    active_bank_ids = set(
        db.scalars(
            select(Match.bank_line_id).where(
                Match.workspace_id == workspace.id,
                Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
            )
        ).all()
    )
    active_ledger_ids = {
        str(lid)
        for lid in db.scalars(
            select(Match.ledger_entry_id).where(
                Match.workspace_id == workspace.id,
                Match.ledger_entry_id.is_not(None),
                Match.status.in_([MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED]),
            )
        ).all()
    }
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

    # Already-processed log entries for this run ensure Celery redelivery idempotency.
    existing_log_rows = db.execute(
        select(AISuggestionLog.bank_line_id, AISuggestionLog.status).where(
            AISuggestionLog.run_id == run.id,
        )
    ).all()
    existing_log_statuses = {bank_id: st for bank_id, st in existing_log_rows}
    already_done_bank_ids = {
        bank_id
        for bank_id, st in existing_log_rows
        if st in (AISuggestionStatus.COMPLETED, AISuggestionStatus.SKIPPED)
    }

    # Lock unresolved and AI-suggested BankLines in global ascending ID order BEFORE LedgerEntry & Match
    # so Pass 2 competing-suggestion downgrades never acquire late BankLine locks out of order.
    locked_bank_rows = list(
        db.scalars(
            select(BankLine)
            .where(
                BankLine.workspace_id == workspace.id,
                BankLine.reconciliation_status.in_(
                    [
                        BankLineStatus.NEEDS_REVIEW,
                        BankLineStatus.UNMATCHED,
                        BankLineStatus.AI_SUGGESTED,
                    ]
                ),
            )
            .order_by(BankLine.id.asc())
            .with_for_update()
        ).all()
    )
    locked_banks_by_id = {b.id: b for b in locked_bank_rows}
    bank_rows = [
        b
        for b in locked_bank_rows
        if b.reconciliation_status in (BankLineStatus.NEEDS_REVIEW, BankLineStatus.UNMATCHED)
        and b.id not in active_bank_ids
        and b.id not in already_done_bank_ids
    ]

    if not bank_rows:
        return run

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
        if str(ledger_row.id) not in active_ledger_ids
    ]

    open_matches_by_bank = {
        m.bank_line_id: m
        for m in db.scalars(
            select(Match)
            .where(
                Match.workspace_id == workspace.id,
                Match.bank_line_id.in_([b.id for b in bank_rows]),
                Match.status.in_([MatchStatus.NEEDS_REVIEW, MatchStatus.UNMATCHED]),
            )
            .order_by(Match.id.asc())
            .with_for_update()
        ).all()
    }

    # Detect any existing open AI_SUGGESTED matches on OTHER bank lines in this workspace
    # so subsequent partial AI passes cannot create competing AI_SUGGESTED links to the same LedgerEntry.
    other_ai_suggested_matches = list(
        db.scalars(
            select(Match)
            .where(
                Match.workspace_id == workspace.id,
                Match.status == MatchStatus.AI_SUGGESTED,
                Match.ledger_entry_id.is_not(None),
                Match.bank_line_id.not_in([b.id for b in bank_rows]),
            )
            .order_by(Match.id.asc())
            .with_for_update()
        ).all()
    )
    already_suggested_ledger_map: dict[str, set[str]] = {}
    for existing_ai in other_ai_suggested_matches:
        if existing_ai.ledger_entry_id is not None:
            already_suggested_ledger_map.setdefault(
                str(existing_ai.ledger_entry_id), set()
            ).add(str(existing_ai.bank_line_id))

    ledger_by_id = {str(ledger_row.id): ledger_row for ledger_row in ledger_rows}
    ledger_inputs = [
        AILedgerCandidateInput(
            id=str(ledger_row.id),
            account_identifier=ledger_row.account_identifier,
            entry_identifier=ledger_row.entry_identifier,
            invoice_reference=ledger_row.invoice_reference,
            counterparty_name=ledger_row.counterparty_name,
            counterparty_normalized=ledger_row.counterparty_normalized,
            tx_date=ledger_row.tx_date,
            amount=ledger_row.amount,
            direction=ledger_row.direction.value,  # type: ignore[arg-type]
            currency=resolve_record_currency(ledger_row.source_row, workspace.base_currency),
            description=ledger_row.counterparty_name,
            is_reconciled=ledger_row.is_reconciled,
        )
        for ledger_row in ledger_rows
    ]

    def _upsert_log(
        *,
        bank_line_id: uuid.UUID,
        match_id: uuid.UUID | None,
        log_status: AISuggestionStatus,
        candidate_ids: list[str],
        selected_candidate_id: uuid.UUID | None = None,
        model_score=None,
        backend_score=None,
        decision_status: str | None = None,
        explanation: str | None = None,
        supporting_evidence: list[str] | None = None,
        uncertainty_flags: list[str] | None = None,
        error_category: str | None = None,
        error_message: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc)
        stmt = pg_insert(AISuggestionLog).values(
            id=uuid.uuid4(),
            workspace_id=workspace.id,
            run_id=run.id,
            bank_line_id=bank_line_id,
            match_id=match_id,
            status=log_status,
            model_identifier=client.model_name,
            prompt_version=prompt_version,
            candidate_ids_supplied=candidate_ids,
            selected_candidate_id=selected_candidate_id,
            model_confidence_score=model_score,
            backend_confidence_score=backend_score,
            decision_status=decision_status,
            explanation=explanation,
            supporting_evidence=supporting_evidence or [],
            uncertainty_flags=uncertainty_flags or [],
            error_category=error_category,
            error_message=error_message,
            processed_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["run_id", "bank_line_id"],
            index_where=AISuggestionLog.run_id.is_not(None),
            set_={
                "match_id": stmt.excluded.match_id,
                "status": stmt.excluded.status,
                "model_identifier": stmt.excluded.model_identifier,
                "prompt_version": stmt.excluded.prompt_version,
                "candidate_ids_supplied": stmt.excluded.candidate_ids_supplied,
                "selected_candidate_id": stmt.excluded.selected_candidate_id,
                "model_confidence_score": stmt.excluded.model_confidence_score,
                "backend_confidence_score": stmt.excluded.backend_confidence_score,
                "decision_status": stmt.excluded.decision_status,
                "explanation": stmt.excluded.explanation,
                "supporting_evidence": stmt.excluded.supporting_evidence,
                "uncertainty_flags": stmt.excluded.uncertainty_flags,
                "error_category": stmt.excluded.error_category,
                "error_message": stmt.excluded.error_message,
                "processed_at": stmt.excluded.processed_at,
            },
        )
        db.execute(stmt)

    # Pass 1: Evaluate all unresolved bank lines via pre-gates + Gemini before writing Match statuses
    # so competing selections referencing the same LedgerEntry are detected across the full batch.
    started = time.perf_counter()
    ai_calls_this_pass = 0
    evaluated_items: list[_EvaluatedBankSuggestion] = []
    deferred_non_retryable_logs: list[_DeferredNonRetryableLog] = []

    try:
        for bank in bank_rows:
            existing_match = open_matches_by_bank.get(bank.id)
            has_det_candidate = bool(
                existing_match
                and existing_match.status == MatchStatus.NEEDS_REVIEW
                and existing_match.ledger_entry_id is not None
            )
            bank_input = AIBankInput(
                id=str(bank.id),
                account_identifier=bank.account_identifier,
                external_tx_id=bank.external_tx_id,
                tx_date=bank.tx_date,
                description_raw=bank.description_raw,
                description_normalized=bank.description_normalized,
                amount=bank.amount,
                direction=bank.direction.value,  # type: ignore[arg-type]
                reference_number=bank.reference_number,
                currency=resolve_record_currency(bank.source_row, workspace.base_currency),
                current_status=bank.reconciliation_status.value,
                has_deterministic_candidate=has_det_candidate,
            )

            candidates = prepare_ai_candidates_for_bank_line(
                bank_input,
                ledger_inputs,
                active_ledger_ids=active_ledger_ids,
                rejected_pairs=rejected_pairs,
                max_date_window_days=max_date_window,
            )
            candidate_ids = [c.id for c in candidates]
            if not candidates:
                deferred_non_retryable_logs.append(
                    _DeferredNonRetryableLog(
                        bank_line_id=bank.id,
                        match_id=existing_match.id if existing_match else None,
                        log_status=AISuggestionStatus.SKIPPED,
                        candidate_ids=[],
                        decision_status=bank.reconciliation_status.value,
                        explanation="No eligible ledger candidates passed deterministic amount, direction, currency, stream, and identifier gates.",
                    )
                )
                continue

            if (run.ai_invoked_count or 0) + ai_calls_this_pass >= settings.GEMINI_MAX_REQUESTS_PER_RUN:
                deferred_non_retryable_logs.append(
                    _DeferredNonRetryableLog(
                        bank_line_id=bank.id,
                        match_id=existing_match.id if existing_match else None,
                        log_status=AISuggestionStatus.SKIPPED,
                        candidate_ids=candidate_ids,
                        decision_status=bank.reconciliation_status.value,
                        explanation=(
                            f"Skipped: per-run Gemini request budget ({settings.GEMINI_MAX_REQUESTS_PER_RUN}) reached."
                        ),
                    )
                )
                continue

            payload = build_minimal_ai_request_payload(bank_input, candidates)
            try:
                raw_json = client.generate_disambiguation_json(payload)
                ai_calls_this_pass += 1
                validated = validate_ai_raw_response(
                    raw_json,
                    expected_bank_line_id=str(bank.id),
                    allowed_candidate_ids=set(candidate_ids),
                    expected_model_identifier=client.model_name,
                )
            except GeminiError as exc:
                if exc.retryable:
                    db.rollback()
                    try:
                        record_audit_event(
                            db,
                            workspace_id=workspace.id,
                            actor_user_id=None,
                            entity_type="reconciliation_run",
                            entity_id=run.id,
                            action="reconciliation.ai_retry_scheduled",
                            previous_value={"bank_line_id": str(bank.id)},
                            updated_value={
                                "run_id": str(run.id),
                                "bank_line_id": str(bank.id),
                                "error_category": exc.category,
                                "retryable": True,
                                "model_identifier": client.model_name,
                            },
                            reason=f"Transient Stage 4 AI error ({exc.category}); task rolled back for Celery retry.",
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                    raise
                log_status = (
                    AISuggestionStatus.REJECTED_OUTPUT
                    if isinstance(exc, GeminiResponseValidationError)
                    else AISuggestionStatus.FAILED
                )
                deferred_non_retryable_logs.append(
                    _DeferredNonRetryableLog(
                        bank_line_id=bank.id,
                        match_id=existing_match.id if existing_match else None,
                        log_status=log_status,
                        candidate_ids=candidate_ids,
                        decision_status=bank.reconciliation_status.value,
                        error_category=exc.category,
                        error_message=exc.message[:500],
                    )
                )
                continue

            decision = evaluate_ai_suggestion(
                bank_input,
                candidates,
                validated,
                ai_suggested_threshold=workspace.ai_suggested_threshold,
                ai_review_threshold=workspace.ai_review_threshold,
                max_date_window_days=max_date_window,
                prompt_version=prompt_version,
            )
            evaluated_items.append(
                _EvaluatedBankSuggestion(
                    bank=bank,
                    bank_input=bank_input,
                    existing_match=existing_match,
                    candidate_ids=candidate_ids,
                    validated=validated,
                    decision=decision,
                )
            )

        # Pass 2: Detect and downgrade competing AI suggestions targeting the same LedgerEntry.
        resolved_decisions, conflicted_ledger_ids = resolve_competing_ai_ledger_suggestions(
            [item.decision for item in evaluated_items],
            already_suggested_ledger_map=already_suggested_ledger_map,
            ai_suggested_threshold=workspace.ai_suggested_threshold,
        )

        for item, final_decision in zip(evaluated_items, resolved_decisions):
            item.decision = final_decision

        # If a newly evaluated bank line collided with a prior open AI_SUGGESTED match on another bank line,
        # downgrade that prior AI_SUGGESTED match & bank line to NEEDS_REVIEW too.
        if conflicted_ledger_ids and other_ai_suggested_matches:
            colliding_existing = [
                m
                for m in other_ai_suggested_matches
                if m.ledger_entry_id is not None and str(m.ledger_entry_id) in conflicted_ledger_ids
            ]
            if colliding_existing:
                conflict_cap = max(Decimal("0.00"), workspace.ai_suggested_threshold - Decimal("5.00"))
                for prior_match in colliding_existing:
                    prior_match.status = MatchStatus.NEEDS_REVIEW
                    prior_match.confidence_score = min(
                        max(Decimal("0.00"), prior_match.confidence_score - Decimal("12.00")),
                        conflict_cap,
                    )
                    prior_ev = dict(prior_match.evidence or {})
                    prior_flags = [
                        f for f in prior_ev.get("ai_uncertainty_flags", []) if isinstance(f, str)
                    ]
                    flag = f"Competing AI suggestion: multiple unresolved bank lines proposed ledger entry {prior_match.ledger_entry_id}."
                    if flag not in prior_flags:
                        prior_flags.append(flag)
                    competing_for_prior = sorted(
                        {
                            item.bank_input.id
                            for item in evaluated_items
                            if item.decision.selected_candidate_id == str(prior_match.ledger_entry_id)
                        }
                        | (
                            already_suggested_ledger_map.get(str(prior_match.ledger_entry_id), set())
                            - {str(prior_match.bank_line_id)}
                        )
                    )
                    conflict_note = (
                        f"[Conflict Detected: {len(competing_for_prior) + 1} unresolved bank lines proposed this ledger entry; "
                        "downgraded to needs_review for human selection.]"
                    )
                    base_expl = str(prior_ev.get("ai_explanation") or "").strip()
                    if conflict_note not in base_expl:
                        base_expl = f"{base_expl} {conflict_note}".strip()[:1000]
                    prior_breakdown = dict(prior_ev.get("backend_score_breakdown") or {})
                    prior_breakdown["competing_ledger_conflict_capped"] = True
                    prior_ev.update(
                        {
                            "competing_ledger_conflict": True,
                            "competing_bank_line_ids": competing_for_prior,
                            "ai_uncertainty_flags": prior_flags,
                            "ai_explanation": base_expl,
                            "backend_score_breakdown": prior_breakdown,
                            "backend_confidence_score": float(prior_match.confidence_score),
                        }
                    )
                    prior_match.evidence = prior_ev
                    prior_bank = locked_banks_by_id.get(prior_match.bank_line_id)
                    if prior_bank and prior_bank.reconciliation_status == BankLineStatus.AI_SUGGESTED:
                        prior_bank.reconciliation_status = BankLineStatus.NEEDS_REVIEW
                    record_audit_event(
                        db,
                        workspace_id=workspace.id,
                        actor_user_id=run.triggered_by,
                        entity_type="match",
                        entity_id=prior_match.id,
                        action="match.ai_conflict_downgraded",
                        previous_value={"status": MatchStatus.AI_SUGGESTED.value},
                        updated_value={
                            "status": MatchStatus.NEEDS_REVIEW.value,
                            "ledger_entry_id": str(prior_match.ledger_entry_id),
                            "advisory_only": True,
                        },
                        reason="Downgraded competing AI_SUGGESTED match referencing same ledger entry.",
                    )

        # Pass 3: Persist skipped/failed logs and resolved match records atomically.
        skipped_count = 0
        failed_count = 0
        rejected_output_count = 0
        suggested_count = 0
        review_suggested_count = 0
        advisory_no_match_count = 0

        for log_entry in deferred_non_retryable_logs:
            log_status = log_entry.log_status
            bank_line_uuid = log_entry.bank_line_id
            match_uuid = log_entry.match_id

            if log_status == AISuggestionStatus.SKIPPED:
                skipped_count += 1
                ai_action = "match.ai_skipped"
                ai_reason = log_entry.explanation or "No eligible candidates passed Stage 4 pre-gates."
            elif log_status == AISuggestionStatus.REJECTED_OUTPUT:
                rejected_output_count += 1
                ai_action = "match.ai_rejected_output"
                ai_reason = (
                    log_entry.error_message
                    or "Gemini output rejected by backend schema/allowlist checks."
                )
            else:
                failed_count += 1
                ai_action = "match.ai_failed"
                ai_reason = (
                    log_entry.error_message
                    or "Non-retryable Stage 4 Gemini evaluation failure."
                )

            if existing_log_statuses.get(bank_line_uuid) != log_status:
                record_audit_event(
                    db,
                    workspace_id=workspace.id,
                    actor_user_id=None,
                    entity_type="match" if match_uuid is not None else "bank_line",
                    entity_id=match_uuid if match_uuid is not None else bank_line_uuid,
                    action=ai_action,
                    previous_value={"status": log_entry.decision_status},
                    updated_value={
                        "run_id": str(run.id),
                        "bank_line_id": str(bank_line_uuid),
                        "match_id": str(match_uuid) if match_uuid is not None else None,
                        "ai_log_status": log_status.value,
                        "error_category": log_entry.error_category,
                        "candidate_count": len(log_entry.candidate_ids),
                        "model_identifier": client.model_name,
                        "prompt_version": prompt_version,
                    },
                    reason=ai_reason[:500],
                )

            _upsert_log(
                bank_line_id=bank_line_uuid,
                match_id=match_uuid,
                log_status=log_status,
                candidate_ids=log_entry.candidate_ids,
                decision_status=log_entry.decision_status,
                explanation=log_entry.explanation,
                error_category=log_entry.error_category,
                error_message=log_entry.error_message,
            )

        for item in evaluated_items:
            bank = item.bank
            bank_input = item.bank_input
            existing_match = item.existing_match
            candidate_ids = item.candidate_ids
            validated = item.validated
            decision = item.decision

            target_match_id = existing_match.id if existing_match else None
            selected_uuid = (
                uuid.UUID(decision.selected_candidate_id) if decision.selected_candidate_id else None
            )

            if decision.selected_candidate_id is not None and decision.decision_status in (
                "ai_suggested",
                "needs_review",
            ):
                target_status = (
                    MatchStatus.AI_SUGGESTED
                    if decision.decision_status == "ai_suggested"
                    else MatchStatus.NEEDS_REVIEW
                )
                target_bank_status = (
                    BankLineStatus.AI_SUGGESTED
                    if decision.decision_status == "ai_suggested"
                    else BankLineStatus.NEEDS_REVIEW
                )
                ledger_obj = ledger_by_id[decision.selected_candidate_id]

                if existing_match is not None:
                    merged_evidence = {**(existing_match.evidence or {}), **decision.evidence}
                    existing_match.ledger_entry_id = ledger_obj.id
                    existing_match.match_stage = MatchStage.STAGE_4_AI
                    existing_match.status = target_status
                    existing_match.confidence_score = decision.backend_confidence_score
                    existing_match.evidence = merged_evidence
                    target_match_id = existing_match.id
                else:
                    new_match = Match(
                        workspace_id=workspace.id,
                        run_id=run.id,
                        bank_line_id=bank.id,
                        ledger_entry_id=ledger_obj.id,
                        match_stage=MatchStage.STAGE_4_AI,
                        status=target_status,
                        confidence_score=decision.backend_confidence_score,
                        evidence=decision.evidence,
                    )
                    db.add(new_match)
                    db.flush()
                    target_match_id = new_match.id

                # Advisory only: NEVER mark LedgerEntry.is_reconciled=True or MatchStatus.CONFIRMED
                bank.reconciliation_status = target_bank_status

                is_conflict = bool(decision.evidence.get("competing_ledger_conflict"))
                if target_status == MatchStatus.AI_SUGGESTED:
                    suggested_count += 1
                else:
                    review_suggested_count += 1
                action_name = (
                    "match.ai_conflict_downgraded"
                    if is_conflict
                    else (
                        "match.ai_suggested"
                        if target_status == MatchStatus.AI_SUGGESTED
                        else "match.ai_review_suggested"
                    )
                )
                record_audit_event(
                    db,
                    workspace_id=workspace.id,
                    actor_user_id=run.triggered_by,
                    entity_type="match",
                    entity_id=target_match_id,
                    action=action_name,
                    previous_value={"status": bank_input.current_status},
                    updated_value={
                        "status": target_status.value,
                        "run_id": str(run.id),
                        "bank_line_id": str(bank.id),
                        "ledger_entry_id": str(ledger_obj.id),
                        "backend_confidence_score": str(decision.backend_confidence_score),
                        "model_identifier": validated.model_identifier,
                        "competing_ledger_conflict": is_conflict,
                        "advisory_only": True,
                    },
                    reason=str(decision.evidence.get("ai_explanation") or validated.explanation)[:500],
                )
            else:
                advisory_no_match_count += 1
                if existing_match is not None:
                    existing_match.evidence = {**(existing_match.evidence or {}), "ai_advisory": decision.evidence}
                    advisory_entity_type = "match"
                    advisory_entity_id = existing_match.id
                    advisory_action = "match.ai_advisory_recorded"
                else:
                    advisory_entity_type = "bank_line"
                    advisory_entity_id = bank.id
                    advisory_action = "match.ai_no_match"

                record_audit_event(
                    db,
                    workspace_id=workspace.id,
                    actor_user_id=None,
                    entity_type=advisory_entity_type,
                    entity_id=advisory_entity_id,
                    action=advisory_action,
                    previous_value={"status": bank_input.current_status},
                    updated_value={
                        "run_id": str(run.id),
                        "bank_line_id": str(bank.id),
                        "match_id": str(existing_match.id) if existing_match else None,
                        "decision_status": decision.decision_status,
                        "backend_confidence_score": str(decision.backend_confidence_score),
                        "model_identifier": validated.model_identifier,
                        "advisory_only": True,
                    },
                    reason=str(decision.evidence.get("ai_explanation") or validated.explanation)[:500],
                )

            _upsert_log(
                bank_line_id=bank.id,
                match_id=target_match_id,
                log_status=AISuggestionStatus.COMPLETED,
                candidate_ids=candidate_ids,
                selected_candidate_id=selected_uuid,
                model_score=decision.model_confidence_score,
                backend_score=decision.backend_confidence_score,
                decision_status=decision.decision_status,
                explanation=str(decision.evidence.get("ai_explanation") or validated.explanation),
                supporting_evidence=validated.supporting_evidence,
                uncertainty_flags=list(decision.evidence.get("ai_uncertainty_flags") or validated.uncertainty_flags),
            )

        run.ai_invoked_count = (run.ai_invoked_count or 0) + ai_calls_this_pass
        record_audit_event(
            db,
            workspace_id=workspace.id,
            actor_user_id=None,
            entity_type="reconciliation_run",
            entity_id=run.id,
            action="reconciliation.ai_completed",
            previous_value=None,
            updated_value={
                "run_id": str(run.id),
                "ai_calls_this_pass": ai_calls_this_pass,
                "ai_invoked_total": run.ai_invoked_count,
                "ai_suggested_count": suggested_count,
                "ai_review_suggested_count": review_suggested_count,
                "ai_advisory_no_match_count": advisory_no_match_count,
                "ai_skipped_count": skipped_count,
                "ai_failed_count": failed_count,
                "ai_rejected_output_count": rejected_output_count,
                "model_identifier": client.model_name,
                "prompt_version": prompt_version,
            },
            reason="Stage 4 advisory Gemini AI disambiguation pass completed.",
        )
        db.commit()
    except Exception:
        record_reconciliation_run(
            stage_group="ai_stage4",
            status="failed",
            duration_seconds=time.perf_counter() - started,
        )
        raise

    record_reconciliation_run(
        stage_group="ai_stage4",
        status="completed",
        duration_seconds=time.perf_counter() - started,
    )
    for item in evaluated_items:
        dec_status = item.decision.decision_status
        outcome = (
            dec_status
            if item.decision.selected_candidate_id is not None
            and dec_status in ("ai_suggested", "needs_review")
            else "unmatched"
        )
        record_matching_decision(match_stage="stage_4_ai", outcome=outcome)

    db.refresh(run)
    return run
