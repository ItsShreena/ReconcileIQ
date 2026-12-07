from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from app.services.currency_policy import (
    check_currency_compatibility,
    normalize_currency_code,
)
from app.services.currency_policy import (
    resolve_record_currency as resolve_record_currency,
)
from app.services.gemini_client import GeminiResponseValidationError
from app.services.matching_engine import (
    BankCandidateInput,
    LedgerCandidateInput,
    _check_identifier_relationship,
    _passes_financial_and_stream_gates,
    compute_fuzzy_similarity,
)

MAX_AI_CANDIDATES = 5
AI_PROMPT_VERSION = "reconcileiq-stage4-v1"
DEFAULT_AI_SUGGESTED_THRESHOLD = Decimal("85.00")
DEFAULT_AI_REVIEW_THRESHOLD = Decimal("60.00")
DEFAULT_AI_DATE_WINDOW_DAYS = 14

AIDecisionStatusLiteral = Literal["ai_suggested", "needs_review", "unmatched"]


@dataclass(frozen=True)
class AIBankInput:
    id: str
    account_identifier: str | None
    external_tx_id: str | None
    tx_date: date
    description_raw: str
    description_normalized: str
    amount: Decimal
    direction: Literal["credit", "debit"]
    reference_number: str | None
    currency: str = "USD"
    current_status: str = "unmatched"
    has_deterministic_candidate: bool = False


@dataclass(frozen=True)
class AILedgerCandidateInput:
    id: str
    account_identifier: str | None
    entry_identifier: str
    invoice_reference: str | None
    counterparty_name: str
    counterparty_normalized: str
    tx_date: date
    amount: Decimal
    direction: Literal["credit", "debit"]
    currency: str = "USD"
    description: str | None = None
    is_reconciled: bool = False
    deterministic_fuzzy_score: float = 0.0
    date_delta_days: int = 0
    account_stream_matched: bool = False


@dataclass(frozen=True)
class ValidatedAIOutput:
    bank_line_id: str
    selected_candidate_id: str | None
    model_confidence_score: Decimal
    explanation: str
    supporting_evidence: list[str]
    uncertainty_flags: list[str]
    model_identifier: str


@dataclass(frozen=True)
class AIAdvisoryDecision:
    bank_line_id: str
    selected_candidate_id: str | None
    decision_status: AIDecisionStatusLiteral
    backend_confidence_score: Decimal
    model_confidence_score: Decimal
    evidence: dict[str, Any]





def prepare_ai_candidates_for_bank_line(
    bank: AIBankInput,
    ledger_entries: list[AILedgerCandidateInput],
    *,
    active_ledger_ids: set[str] | None = None,
    rejected_pairs: set[tuple[str, str]] | None = None,
    max_date_window_days: int = DEFAULT_AI_DATE_WINDOW_DAYS,
    max_candidates: int = MAX_AI_CANDIDATES,
) -> list[AILedgerCandidateInput]:
    """Filter and rank up to 5 deterministically eligible ledger candidates for Gemini.

    Hard financial and identifier gates are strictly enforced before Gemini ever sees
    any candidate:
    - Excludes reconciled / already-matched ledger entries
    - Excludes explicitly rejected `(bank_line_id, ledger_entry_id)` pairs
    - Enforces exact signed amount and direction equality
    - Enforces account-stream compatibility
    - Rejects any explicit invoice/reference/external ID conflict
    - Enforces maximum date window and hard cap of 5 candidates
    """
    if max_candidates < 1 or max_candidates > MAX_AI_CANDIDATES:
        raise ValueError(f"max_candidates must be between 1 and {MAX_AI_CANDIDATES}.")

    active_ids = active_ledger_ids or set()
    rejected = rejected_pairs or set()

    bank_gate = BankCandidateInput(
        id=bank.id,
        account_identifier=bank.account_identifier,
        external_tx_id=bank.external_tx_id,
        tx_date=bank.tx_date,
        description_raw=bank.description_raw,
        description_normalized=bank.description_normalized,
        amount=bank.amount,
        direction=bank.direction,
        reference_number=bank.reference_number,
        currency=bank.currency,
    )

    # Fast exit if bank record currency itself is invalid/UNKNOWN.
    if not check_currency_compatibility(bank.currency, bank.currency).compatible:
        return []

    eligible: list[AILedgerCandidateInput] = []
    for entry in ledger_entries:
        if entry.is_reconciled or entry.id in active_ids:
            continue
        if (bank.id, entry.id) in rejected:
            continue

        ledger_gate = LedgerCandidateInput(
            id=entry.id,
            account_identifier=entry.account_identifier,
            entry_identifier=entry.entry_identifier,
            invoice_reference=entry.invoice_reference,
            counterparty_name=entry.counterparty_name,
            counterparty_normalized=entry.counterparty_normalized,
            tx_date=entry.tx_date,
            amount=entry.amount,
            direction=entry.direction,
            currency=entry.currency,
        )

        compatible, _, account_matched = _passes_financial_and_stream_gates(bank_gate, ledger_gate)
        if not compatible:
            continue

        _, id_conflict, _ = _check_identifier_relationship(bank_gate, ledger_gate)
        if id_conflict:
            continue

        date_delta = abs((bank.tx_date - entry.tx_date).days)
        if date_delta > max_date_window_days:
            continue

        text_score, _ = compute_fuzzy_similarity(
            bank.description_normalized, entry.counterparty_normalized
        )

        eligible.append(
            AILedgerCandidateInput(
                id=entry.id,
                account_identifier=entry.account_identifier,
                entry_identifier=entry.entry_identifier,
                invoice_reference=entry.invoice_reference,
                counterparty_name=entry.counterparty_name,
                counterparty_normalized=entry.counterparty_normalized,
                tx_date=entry.tx_date,
                amount=entry.amount,
                direction=entry.direction,
                currency=normalize_currency_code(entry.currency),
                description=entry.description or entry.counterparty_name,
                is_reconciled=False,
                deterministic_fuzzy_score=text_score,
                date_delta_days=date_delta,
                account_stream_matched=account_matched,
            )
        )

    # Deterministic ranking: highest fuzzy similarity, smallest date delta, account match, ID asc
    eligible.sort(
        key=lambda c: (
            -c.deterministic_fuzzy_score,
            c.date_delta_days,
            0 if c.account_stream_matched else 1,
            c.id,
        )
    )
    return eligible[:max_candidates]


def build_minimal_ai_request_payload(
    bank: AIBankInput,
    candidates: list[AILedgerCandidateInput],
) -> dict[str, Any]:
    """Construct the minimal, secret-free Gemini payload (max 5 candidates)."""
    if len(candidates) > MAX_AI_CANDIDATES:
        raise GeminiResponseValidationError(
            "TOO_MANY_CANDIDATES",
            f"AI request cannot contain more than {MAX_AI_CANDIDATES} candidates.",
        )

    return {
        "bank_transaction": {
            "bank_line_id": bank.id,
            "signed_amount": str(bank.amount),
            "currency": normalize_currency_code(bank.currency),
            "tx_date": bank.tx_date.isoformat(),
            "direction": bank.direction,
            "description": bank.description_raw[:300],
            "reference_number": bank.reference_number,
            "account_identifier": bank.account_identifier,
        },
        "candidates": [
            {
                "ledger_entry_id": c.id,
                "signed_amount": str(c.amount),
                "currency": normalize_currency_code(c.currency),
                "tx_date": c.tx_date.isoformat(),
                "counterparty": c.counterparty_name[:200],
                "description": (c.description or c.counterparty_name)[:200],
                "invoice_reference": c.invoice_reference,
                "entry_identifier": c.entry_identifier,
            }
            for c in candidates
        ],
    }


def validate_ai_raw_response(
    raw_output: str | dict[str, Any],
    *,
    expected_bank_line_id: str,
    allowed_candidate_ids: set[str],
    expected_model_identifier: str | None = None,
) -> ValidatedAIOutput:
    """Parse and strictly validate Gemini's JSON output before computing backend score."""
    if len(allowed_candidate_ids) > MAX_AI_CANDIDATES:
        raise GeminiResponseValidationError(
            "TOO_MANY_CANDIDATES",
            f"Candidate allowlist exceeds max of {MAX_AI_CANDIDATES}.",
        )

    if isinstance(raw_output, str):
        try:
            parsed = json.loads(raw_output)
        except json.JSONDecodeError as exc:
            raise GeminiResponseValidationError(
                "INVALID_JSON", f"Malformed JSON from Gemini: {exc}"
            ) from exc
    elif isinstance(raw_output, dict):
        parsed = raw_output
    else:
        raise GeminiResponseValidationError(
            "INVALID_JSON", "Gemini output must be a JSON object."
        )

    if not isinstance(parsed, dict):
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR", "Gemini output root must be a JSON object."
        )

    required_fields = (
        "bank_line_id",
        "selected_candidate_id",
        "confidence_score",
        "explanation",
        "supporting_evidence",
        "uncertainty_flags",
        "model_identifier",
    )
    missing = [f for f in required_fields if f not in parsed]
    if missing:
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR",
            f"Missing required fields in Gemini output: {', '.join(missing)}",
        )

    resp_bank_id = parsed["bank_line_id"]
    if not isinstance(resp_bank_id, str) or resp_bank_id.strip() != expected_bank_line_id:
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR",
            "Gemini response bank_line_id does not match target bank transaction.",
        )

    raw_selected = parsed["selected_candidate_id"]
    selected_candidate_id: str | None
    if raw_selected is None:
        selected_candidate_id = None
    elif isinstance(raw_selected, str):
        cleaned_sel = raw_selected.strip()
        if cleaned_sel == "" or cleaned_sel.upper() == "NONE":
            selected_candidate_id = None
        elif cleaned_sel in allowed_candidate_ids:
            selected_candidate_id = cleaned_sel
        else:
            raise GeminiResponseValidationError(
                "UNKNOWN_CANDIDATE_ID",
                f"Gemini returned unknown selected_candidate_id {cleaned_sel!r}.",
            )
    else:
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR",
            "selected_candidate_id must be a string or null.",
        )

    raw_conf = parsed["confidence_score"]
    if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR",
            "confidence_score must be a finite number between 0 and 100.",
        )
    conf_float = float(raw_conf)
    if not math.isfinite(conf_float) or conf_float < 0.0 or conf_float > 100.0:
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR",
            f"confidence_score {conf_float} is outside [0, 100].",
        )

    explanation = parsed["explanation"]
    if not isinstance(explanation, str) or not explanation.strip():
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR", "explanation must be a non-empty string."
        )

    raw_evidence = parsed["supporting_evidence"]
    raw_flags = parsed["uncertainty_flags"]
    if not isinstance(raw_evidence, list) or not all(
        isinstance(item, str) and item.strip() for item in raw_evidence
    ):
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR", "supporting_evidence must be a list of non-empty strings."
        )
    if not isinstance(raw_flags, list) or not all(isinstance(item, str) for item in raw_flags):
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR", "uncertainty_flags must be a list of strings."
        )

    model_identifier = parsed["model_identifier"]
    if not isinstance(model_identifier, str) or not model_identifier.strip():
        raise GeminiResponseValidationError(
            "SCHEMA_VALIDATION_ERROR", "model_identifier must be a non-empty string."
        )

    normalized_model = (expected_model_identifier or model_identifier).strip()[:128]
    return ValidatedAIOutput(
        bank_line_id=expected_bank_line_id,
        selected_candidate_id=selected_candidate_id,
        model_confidence_score=Decimal(f"{conf_float:.2f}"),
        explanation=explanation.strip()[:1000],
        supporting_evidence=[item.strip()[:300] for item in raw_evidence[:10]],
        uncertainty_flags=[item.strip()[:160] for item in raw_flags[:10] if item.strip()],
        model_identifier=normalized_model,
    )


def evaluate_ai_suggestion(
    bank: AIBankInput,
    candidates: list[AILedgerCandidateInput],
    validated: ValidatedAIOutput,
    *,
    ai_suggested_threshold: Decimal = DEFAULT_AI_SUGGESTED_THRESHOLD,
    ai_review_threshold: Decimal = DEFAULT_AI_REVIEW_THRESHOLD,
    max_date_window_days: int = DEFAULT_AI_DATE_WINDOW_DAYS,
    prompt_version: str = AI_PROMPT_VERSION,
) -> AIAdvisoryDecision:
    """Calculate independent backend recommendation score and apply advisory-only policy.

    Gemini's self-reported confidence score is bounded to at most 15 points out of 100
    and can NEVER override deterministic financial parity, ambiguity penalties, or
    override human confirmation.
    """
    candidate_ids = [c.id for c in candidates]
    if validated.selected_candidate_id is None:
        fallback_status: AIDecisionStatusLiteral = (
            "needs_review" if bank.has_deterministic_candidate else "unmatched"
        )
        return AIAdvisoryDecision(
            bank_line_id=bank.id,
            selected_candidate_id=None,
            decision_status=fallback_status,
            backend_confidence_score=Decimal("0.00"),
            model_confidence_score=validated.model_confidence_score,
            evidence={
                "stage": "stage_4_ai",
                "advisory_only": True,
                "human_confirmation_required": True,
                "ai_selected_candidate_id": None,
                "candidate_ids_supplied": candidate_ids,
                "model_identifier": validated.model_identifier,
                "prompt_version": prompt_version,
                "model_confidence_score": float(validated.model_confidence_score),
                "backend_confidence_score": 0.0,
                "ai_explanation": validated.explanation,
                "ai_supporting_evidence": validated.supporting_evidence,
                "ai_uncertainty_flags": validated.uncertainty_flags,
            },
        )

    selected = next(c for c in candidates if c.id == validated.selected_candidate_id)

    # Independent backend score components (total max 100.0):
    # - 35.0: Deterministic signed amount + direction parity already verified
    # - 25.0: Settlement date proximity within extended Stage 4 window
    # - 20.0: Deterministic RapidFuzz / fallback text similarity
    # -  5.0: Account stream alignment bonus
    # - 15.0: Bounded advisory reasoning contribution from Gemini confidence
    date_factor = max(0.0, 1.0 - (selected.date_delta_days / max(1, max_date_window_days + 1)))
    amount_pts = 35.0
    date_pts = 25.0 * date_factor
    text_pts = 20.0 * (selected.deterministic_fuzzy_score / 100.0)
    account_pts = 5.0 if selected.account_stream_matched else 0.0
    advisory_pts = 15.0 * (float(validated.model_confidence_score) / 100.0)

    # Ambiguity check across supplied candidates (close fuzzy/date competitors or uncertainty flags)
    competitors = [c for c in candidates if c.id != selected.id]
    has_close_competitor = any(
        abs(selected.deterministic_fuzzy_score - c.deterministic_fuzzy_score) < 10.0
        and abs(selected.date_delta_days - c.date_delta_days) <= 2
        for c in competitors
    )
    has_uncertainty_flags = len(validated.uncertainty_flags) > 0

    raw_score = amount_pts + date_pts + text_pts + account_pts + advisory_pts
    if has_close_competitor or has_uncertainty_flags:
        raw_score = min(raw_score - 12.0, float(ai_suggested_threshold) - 5.0)

    backend_score = Decimal(f"{min(100.0, max(0.0, raw_score)):.2f}")

    # Advisory Decision Policy (NEVER auto-confirms)
    if backend_score >= ai_suggested_threshold and not has_close_competitor and not has_uncertainty_flags:
        decision_status: AIDecisionStatusLiteral = "ai_suggested"
        final_candidate_id: str | None = selected.id
    elif backend_score >= ai_review_threshold:
        decision_status = "needs_review"
        final_candidate_id = selected.id
    elif bank.has_deterministic_candidate:
        # AI selection scored below review threshold; preserve deterministic candidate untouched.
        decision_status = "needs_review"
        final_candidate_id = None
    else:
        decision_status = "unmatched"
        final_candidate_id = None

    return AIAdvisoryDecision(
        bank_line_id=bank.id,
        selected_candidate_id=final_candidate_id,
        decision_status=decision_status,
        backend_confidence_score=backend_score,
        model_confidence_score=validated.model_confidence_score,
        evidence={
            "stage": "stage_4_ai",
            "advisory_only": True,
            "human_confirmation_required": True,
            "ai_selected_candidate_id": selected.id,
            "candidate_ids_supplied": candidate_ids,
            "model_identifier": validated.model_identifier,
            "prompt_version": prompt_version,
            "model_confidence_score": float(validated.model_confidence_score),
            "backend_confidence_score": float(backend_score),
            "backend_score_breakdown": {
                "amount_and_direction_pts": amount_pts,
                "date_proximity_pts": round(date_pts, 2),
                "deterministic_text_pts": round(text_pts, 2),
                "account_stream_pts": account_pts,
                "bounded_ai_advisory_pts": round(advisory_pts, 2),
                "ambiguity_or_uncertainty_capped": has_close_competitor or has_uncertainty_flags,
            },
            "ai_explanation": validated.explanation,
            "ai_supporting_evidence": validated.supporting_evidence,
            "ai_uncertainty_flags": validated.uncertainty_flags,
            "date_delta_days": selected.date_delta_days,
            "rapidfuzz_score": selected.deterministic_fuzzy_score,
            "account_stream_matched": selected.account_stream_matched,
        },
    )


def resolve_competing_ai_ledger_suggestions(
    decisions: list[AIAdvisoryDecision],
    *,
    already_suggested_ledger_map: dict[str, set[str]] | None = None,
    ai_suggested_threshold: Decimal = DEFAULT_AI_SUGGESTED_THRESHOLD,
) -> tuple[list[AIAdvisoryDecision], set[str]]:
    """Prevent multiple unresolved bank lines from claiming the same LedgerEntry as `ai_suggested`.

    When 2+ distinct bank lines (within this batch or combined with existing open `ai_suggested`
    records) select the same `ledger_entry_id`:
    - Every competing suggestion is downgraded from `ai_suggested` to `needs_review`.
    - Each affected decision's score is capped below `ai_suggested_threshold` (`threshold - 5.00`).
    - Explicit conflict flags, competing bank IDs, and conflict explanation notes are attached.

    Returns `(resolved_decisions, conflicted_ledger_ids)`.
    """
    proposers_by_ledger: dict[str, set[str]] = {}
    for ledger_id, bank_ids in (already_suggested_ledger_map or {}).items():
        if bank_ids:
            proposers_by_ledger.setdefault(ledger_id, set()).update(bank_ids)

    for decision in decisions:
        if decision.selected_candidate_id is not None and decision.decision_status in (
            "ai_suggested",
            "needs_review",
        ):
            proposers_by_ledger.setdefault(decision.selected_candidate_id, set()).add(
                decision.bank_line_id
            )

    conflicted_ledger_ids = {
        ledger_id for ledger_id, bank_ids in proposers_by_ledger.items() if len(bank_ids) > 1
    }
    if not conflicted_ledger_ids:
        return list(decisions), set()

    conflict_cap = max(Decimal("0.00"), ai_suggested_threshold - Decimal("5.00"))
    resolved: list[AIAdvisoryDecision] = []
    for decision in decisions:
        selected_ledger_id = decision.selected_candidate_id
        if selected_ledger_id is None or selected_ledger_id not in conflicted_ledger_ids:
            resolved.append(decision)
            continue

        all_bank_ids = sorted(proposers_by_ledger[selected_ledger_id])
        competing_ids = [bid for bid in all_bank_ids if bid != decision.bank_line_id]
        conflict_flag = (
            f"Competing AI suggestion: {len(all_bank_ids)} unresolved bank lines proposed ledger entry {selected_ledger_id}."
        )
        conflict_note = (
            f"[Conflict Detected: {len(all_bank_ids)} unresolved bank lines proposed this ledger entry; "
            "downgraded to needs_review for human selection.]"
        )

        # Cap score strictly below ai_suggested_threshold without increasing already-lower scores.
        penalized_raw = min(decision.backend_confidence_score, conflict_cap)
        if decision.decision_status == "ai_suggested":
            penalized_raw = min(
                max(Decimal("0.00"), decision.backend_confidence_score - Decimal("12.00")),
                conflict_cap,
            )

        existing_evidence = dict(decision.evidence)
        existing_flags = [
            f for f in existing_evidence.get("ai_uncertainty_flags", []) if isinstance(f, str)
        ]
        if conflict_flag not in existing_flags:
            existing_flags.append(conflict_flag)

        base_explanation = str(existing_evidence.get("ai_explanation") or "").strip()
        if conflict_note not in base_explanation:
            updated_explanation = f"{base_explanation} {conflict_note}".strip()
        else:
            updated_explanation = base_explanation

        breakdown = dict(existing_evidence.get("backend_score_breakdown") or {})
        breakdown["competing_ledger_conflict_capped"] = True
        existing_evidence.update(
            {
                "backend_confidence_score": float(penalized_raw),
                "backend_score_breakdown": breakdown,
                "ai_uncertainty_flags": existing_flags,
                "ai_explanation": updated_explanation[:1000],
                "competing_ledger_conflict": True,
                "competing_bank_line_ids": competing_ids,
            }
        )

        resolved.append(
            replace(
                decision,
                decision_status="needs_review",
                backend_confidence_score=penalized_raw,
                evidence=existing_evidence,
            )
        )

    return resolved, conflicted_ledger_ids
