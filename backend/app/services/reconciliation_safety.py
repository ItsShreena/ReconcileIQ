from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable, Literal

PaymentStatusLiteral = Literal["open", "partial", "paid"]

VALID_PAYMENT_STATUSES: frozenset[str] = frozenset({"open", "partial", "paid"})
PREVIOUS_PAYMENT_STATUS_KEY = "previous_ledger_payment_status"
PAYMENT_STATUS_AFTER_KEY = "payment_status_after_reconcile"
PAYMENT_STATUS_PRESERVED_KEY = "payment_status_preserved_on_mismatch"
LEGACY_FALLBACK_KEY = "legacy_payment_status_fallback"


@dataclass(frozen=True)
class PaymentTransitionResult:
    previous_payment_status: PaymentStatusLiteral | None
    target_payment_status: PaymentStatusLiteral
    exact_settlement: bool
    updated_evidence: dict[str, Any]


@dataclass(frozen=True)
class RejectionPaymentRestoreResult:
    release_ledger: bool
    restored_payment_status: PaymentStatusLiteral
    fallback_used: bool
    updated_evidence: dict[str, Any]


def normalize_payment_status(value: object) -> PaymentStatusLiteral | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if cleaned in VALID_PAYMENT_STATUSES:
        return cleaned  # type: ignore[return-value]
    return None


def is_exact_financial_settlement(
    *,
    bank_amount: Decimal,
    ledger_amount: Decimal,
    bank_direction: str,
    ledger_direction: str,
) -> bool:
    """True only when signed monetary amounts and transaction directions match exactly."""
    return bank_amount == ledger_amount and bank_direction == ledger_direction


def apply_reconciliation_payment_state(
    *,
    existing_evidence: dict[str, Any] | None,
    current_ledger_payment_status: str,
    bank_amount: Decimal,
    ledger_amount: Decimal,
    bank_direction: str,
    ledger_direction: str,
    match_already_active: bool = False,
) -> PaymentTransitionResult:
    """Compute conservative ledger payment_status transition and persist prior state in evidence.

    Invariants:
    - Never overwrites an already-recorded `previous_ledger_payment_status`.
    - For legacy `auto_matched`/`confirmed` rows lacking `previous_ledger_payment_status`, does not
      fabricate a prior state from an already-modified ledger entry.
    - Transitions `payment_status` to `paid` ONLY when signed amounts and directions match exactly.
    - Preserves `open`/`partial`/`paid` when amounts or directions differ.
    """
    evidence_copy: dict[str, Any] = dict(existing_evidence or {})
    saved_previous = normalize_payment_status(evidence_copy.get(PREVIOUS_PAYMENT_STATUS_KEY))

    if saved_previous is None and not match_already_active:
        saved_previous = normalize_payment_status(current_ledger_payment_status)

    exact_settlement = is_exact_financial_settlement(
        bank_amount=bank_amount,
        ledger_amount=ledger_amount,
        bank_direction=bank_direction,
        ledger_direction=ledger_direction,
    )

    current_normalized = normalize_payment_status(current_ledger_payment_status) or "open"
    if exact_settlement:
        target_status: PaymentStatusLiteral = "paid"
    else:
        target_status = saved_previous if saved_previous is not None else current_normalized

    if saved_previous is not None:
        evidence_copy[PREVIOUS_PAYMENT_STATUS_KEY] = saved_previous
    evidence_copy[PAYMENT_STATUS_AFTER_KEY] = target_status
    evidence_copy[PAYMENT_STATUS_PRESERVED_KEY] = not exact_settlement

    return PaymentTransitionResult(
        previous_payment_status=saved_previous,
        target_payment_status=target_status,
        exact_settlement=exact_settlement,
        updated_evidence=evidence_copy,
    )


def restore_payment_state_on_rejection(
    *,
    existing_evidence: dict[str, Any] | None,
    current_ledger_payment_status: str,
    previous_match_status: str,
) -> RejectionPaymentRestoreResult:
    """Determine ledger payment_status when rejecting a match.

    - Only active matches (`auto_matched`, `confirmed`) had reconciled the ledger entry.
    - When `previous_ledger_payment_status` exists in Match.evidence, restores it verbatim.
    - When missing (legacy Match rows created before evidence tracking), preserves the current
      payment_status rather than blindly resetting to `open`.
    """
    evidence_copy: dict[str, Any] = dict(existing_evidence or {})
    current_normalized = normalize_payment_status(current_ledger_payment_status) or "open"

    if previous_match_status not in ("auto_matched", "confirmed"):
        return RejectionPaymentRestoreResult(
            release_ledger=False,
            restored_payment_status=current_normalized,
            fallback_used=False,
            updated_evidence=evidence_copy,
        )

    saved_previous = normalize_payment_status(evidence_copy.get(PREVIOUS_PAYMENT_STATUS_KEY))
    if saved_previous is not None:
        evidence_copy["rejected_payment_status_restored"] = saved_previous
        return RejectionPaymentRestoreResult(
            release_ledger=True,
            restored_payment_status=saved_previous,
            fallback_used=False,
            updated_evidence=evidence_copy,
        )

    evidence_copy["rejected_payment_status_restored"] = current_normalized
    evidence_copy[LEGACY_FALLBACK_KEY] = "preserved_current_missing_previous_status"
    return RejectionPaymentRestoreResult(
        release_ledger=True,
        restored_payment_status=current_normalized,
        fallback_used=True,
        updated_evidence=evidence_copy,
    )


def sorted_uuid_list(ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    """Deduplicate and sort UUIDs in canonical ascending string/UUID order."""
    return sorted(set(ids), key=str)


def plan_bank_lock_ids(
    primary_bank_id: uuid.UUID,
    discovered_competing_bank_ids: Iterable[uuid.UUID],
) -> list[uuid.UUID]:
    """Combine primary and competing bank line IDs and sort ascending for deadlock-free locking."""
    return sorted_uuid_list([primary_bank_id, *discovered_competing_bank_ids])


def find_unseen_competing_bank_ids(
    locked_bank_ids: set[uuid.UUID],
    primary_bank_id: uuid.UUID,
    related_competing_bank_ids: Iterable[uuid.UUID],
) -> list[uuid.UUID]:
    """Return sorted competing bank line IDs discovered after locking that were not locked upfront."""
    unseen = [
        bid
        for bid in related_competing_bank_ids
        if bid != primary_bank_id and bid not in locked_bank_ids
    ]
    return sorted_uuid_list(unseen)
