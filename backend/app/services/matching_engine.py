from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any, Literal

from app.services.currency_policy import (
    UNKNOWN_CURRENCY,
    check_currency_compatibility,
    normalize_currency_code,
)
from app.services.normalization import normalize_account_stream

_rapidfuzz_fuzz: Any
try:
    from rapidfuzz import fuzz as _rapidfuzz_fuzz  # type: ignore[import-not-found]

    RAPIDFUZZ_AVAILABLE = True
except ImportError:  # pragma: no cover - fallback only when pip deps absent (e.g. sandbox)
    _rapidfuzz_fuzz = None
    RAPIDFUZZ_AVAILABLE = False

DirectionLiteral = Literal["credit", "debit"]
MatchStageLiteral = Literal["stage_1_exact", "stage_2_amount_date", "stage_3_fuzzy"]
MatchStatusLiteral = Literal["auto_matched", "needs_review", "unmatched"]

_REF_TOKEN_RE = re.compile(
    r"\b(?:inv|invoice|bill|po|ref|check|chk|ord|tx|doc)[-#:\s]*([a-z0-9]{2,20})\b",
    re.IGNORECASE,
)
_ALNUM_RE = re.compile(r"[^a-z0-9]")
_DIGITS_RE = re.compile(r"\d+")


@dataclass(frozen=True)
class MatchingConfig:
    date_window_days: int = 5
    fuzzy_threshold: Decimal = Decimal("82.00")
    auto_match_threshold: Decimal = Decimal("92.00")
    ambiguity_gap_threshold: Decimal = Decimal("10.00")
    stage1_max_date_delta_days: int = 7
    stage3_extra_date_days: int = 2


@dataclass(frozen=True)
class BankCandidateInput:
    id: str
    account_identifier: str | None
    external_tx_id: str | None
    tx_date: date
    description_raw: str
    description_normalized: str
    amount: Decimal
    direction: DirectionLiteral
    reference_number: str | None
    currency: str | None = None


@dataclass(frozen=True)
class LedgerCandidateInput:
    id: str
    account_identifier: str | None
    entry_identifier: str
    invoice_reference: str | None
    counterparty_name: str
    counterparty_normalized: str
    tx_date: date
    amount: Decimal
    direction: DirectionLiteral
    payment_status: str = "open"
    currency: str | None = None


@dataclass(frozen=True)
class CandidateEvaluation:
    bank_line_id: str
    ledger_entry_id: str
    stage: MatchStageLiteral
    confidence_score: Decimal
    evidence: dict[str, Any]


@dataclass(frozen=True)
class MatchDecision:
    bank_line_id: str
    ledger_entry_id: str | None
    match_stage: MatchStageLiteral
    status: MatchStatusLiteral
    confidence_score: Decimal
    evidence: dict[str, Any]


@dataclass(frozen=True)
class BankCandidateObservability:
    bank_line_id: str
    relevant_stage: MatchStageLiteral
    pre_consumption_candidate_ids: tuple[str, ...]
    post_filter_candidate_ids: tuple[str, ...]
    truncated_candidate_ids: tuple[str, ...]


@dataclass(frozen=True)
class MatchingPerformanceTelemetry:
    """Opt-in evaluation telemetry capturing per-stage timing and work counters."""

    candidate_retrieval_ms: float
    stage_1_ms: float
    stage_2_ms: float
    stage_3_ms: float
    waterfall_selection_ms: float
    total_engine_ms: float
    bucket_lookups: int
    total_ledger_buckets: int
    max_bucket_size: int
    avg_bucket_size: float
    bucket_pairs_scanned: int
    pair_evaluations: int
    fuzzy_similarity_calls: int
    fuzzy_non_trivial_kernel_calls: int
    fuzzy_calls_beyond_date_window: int
    rejected_pair_skips: int
    currency_gate_rejections: int
    financial_stream_rejections: int
    identifier_conflict_rejections: int
    date_gate_rejections: int
    stage_1_evaluations: int
    stage_2_evaluations: int
    stage_3_evaluations: int
    fuzzy_backend: str


@dataclass(frozen=True)
class MatchingEngineResult:
    decisions: list[MatchDecision]
    total_processed: int
    auto_matched_count: int
    review_count: int
    unmatched_count: int
    duration_ms: int
    fuzzy_backend: str = field(default="rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback")
    evaluation_observability: dict[str, BankCandidateObservability] | None = None
    performance_telemetry: MatchingPerformanceTelemetry | None = None


def _norm_id(value: str | None) -> str:
    if not value:
        return ""
    return _ALNUM_RE.sub("", value.strip().lower())


def _digits_signature(value: str | None) -> str:
    if not value:
        return ""
    return "".join(_DIGITS_RE.findall(value))


def _extract_desc_ref_tokens(description_raw: str) -> set[str]:
    tokens: set[str] = set()
    for match in _REF_TOKEN_RE.finditer(description_raw):
        full = _norm_id(match.group(0))
        code = _norm_id(match.group(1))
        if len(full) >= 4:
            tokens.add(full)
        if len(code) >= 3:
            tokens.add(code)
    return tokens


def compute_fuzzy_similarity(text_a: str, text_b: str) -> tuple[float, dict[str, float]]:
    """Compute composite text similarity normalized to [0.0, 100.0].

    Uses RapidFuzz C-extensions in production when installed. Falls back to a
    pure-Python difflib.SequenceMatcher approximation only when RapidFuzz is
    absent (e.g. dependency-free sandbox); the fallback is NOT numerically
    identical to RapidFuzz and is explicitly flagged via `fuzzy_backend`.
    """
    a = text_a.strip().lower()
    b = text_b.strip().lower()
    if not a or not b:
        return 0.0, {"token_sort_ratio": 0.0, "token_set_ratio": 0.0, "wratio": 0.0}
    if a == b:
        return 100.0, {"token_sort_ratio": 100.0, "token_set_ratio": 100.0, "wratio": 100.0}

    if _rapidfuzz_fuzz is not None:
        token_sort = float(_rapidfuzz_fuzz.token_sort_ratio(a, b))
        token_set = float(_rapidfuzz_fuzz.token_set_ratio(a, b))
        wratio = float(_rapidfuzz_fuzz.WRatio(a, b))
    else:
        raw_tokens_a = sorted(a.split())
        raw_tokens_b = sorted(b.split())
        sort_a = " ".join(raw_tokens_a)
        sort_b = " ".join(raw_tokens_b)
        token_sort = SequenceMatcher(None, sort_a, sort_b).ratio() * 100.0

        set_a = set(raw_tokens_a)
        set_b = set(raw_tokens_b)
        inter = sorted(set_a & set_b)
        diff_a = sorted(set_a - set_b)
        diff_b = sorted(set_b - set_a)
        t_inter = " ".join(inter)
        t_comb_a = " ".join(inter + diff_a).strip()
        t_comb_b = " ".join(inter + diff_b).strip()
        set_scores = [
            SequenceMatcher(None, t_inter, t_comb_a).ratio() * 100.0 if t_inter else 0.0,
            SequenceMatcher(None, t_inter, t_comb_b).ratio() * 100.0 if t_inter else 0.0,
            SequenceMatcher(None, t_comb_a, t_comb_b).ratio() * 100.0,
        ]
        token_set = max(set_scores)
        direct = SequenceMatcher(None, a, b).ratio() * 100.0
        wratio = max(direct, token_sort * 0.95, token_set * 0.95)

    # Weighted blend rewards full token order while remaining tolerant of merchant prefixes.
    composite = round(min(100.0, max(0.0, 0.45 * token_sort + 0.35 * token_set + 0.20 * wratio)), 2)
    return composite, {
        "token_sort_ratio": round(token_sort, 2),
        "token_set_ratio": round(token_set, 2),
        "wratio": round(wratio, 2),
    }


_DOC_PREFIX_STRIP_RE = re.compile(r"^(?:invoice|inv|bill|po|ref|check|chk|ord|tx|doc)")
_EXTERNAL_ID_PREFIXES = frozenset(
    {"tx", "txn", "ext", "fitid", "bank", "ach", "wire", "stripe", "pp", "pay"}
)
_ALPHA_PREFIX_RE = re.compile(r"^([a-z]+)")


def _strip_doc_prefix(norm_id: str) -> str:
    stripped = _DOC_PREFIX_STRIP_RE.sub("", norm_id)
    return stripped if len(stripped) >= 3 else norm_id


def _external_id_conflicts(raw_bank_ext: str | None, raw_ledger_entry: str | None) -> bool:
    """Detect conflicting external transaction IDs within the same prefix namespace.

    Known Phase 3 limitation: Without an explicit per-source `id_namespace` column on
    Statement imports, conflict detection uses a narrow prefix heuristic. Unrelated
    numeric IDs (e.g. bank '1001' vs ledger '5002') and distinct system namespaces
    (e.g. 'TX-2' vs 'LED-2' or 'TX-101' vs 'EXT-202') are NOT treated as conflicts.
    """
    b_ext = _norm_id(raw_bank_ext)
    l_entry = _norm_id(raw_ledger_entry)
    if not b_ext or not l_entry or b_ext == l_entry:
        return False

    b_prefix_match = _ALPHA_PREFIX_RE.match(b_ext)
    l_prefix_match = _ALPHA_PREFIX_RE.match(l_entry)
    b_prefix = b_prefix_match.group(1) if b_prefix_match else ""
    l_prefix = l_prefix_match.group(1) if l_prefix_match else ""

    return bool(b_prefix) and b_prefix == l_prefix and b_prefix in _EXTERNAL_ID_PREFIXES


def _check_identifier_relationship(
    bank: BankCandidateInput,
    ledger: LedgerCandidateInput,
) -> tuple[str | None, bool, float]:
    """Inspect explicit IDs and references.

    Returns `(exact_match_kind, has_identifier_conflict, ref_fuzzy_score)`.
    Explicit identifier conflicts are hard blockers that fuzzy text similarity cannot override.
    """
    b_ext = _norm_id(bank.external_tx_id)
    b_ref = _norm_id(bank.reference_number)
    b_desc_tokens = _extract_desc_ref_tokens(bank.description_raw)

    l_entry = _norm_id(ledger.entry_identifier)
    l_inv = _norm_id(ledger.invoice_reference)

    # 1. Explicit external_tx_id vs entry_identifier / invoice_reference
    if b_ext and ((l_entry and b_ext == l_entry) or (l_inv and b_ext == l_inv)):
        # If both reference fields are also present and explicitly disagree, reject as conflict.
        if b_ref and l_inv and _strip_doc_prefix(b_ref) != _strip_doc_prefix(l_inv):
            return None, True, 0.0
        return "external_tx_id_exact", False, 100.0

    if _external_id_conflicts(bank.external_tx_id, ledger.entry_identifier):
        return None, True, 0.0

    # 2. Explicit reference_number vs invoice_reference / entry_identifier
    if b_ref and l_inv:
        b_core = _strip_doc_prefix(b_ref)
        l_core = _strip_doc_prefix(l_inv)
        if b_ref == l_inv or (b_core and b_core == l_core):
            return "reference_number_exact", False, 100.0
        ref_fuzzy, _ = compute_fuzzy_similarity(
            bank.reference_number or "", ledger.invoice_reference or ""
        )
        return None, True, ref_fuzzy

    if b_ref and l_entry and b_ref == l_entry:
        return "reference_number_exact", False, 100.0

    # 3. Description reference tokens vs invoice_reference / entry_identifier
    if l_inv:
        l_core = _strip_doc_prefix(l_inv)
        if l_inv in b_desc_tokens or (l_core and l_core in b_desc_tokens):
            return "description_invoice_token_exact", False, 100.0
        # If the bank description explicitly cites an invoice/reference token, conflict if none match l_inv.
        if b_desc_tokens:
            return None, True, 0.0

    if l_entry and l_entry in b_desc_tokens:
        return "description_entry_token_exact", False, 100.0

    return None, False, 0.0


def _passes_financial_and_stream_gates(
    bank: BankCandidateInput,
    ledger: LedgerCandidateInput,
) -> tuple[bool, str | None, bool]:
    """Enforce exact currency, signed amount, direction, and account-stream compatibility."""
    currency_res = check_currency_compatibility(bank.currency, ledger.currency)
    if not currency_res.compatible:
        return False, currency_res.exclusion_reason, False
    if bank.amount != ledger.amount:
        return False, "signed_amount_mismatch", False
    if bank.direction != ledger.direction:
        return False, "direction_mismatch", False

    b_acct = normalize_account_stream(bank.account_identifier)
    l_acct = normalize_account_stream(ledger.account_identifier)
    if b_acct and l_acct:
        if b_acct != l_acct:
            return False, "account_stream_mismatch", False
        return True, None, True

    return True, None, False


def _evaluate_pair(
    bank: BankCandidateInput,
    ledger: LedgerCandidateInput,
    config: MatchingConfig,
) -> CandidateEvaluation | None:
    compatible, _, account_matched = _passes_financial_and_stream_gates(bank, ledger)
    if not compatible:
        return None

    exact_kind, id_conflict, ref_fuzzy = _check_identifier_relationship(bank, ledger)
    if id_conflict:
        return None

    date_delta = abs((bank.tx_date - ledger.tx_date).days)
    text_score, text_breakdown = compute_fuzzy_similarity(
        bank.description_normalized,
        ledger.counterparty_normalized,
    )

    # --- Stage 1: Exact Identifier + Signed Financial Match ---
    if exact_kind is not None:
        base_by_kind = {
            "external_tx_id_exact": 100.0,
            "reference_number_exact": 99.0,
            "description_invoice_token_exact": 97.5,
            "description_entry_token_exact": 97.0,
        }
        base = base_by_kind[exact_kind]
        date_anomaly = date_delta > config.stage1_max_date_delta_days
        if date_anomaly:
            # Flag stale or unexpected date differences for human review.
            score = min(84.0, float(config.auto_match_threshold) - 8.0)
        else:
            score = max(93.0, base - (0.5 * date_delta))
            if account_matched:
                score = min(100.0, score + 0.5)

        return CandidateEvaluation(
            bank_line_id=bank.id,
            ledger_entry_id=ledger.id,
            stage="stage_1_exact",
            confidence_score=Decimal(f"{score:.2f}"),
            evidence={
                "stage": "stage_1_exact",
                "amount_exact_match": True,
                "signed_amount": str(bank.amount),
                "direction": bank.direction,
                "currency": normalize_currency_code(bank.currency),
                "currency_matched": True,
                "date_delta_days": date_delta,
                "date_anomaly": date_anomaly,
                "identifier_match_type": exact_kind,
                "account_stream_matched": account_matched,
                "rapidfuzz_score": text_score,
                "rapidfuzz_breakdown": text_breakdown,
                "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            },
        )

    # --- Stage 2 & Stage 3 Date Gate ---
    max_stage3_days = config.date_window_days + config.stage3_extra_date_days
    if date_delta > max_stage3_days:
        return None

    fuzzy_floor = float(config.fuzzy_threshold)
    exact_normalized_name = (
        bool(bank.description_normalized)
        and bank.description_normalized == ledger.counterparty_normalized
    )
    effective_fuzzy = max(text_score, ref_fuzzy)

    # --- Stage 2: Amount + Date Window (Exact counterparty or pure amount+date candidate) ---
    if date_delta <= config.date_window_days and (
        exact_normalized_name or effective_fuzzy < fuzzy_floor
    ):
        date_factor = max(0.0, 1.0 - (date_delta / max(1, config.date_window_days + 1)))
        amount_pts = 48.0
        date_pts = 12.0 * date_factor
        counterparty_pts = 36.0 * (text_score / 100.0)
        account_pts = 2.0 if account_matched else 0.0
        raw_score = min(96.0, amount_pts + date_pts + counterparty_pts + account_pts)

        # Without reference or counterparty alignment, never exceed auto_match_threshold.
        if not exact_normalized_name and text_score < fuzzy_floor:
            raw_score = min(raw_score, float(config.auto_match_threshold) - 12.0)

        return CandidateEvaluation(
            bank_line_id=bank.id,
            ledger_entry_id=ledger.id,
            stage="stage_2_amount_date",
            confidence_score=Decimal(f"{raw_score:.2f}"),
            evidence={
                "stage": "stage_2_amount_date",
                "amount_exact_match": True,
                "signed_amount": str(bank.amount),
                "direction": bank.direction,
                "currency": normalize_currency_code(bank.currency),
                "currency_matched": True,
                "date_delta_days": date_delta,
                "date_window_days": config.date_window_days,
                "exact_normalized_counterparty": exact_normalized_name,
                "identifier_match_type": "none",
                "account_stream_matched": account_matched,
                "rapidfuzz_score": text_score,
                "reference_fuzzy_score": ref_fuzzy,
                "rapidfuzz_breakdown": text_breakdown,
                "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            },
        )

    # --- Stage 3: RapidFuzz Merchant / Counterparty / Reference Variations ---
    if effective_fuzzy >= fuzzy_floor:
        date_factor = max(0.0, 1.0 - (date_delta / max(1, max_stage3_days + 1)))
        amount_pts = 35.0
        date_pts = 20.0 * date_factor
        fuzzy_pts = 37.0 * (effective_fuzzy / 100.0)
        account_pts = 2.5 if account_matched else 0.0
        raw_score = min(94.5, amount_pts + date_pts + fuzzy_pts + account_pts)
        # If posting date fell outside primary date_window_days, keep in human review.
        if date_delta > config.date_window_days:
            raw_score = min(raw_score, float(config.auto_match_threshold) - 3.0)

        return CandidateEvaluation(
            bank_line_id=bank.id,
            ledger_entry_id=ledger.id,
            stage="stage_3_fuzzy",
            confidence_score=Decimal(f"{raw_score:.2f}"),
            evidence={
                "stage": "stage_3_fuzzy",
                "amount_exact_match": True,
                "signed_amount": str(bank.amount),
                "direction": bank.direction,
                "currency": normalize_currency_code(bank.currency),
                "currency_matched": True,
                "date_delta_days": date_delta,
                "date_window_days": config.date_window_days,
                "identifier_match_type": "fuzzy_reference" if ref_fuzzy >= fuzzy_floor else "none",
                "account_stream_matched": account_matched,
                "rapidfuzz_score": text_score,
                "reference_fuzzy_score": ref_fuzzy,
                "rapidfuzz_breakdown": text_breakdown,
                "fuzzy_threshold": str(config.fuzzy_threshold),
                "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            },
        )

    return None


def _stage_rank(stage: MatchStageLiteral) -> int:
    return {"stage_1_exact": 1, "stage_2_amount_date": 2, "stage_3_fuzzy": 3}[stage]


@dataclass
class _PerformanceCounters:
    candidate_retrieval_ns: int = 0
    stage_1_ns: int = 0
    stage_2_ns: int = 0
    stage_3_ns: int = 0
    waterfall_selection_ns: int = 0
    bucket_lookups: int = 0
    total_ledger_buckets: int = 0
    max_bucket_size: int = 0
    sum_bucket_size: int = 0
    bucket_pairs_scanned: int = 0
    pair_evaluations: int = 0
    fuzzy_similarity_calls: int = 0
    fuzzy_non_trivial_kernel_calls: int = 0
    fuzzy_calls_beyond_date_window: int = 0
    rejected_pair_skips: int = 0
    currency_gate_rejections: int = 0
    financial_stream_rejections: int = 0
    identifier_conflict_rejections: int = 0
    date_gate_rejections: int = 0
    stage_1_evaluations: int = 0
    stage_2_evaluations: int = 0
    stage_3_evaluations: int = 0


def _evaluate_pair_with_telemetry(
    bank: BankCandidateInput,
    ledger: LedgerCandidateInput,
    config: MatchingConfig,
    counters: _PerformanceCounters,
) -> CandidateEvaluation | None:
    """Exact mirror of `_evaluate_pair` used only when `include_performance_telemetry=True`."""
    t_pair_start = time.perf_counter_ns()
    counters.pair_evaluations += 1

    compatible, _, account_matched = _passes_financial_and_stream_gates(bank, ledger)
    if not compatible:
        counters.financial_stream_rejections += 1
        counters.candidate_retrieval_ns += time.perf_counter_ns() - t_pair_start
        return None

    exact_kind, id_conflict, ref_fuzzy = _check_identifier_relationship(bank, ledger)
    b_ref = _norm_id(bank.reference_number)
    l_inv = _norm_id(ledger.invoice_reference)
    if id_conflict:
        if b_ref and l_inv and _strip_doc_prefix(b_ref) != _strip_doc_prefix(l_inv):
            # Verify whether branch 2 (reference_number vs invoice_reference mismatch) executed
            b_ext = _norm_id(bank.external_tx_id)
            l_entry = _norm_id(ledger.entry_identifier)
            ext_hit = bool(b_ext and ((l_entry and b_ext == l_entry) or (l_inv and b_ext == l_inv)))
            if not ext_hit and not _external_id_conflicts(bank.external_tx_id, ledger.entry_identifier):
                counters.fuzzy_similarity_calls += 1
                ra = (bank.reference_number or "").strip().lower()
                rb = (ledger.invoice_reference or "").strip().lower()
                if ra and rb and ra != rb:
                    counters.fuzzy_non_trivial_kernel_calls += 1
        counters.identifier_conflict_rejections += 1
        counters.stage_1_ns += time.perf_counter_ns() - t_pair_start
        return None

    t_post_id = time.perf_counter_ns()
    date_delta = abs((bank.tx_date - ledger.tx_date).days)
    text_score, text_breakdown = compute_fuzzy_similarity(
        bank.description_normalized,
        ledger.counterparty_normalized,
    )
    counters.fuzzy_similarity_calls += 1
    ta = bank.description_normalized.strip().lower()
    tb = ledger.counterparty_normalized.strip().lower()
    if ta and tb and ta != tb:
        counters.fuzzy_non_trivial_kernel_calls += 1

    if exact_kind is not None:
        base_by_kind = {
            "external_tx_id_exact": 100.0,
            "reference_number_exact": 99.0,
            "description_invoice_token_exact": 97.5,
            "description_entry_token_exact": 97.0,
        }
        base = base_by_kind[exact_kind]
        date_anomaly = date_delta > config.stage1_max_date_delta_days
        if date_anomaly:
            score = min(84.0, float(config.auto_match_threshold) - 8.0)
        else:
            score = max(93.0, base - (0.5 * date_delta))
            if account_matched:
                score = min(100.0, score + 0.5)

        res = CandidateEvaluation(
            bank_line_id=bank.id,
            ledger_entry_id=ledger.id,
            stage="stage_1_exact",
            confidence_score=Decimal(f"{score:.2f}"),
            evidence={
                "stage": "stage_1_exact",
                "amount_exact_match": True,
                "signed_amount": str(bank.amount),
                "direction": bank.direction,
                "currency": normalize_currency_code(bank.currency),
                "currency_matched": True,
                "date_delta_days": date_delta,
                "date_anomaly": date_anomaly,
                "identifier_match_type": exact_kind,
                "account_stream_matched": account_matched,
                "rapidfuzz_score": text_score,
                "rapidfuzz_breakdown": text_breakdown,
                "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            },
        )
        counters.stage_1_evaluations += 1
        counters.stage_1_ns += time.perf_counter_ns() - t_pair_start
        return res

    counters.stage_1_ns += t_post_id - t_pair_start

    max_stage3_days = config.date_window_days + config.stage3_extra_date_days
    if date_delta > max_stage3_days:
        counters.date_gate_rejections += 1
        counters.fuzzy_calls_beyond_date_window += 1
        counters.stage_3_ns += time.perf_counter_ns() - t_post_id
        return None

    fuzzy_floor = float(config.fuzzy_threshold)
    exact_normalized_name = (
        bool(bank.description_normalized)
        and bank.description_normalized == ledger.counterparty_normalized
    )
    effective_fuzzy = max(text_score, ref_fuzzy)

    if date_delta <= config.date_window_days and (
        exact_normalized_name or effective_fuzzy < fuzzy_floor
    ):
        date_factor = max(0.0, 1.0 - (date_delta / max(1, config.date_window_days + 1)))
        amount_pts = 48.0
        date_pts = 12.0 * date_factor
        counterparty_pts = 36.0 * (text_score / 100.0)
        account_pts = 2.0 if account_matched else 0.0
        raw_score = min(96.0, amount_pts + date_pts + counterparty_pts + account_pts)

        if not exact_normalized_name and text_score < fuzzy_floor:
            raw_score = min(raw_score, float(config.auto_match_threshold) - 12.0)

        res = CandidateEvaluation(
            bank_line_id=bank.id,
            ledger_entry_id=ledger.id,
            stage="stage_2_amount_date",
            confidence_score=Decimal(f"{raw_score:.2f}"),
            evidence={
                "stage": "stage_2_amount_date",
                "amount_exact_match": True,
                "signed_amount": str(bank.amount),
                "direction": bank.direction,
                "currency": normalize_currency_code(bank.currency),
                "currency_matched": True,
                "date_delta_days": date_delta,
                "date_window_days": config.date_window_days,
                "exact_normalized_counterparty": exact_normalized_name,
                "identifier_match_type": "none",
                "account_stream_matched": account_matched,
                "rapidfuzz_score": text_score,
                "reference_fuzzy_score": ref_fuzzy,
                "rapidfuzz_breakdown": text_breakdown,
                "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            },
        )
        counters.stage_2_evaluations += 1
        counters.stage_2_ns += time.perf_counter_ns() - t_post_id
        return res

    if effective_fuzzy >= fuzzy_floor:
        date_factor = max(0.0, 1.0 - (date_delta / max(1, max_stage3_days + 1)))
        amount_pts = 35.0
        date_pts = 20.0 * date_factor
        fuzzy_pts = 37.0 * (effective_fuzzy / 100.0)
        account_pts = 2.5 if account_matched else 0.0
        raw_score = min(94.5, amount_pts + date_pts + fuzzy_pts + account_pts)
        if date_delta > config.date_window_days:
            raw_score = min(raw_score, float(config.auto_match_threshold) - 3.0)

        res = CandidateEvaluation(
            bank_line_id=bank.id,
            ledger_entry_id=ledger.id,
            stage="stage_3_fuzzy",
            confidence_score=Decimal(f"{raw_score:.2f}"),
            evidence={
                "stage": "stage_3_fuzzy",
                "amount_exact_match": True,
                "signed_amount": str(bank.amount),
                "direction": bank.direction,
                "currency": normalize_currency_code(bank.currency),
                "currency_matched": True,
                "date_delta_days": date_delta,
                "date_window_days": config.date_window_days,
                "identifier_match_type": "fuzzy_reference" if ref_fuzzy >= fuzzy_floor else "none",
                "account_stream_matched": account_matched,
                "rapidfuzz_score": text_score,
                "reference_fuzzy_score": ref_fuzzy,
                "rapidfuzz_breakdown": text_breakdown,
                "fuzzy_threshold": str(config.fuzzy_threshold),
                "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            },
        )
        counters.stage_3_evaluations += 1
        counters.stage_3_ns += time.perf_counter_ns() - t_post_id
        return res

    counters.stage_3_ns += time.perf_counter_ns() - t_post_id
    return None


def run_deterministic_matching(
    bank_lines: list[BankCandidateInput],
    ledger_entries: list[LedgerCandidateInput],
    *,
    config: MatchingConfig | None = None,
    rejected_pairs: set[tuple[str, str]] | None = None,
    include_evaluation_observability: bool = False,
    include_performance_telemetry: bool = False,
) -> MatchingEngineResult:
    """Execute deterministic Stages 1-3 reconciliation with strict 1-to-1 matching.

    Guarantees:
    - Never matches across different or UNKNOWN ISO 4217 currencies (no FX conversion).
    - Never matches opposite-signed amounts or mismatched debit/credit directions.
    - Never matches across conflicting explicit account streams or conflicting reference IDs.
    - Never re-proposes previously human-rejected `(bank_line_id, ledger_entry_id)` pairs.
    - Never auto-matches ambiguous candidates with insufficient confidence separation.
    """
    started = time.perf_counter()
    started_ns = time.perf_counter_ns() if include_performance_telemetry else 0
    counters = _PerformanceCounters() if include_performance_telemetry else None
    cfg = config or MatchingConfig()
    rejected = rejected_pairs or set()

    # Pre-index ledger entries by (signed_amount, direction) for fast O(N) candidate lookup.
    t_ret_start = time.perf_counter_ns() if counters is not None else 0
    ledger_buckets: dict[tuple[Decimal, DirectionLiteral], list[LedgerCandidateInput]] = {}
    for entry in ledger_entries:
        ledger_buckets.setdefault((entry.amount, entry.direction), []).append(entry)

    evaluations_by_bank: dict[str, list[CandidateEvaluation]] = {b.id: [] for b in bank_lines}
    evaluations_by_ledger: dict[str, list[CandidateEvaluation]] = {entry.id: [] for entry in ledger_entries}
    currency_exclusions_by_bank: dict[str, set[str]] = {b.id: set() for b in bank_lines}
    all_evals: list[CandidateEvaluation] = []
    if counters is not None:
        counters.total_ledger_buckets = len(ledger_buckets)
        counters.candidate_retrieval_ns += time.perf_counter_ns() - t_ret_start

    for bank in bank_lines:
        t_bank_ret = time.perf_counter_ns() if counters is not None else 0
        if normalize_currency_code(bank.currency) == UNKNOWN_CURRENCY:
            currency_exclusions_by_bank[bank.id].add("currency_unknown")
        bucket = ledger_buckets.get((bank.amount, bank.direction), [])
        if counters is not None:
            counters.bucket_lookups += 1
            b_len = len(bucket)
            counters.sum_bucket_size += b_len
            if b_len > counters.max_bucket_size:
                counters.max_bucket_size = b_len
            counters.candidate_retrieval_ns += time.perf_counter_ns() - t_bank_ret
        for ledger in bucket:
            t_pair_ret = time.perf_counter_ns() if counters is not None else 0
            if counters is not None:
                counters.bucket_pairs_scanned += 1
            if (bank.id, ledger.id) in rejected:
                if counters is not None:
                    counters.rejected_pair_skips += 1
                    counters.candidate_retrieval_ns += time.perf_counter_ns() - t_pair_ret
                continue
            curr_res = check_currency_compatibility(bank.currency, ledger.currency)
            if not curr_res.compatible:
                if curr_res.exclusion_reason:
                    currency_exclusions_by_bank[bank.id].add(curr_res.exclusion_reason)
                if counters is not None:
                    counters.currency_gate_rejections += 1
                    counters.candidate_retrieval_ns += time.perf_counter_ns() - t_pair_ret
                continue
            if counters is not None:
                counters.candidate_retrieval_ns += time.perf_counter_ns() - t_pair_ret
                ev = _evaluate_pair_with_telemetry(bank, ledger, cfg, counters)
            else:
                ev = _evaluate_pair(bank, ledger, cfg)
            if ev is not None:
                evaluations_by_bank[bank.id].append(ev)
                evaluations_by_ledger[ledger.id].append(ev)
                all_evals.append(ev)

    t_waterfall_start = time.perf_counter_ns() if counters is not None else 0
    consumed_banks: set[str] = set()
    consumed_ledgers: set[str] = set()
    decisions: list[MatchDecision] = []
    post_filter_snapshot_by_bank: dict[str, list[CandidateEvaluation]] = {}

    def _bank_gap(ev: CandidateEvaluation, active_ledgers: set[str]) -> Decimal:
        competitors = [
            float(c.confidence_score)
            for c in evaluations_by_bank[ev.bank_line_id]
            if c.ledger_entry_id != ev.ledger_entry_id
            and c.ledger_entry_id not in active_ledgers
            and (ev.stage != "stage_1_exact" or c.stage == "stage_1_exact")
        ]
        if not competitors:
            return Decimal("100.00")
        return ev.confidence_score - Decimal(f"{max(competitors):.2f}")

    def _ledger_gap(ev: CandidateEvaluation, active_banks: set[str]) -> Decimal:
        competitors = [
            float(c.confidence_score)
            for c in evaluations_by_ledger[ev.ledger_entry_id]
            if c.bank_line_id != ev.bank_line_id
            and c.bank_line_id not in active_banks
            and (ev.stage != "stage_1_exact" or c.stage == "stage_1_exact")
        ]
        if not competitors:
            return Decimal("100.00")
        return ev.confidence_score - Decimal(f"{max(competitors):.2f}")

    # Pass 1-3 Waterfall: Assign unambiguous auto_matched pairs strictly 1-to-1.
    for stage_name in ("stage_1_exact", "stage_2_amount_date", "stage_3_fuzzy"):
        stage_evals = sorted(
            [e for e in all_evals if e.stage == stage_name],
            key=lambda e: (-float(e.confidence_score), e.bank_line_id, e.ledger_entry_id),
        )
        for ev in stage_evals:
            if ev.bank_line_id in consumed_banks or ev.ledger_entry_id in consumed_ledgers:
                continue
            if ev.confidence_score < cfg.auto_match_threshold:
                continue
            if stage_name == "stage_1_exact" and ev.evidence.get("date_anomaly"):
                continue

            b_gap = _bank_gap(ev, consumed_ledgers)
            l_gap = _ledger_gap(ev, consumed_banks)
            min_gap = min(b_gap, l_gap)

            if min_gap < cfg.ambiguity_gap_threshold:
                continue

            if include_evaluation_observability:
                post_filter_snapshot_by_bank[ev.bank_line_id] = sorted(
                    [
                        c
                        for c in evaluations_by_bank[ev.bank_line_id]
                        if c.ledger_entry_id not in consumed_ledgers
                    ],
                    key=lambda e: (_stage_rank(e.stage), -float(e.confidence_score), e.ledger_entry_id),
                )

            consumed_banks.add(ev.bank_line_id)
            consumed_ledgers.add(ev.ledger_entry_id)
            enriched_evidence = {
                **ev.evidence,
                "ambiguity_gap": str(min_gap),
                "ambiguity_blocked": False,
                "auto_matched": True,
            }
            decisions.append(
                MatchDecision(
                    bank_line_id=ev.bank_line_id,
                    ledger_entry_id=ev.ledger_entry_id,
                    match_stage=ev.stage,
                    status="auto_matched",
                    confidence_score=ev.confidence_score,
                    evidence=enriched_evidence,
                )
            )

    # Pass 4: Queue best remaining candidates for human review or mark unmatched.
    for bank in bank_lines:
        if bank.id in consumed_banks:
            continue

        remaining_candidates = sorted(
            [
                c
                for c in evaluations_by_bank[bank.id]
                if c.ledger_entry_id not in consumed_ledgers
            ],
            key=lambda e: (_stage_rank(e.stage), -float(e.confidence_score), e.ledger_entry_id),
        )
        if include_evaluation_observability:
            post_filter_snapshot_by_bank[bank.id] = remaining_candidates

        if remaining_candidates:
            top = remaining_candidates[0]
            b_gap = _bank_gap(top, consumed_ledgers)
            l_gap = _ledger_gap(top, consumed_banks)
            min_gap = min(b_gap, l_gap)
            ambiguity_blocked = min_gap < cfg.ambiguity_gap_threshold

            competing_ledger_ids = [c.ledger_entry_id for c in remaining_candidates[:5]]
            competing_bank_ids = [
                c.bank_line_id
                for c in evaluations_by_ledger[top.ledger_entry_id]
                if c.bank_line_id != bank.id and c.bank_line_id not in consumed_banks
            ][:5]

            # Penalize confidence slightly when blocked by tie ambiguity so score reflects uncertainty.
            adjusted_score = top.confidence_score
            if ambiguity_blocked and adjusted_score >= cfg.auto_match_threshold:
                adjusted_score = max(Decimal("50.00"), cfg.auto_match_threshold - Decimal("4.00"))

            enriched_evidence = {
                **top.evidence,
                "ambiguity_gap": str(min_gap),
                "ambiguity_blocked": ambiguity_blocked,
                "auto_matched": False,
                "competing_ledger_candidates": competing_ledger_ids,
                "competing_bank_candidates": competing_bank_ids,
            }
            decisions.append(
                MatchDecision(
                    bank_line_id=bank.id,
                    ledger_entry_id=top.ledger_entry_id,
                    match_stage=top.stage,
                    status="needs_review",
                    confidence_score=adjusted_score,
                    evidence=enriched_evidence,
                )
            )
        else:
            exclusions = sorted(currency_exclusions_by_bank.get(bank.id, ()))
            unmatched_evidence: dict[str, Any] = {
                "stage": "stage_3_fuzzy",
                "auto_matched": False,
                "reason": (
                    "No ledger candidate passed currency, signed amount, direction, account, and date gates."
                    if exclusions
                    else "No ledger candidate passed signed amount, direction, account, and date gates."
                ),
                "fuzzy_backend": "rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
            }
            if exclusions:
                unmatched_evidence["currency"] = normalize_currency_code(bank.currency)
                unmatched_evidence["currency_blocked"] = True
                unmatched_evidence["currency_exclusion_reasons"] = exclusions
            decisions.append(
                MatchDecision(
                    bank_line_id=bank.id,
                    ledger_entry_id=None,
                    match_stage="stage_3_fuzzy",
                    status="unmatched",
                    confidence_score=Decimal("0.00"),
                    evidence=unmatched_evidence,
                )
            )

    if counters is not None:
        counters.waterfall_selection_ns = time.perf_counter_ns() - t_waterfall_start

    duration_ms = int((time.perf_counter() - started) * 1000)
    auto_count = sum(1 for d in decisions if d.status == "auto_matched")
    review_count = sum(1 for d in decisions if d.status == "needs_review")
    unmatched_count = sum(1 for d in decisions if d.status == "unmatched")

    observability_map: dict[str, BankCandidateObservability] | None = None
    if include_evaluation_observability:
        decision_by_bank = {d.bank_line_id: d for d in decisions}
        observability_map = {}
        for bank in bank_lines:
            pre_sorted = sorted(
                evaluations_by_bank[bank.id],
                key=lambda e: (_stage_rank(e.stage), -float(e.confidence_score), e.ledger_entry_id),
            )
            post_sorted = post_filter_snapshot_by_bank.get(bank.id, [])
            dec = decision_by_bank[bank.id]
            relevant_stage: MatchStageLiteral = (
                dec.match_stage
                if dec.ledger_entry_id is not None
                else (pre_sorted[0].stage if pre_sorted else dec.match_stage)
            )
            observability_map[bank.id] = BankCandidateObservability(
                bank_line_id=bank.id,
                relevant_stage=relevant_stage,
                pre_consumption_candidate_ids=tuple(c.ledger_entry_id for c in pre_sorted),
                post_filter_candidate_ids=tuple(c.ledger_entry_id for c in post_sorted),
                truncated_candidate_ids=tuple(c.ledger_entry_id for c in post_sorted[:5]),
            )

    perf_telemetry: MatchingPerformanceTelemetry | None = None
    if counters is not None:
        total_engine_ns = time.perf_counter_ns() - started_ns
        perf_telemetry = MatchingPerformanceTelemetry(
            candidate_retrieval_ms=round(counters.candidate_retrieval_ns / 1_000_000.0, 3),
            stage_1_ms=round(counters.stage_1_ns / 1_000_000.0, 3),
            stage_2_ms=round(counters.stage_2_ns / 1_000_000.0, 3),
            stage_3_ms=round(counters.stage_3_ns / 1_000_000.0, 3),
            waterfall_selection_ms=round(counters.waterfall_selection_ns / 1_000_000.0, 3),
            total_engine_ms=round(total_engine_ns / 1_000_000.0, 3),
            bucket_lookups=counters.bucket_lookups,
            total_ledger_buckets=counters.total_ledger_buckets,
            max_bucket_size=counters.max_bucket_size,
            avg_bucket_size=round(
                counters.sum_bucket_size / counters.bucket_lookups, 2
            )
            if counters.bucket_lookups
            else 0.0,
            bucket_pairs_scanned=counters.bucket_pairs_scanned,
            pair_evaluations=counters.pair_evaluations,
            fuzzy_similarity_calls=counters.fuzzy_similarity_calls,
            fuzzy_non_trivial_kernel_calls=counters.fuzzy_non_trivial_kernel_calls,
            fuzzy_calls_beyond_date_window=counters.fuzzy_calls_beyond_date_window,
            rejected_pair_skips=counters.rejected_pair_skips,
            currency_gate_rejections=counters.currency_gate_rejections,
            financial_stream_rejections=counters.financial_stream_rejections,
            identifier_conflict_rejections=counters.identifier_conflict_rejections,
            date_gate_rejections=counters.date_gate_rejections,
            stage_1_evaluations=counters.stage_1_evaluations,
            stage_2_evaluations=counters.stage_2_evaluations,
            stage_3_evaluations=counters.stage_3_evaluations,
            fuzzy_backend="rapidfuzz" if RAPIDFUZZ_AVAILABLE else "stdlib_fallback",
        )

    return MatchingEngineResult(
        decisions=decisions,
        total_processed=len(decisions),
        auto_matched_count=auto_count,
        review_count=review_count,
        unmatched_count=unmatched_count,
        duration_ms=duration_ms,
        evaluation_observability=observability_map,
        performance_telemetry=perf_telemetry,
    )
