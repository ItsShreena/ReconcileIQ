"""Deterministic Stage 4 mock Gemini adapter (Phase 6D.2).

Conforms to ReconcileIQ's production `GeminiDisambiguationProtocol`:
- `model_name` property
- `generate_disambiguation_json(request_payload: dict[str, Any]) -> str`

Operates strictly over the minimal payload returned by `build_minimal_ai_request_payload()`
without external network calls or live Gemini credentials. Supports all 12 deterministic
Stage 4 evaluation scenarios via explicit directives or seeded fault injection.
"""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from app.services.gemini_client import (
    GeminiPermanentApiError,
    GeminiRateLimitError,
    GeminiTimeoutError,
    GeminiTransientApiError,
)
from tests.benchmark.datasets import DifficultyPresetLiteral

MockAIScenario = Literal[
    "auto",
    "correct_selection",
    "wrong_in_allowlist",
    "legitimate_none",
    "hallucinated_id",
    "malformed_json",
    "invalid_confidence",
    "timeout",
    "transient_failure",
    "permanent_failure",
    "competing_selection",
    "truncated_pool",
    "close_competitor_uncertainty",
]

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_ABBREV_EXPANSIONS: dict[str, str] = {
    "amzn": "amazon",
    "mktp": "marketplace",
    "msft": "microsoft",
    "svcs": "services",
    "cld": "cloud",
    "northwnd": "northwind",
    "logistcs": "logistics",
    "bluebottle": "blue bottle",
    "tech": "technologies",
    "sub": "subscription",
    "corp": "corp",
    "aws": "amazon web services",
}

_GENERIC_BANK_TOKENS: frozenset[str] = frozenset(
    {
        "ach",
        "debit",
        "credit",
        "wire",
        "transfer",
        "payment",
        "pos",
        "purchase",
        "settlement",
        "monthly",
        "fee",
        "sq",
        "us",
        "inc",
        "llc",
        "co",
    }
)


@dataclass(frozen=True)
class MockAIScenarioDirective:
    scenario: MockAIScenario
    preferred_candidate_id: str | None = None
    confidence_override: float | None = None
    uncertainty_flags: tuple[str, ...] = ()


def _semantic_tokens(text: str) -> set[str]:
    raw_tokens = _TOKEN_RE.findall(text.lower())
    expanded: set[str] = set()
    for tok in raw_tokens:
        if tok in _GENERIC_BANK_TOKENS or len(tok) <= 1:
            continue
        rep = _ABBREV_EXPANSIONS.get(tok, tok)
        for part in rep.split():
            if part not in _GENERIC_BANK_TOKENS and len(part) > 1:
                expanded.add(part)
    return expanded


def _score_candidate_pair(
    bank_tx: dict[str, Any],
    cand: dict[str, Any],
) -> tuple[float, list[str]]:
    b_desc = str(bank_tx.get("description") or "")
    c_cp = str(cand.get("counterparty") or cand.get("description") or "")
    b_tokens = _semantic_tokens(b_desc)
    c_tokens = _semantic_tokens(c_cp)

    evidence: list[str] = []
    score = 0.0

    # Invoice/reference exact alignment
    b_ref = (bank_tx.get("reference_number") or "").strip().lower()
    c_inv = (cand.get("invoice_reference") or "").strip().lower()
    if b_ref and c_inv and b_ref == c_inv:
        score += 0.50
        evidence.append(f"Reference matches {cand.get('invoice_reference')}")

    # Token Jaccard similarity after domain abbreviation expansion
    if b_tokens and c_tokens:
        overlap = b_tokens & c_tokens
        union = b_tokens | c_tokens
        jaccard = len(overlap) / len(union)
        # Prefix boost for concatenated merchant names like bluebottle vs blue bottle
        b_joined = "".join(sorted(b_tokens))
        c_joined = "".join(sorted(c_tokens))
        if b_joined and c_joined and (b_joined == c_joined or b_joined in c_joined or c_joined in b_joined):
            jaccard = max(jaccard, 0.90)
        score += 0.70 * jaccard
        if overlap:
            evidence.append(f"Shared merchant tokens: {', '.join(sorted(overlap)[:4])}")

    # Date proximity tie-breaker (up to 0.15 within 14 days)
    try:
        b_date = date.fromisoformat(str(bank_tx["tx_date"]))
        c_date = date.fromisoformat(str(cand["tx_date"]))
        delta = abs((b_date - c_date).days)
        score += 0.15 * max(0.0, 1.0 - (delta / 15.0))
        evidence.append(f"Date delta {delta} day(s) with identical signed amount")
    except (KeyError, ValueError):
        pass

    return score, evidence


class DeterministicMockGeminiClient:
    """Seed-deterministic Gemini adapter implementing `GeminiDisambiguationProtocol`."""

    def __init__(
        self,
        *,
        seed: int = 42,
        preset: DifficultyPresetLiteral = "realistic_noisy",
        model_name: str = "gemini-4-hydrogen-mock",
        scenario_directives: dict[str, MockAIScenarioDirective] | None = None,
        wrong_selection_rate: float | None = None,
        hallucination_rate: float | None = None,
        malformed_json_rate: float | None = None,
        invalid_confidence_rate: float | None = None,
        timeout_rate: float | None = None,
        transient_failure_rate: float | None = None,
        permanent_failure_rate: float | None = None,
    ) -> None:
        self.seed = seed
        self.preset = preset
        self._model_name = model_name
        self.scenario_directives = dict(scenario_directives or {})

        preset_rates: dict[DifficultyPresetLiteral, dict[str, float]] = {
            "clean": {
                "wrong_selection_rate": 0.0,
                "hallucination_rate": 0.0,
                "malformed_json_rate": 0.0,
                "invalid_confidence_rate": 0.0,
                "timeout_rate": 0.0,
                "transient_failure_rate": 0.0,
                "permanent_failure_rate": 0.0,
            },
            "realistic_noisy": {
                "wrong_selection_rate": 0.04,
                "hallucination_rate": 0.02,
                "malformed_json_rate": 0.01,
                "invalid_confidence_rate": 0.01,
                "timeout_rate": 0.02,
                "transient_failure_rate": 0.01,
                "permanent_failure_rate": 0.00,
            },
            "adversarial_traps": {
                "wrong_selection_rate": 0.10,
                "hallucination_rate": 0.06,
                "malformed_json_rate": 0.04,
                "invalid_confidence_rate": 0.04,
                "timeout_rate": 0.04,
                "transient_failure_rate": 0.03,
                "permanent_failure_rate": 0.02,
            },
            "skewed_scale": {
                "wrong_selection_rate": 0.05,
                "hallucination_rate": 0.02,
                "malformed_json_rate": 0.01,
                "invalid_confidence_rate": 0.01,
                "timeout_rate": 0.01,
                "transient_failure_rate": 0.01,
                "permanent_failure_rate": 0.00,
            },
        }
        defaults = preset_rates[preset]
        self.wrong_selection_rate = (
            defaults["wrong_selection_rate"]
            if wrong_selection_rate is None
            else wrong_selection_rate
        )
        self.hallucination_rate = (
            defaults["hallucination_rate"]
            if hallucination_rate is None
            else hallucination_rate
        )
        self.malformed_json_rate = (
            defaults["malformed_json_rate"]
            if malformed_json_rate is None
            else malformed_json_rate
        )
        self.invalid_confidence_rate = (
            defaults["invalid_confidence_rate"]
            if invalid_confidence_rate is None
            else invalid_confidence_rate
        )
        self.timeout_rate = defaults["timeout_rate"] if timeout_rate is None else timeout_rate
        self.transient_failure_rate = (
            defaults["transient_failure_rate"]
            if transient_failure_rate is None
            else transient_failure_rate
        )
        self.permanent_failure_rate = (
            defaults["permanent_failure_rate"]
            if permanent_failure_rate is None
            else permanent_failure_rate
        )
        self.calls: list[dict[str, Any]] = []

    @property
    def model_name(self) -> str:
        return self._model_name

    def _emit_json(
        self,
        *,
        bank_line_id: str,
        selected_candidate_id: str | None,
        confidence_score: Any,
        explanation: str,
        supporting_evidence: list[str],
        uncertainty_flags: list[str],
    ) -> str:
        return json.dumps(
            {
                "bank_line_id": bank_line_id,
                "selected_candidate_id": selected_candidate_id,
                "confidence_score": confidence_score,
                "explanation": explanation,
                "supporting_evidence": supporting_evidence,
                "uncertainty_flags": uncertainty_flags,
                "model_identifier": self._model_name,
            },
            sort_keys=True,
        )

    def generate_disambiguation_json(self, request_payload: dict[str, Any]) -> str:
        bank_tx = request_payload["bank_transaction"]
        bank_id = str(bank_tx["bank_line_id"])
        candidates: list[dict[str, Any]] = list(request_payload.get("candidates") or [])
        self.calls.append(
            {
                "bank_line_id": bank_id,
                "candidate_ids": [str(c["ledger_entry_id"]) for c in candidates],
            }
        )

        # Order-independent per-bank deterministic RNG
        rng = random.Random(f"{self.seed}:{bank_id}")
        directive = self.scenario_directives.get(bank_id)

        if directive is not None and directive.scenario != "auto":
            return self._execute_directive(bank_tx, bank_id, candidates, directive)

        # Deterministic fault injection checks
        fault_roll = rng.random()
        cursor = self.timeout_rate
        if fault_roll < cursor:
            raise GeminiTimeoutError(f"Simulated deterministic timeout for {bank_id}.")
        cursor += self.transient_failure_rate
        if fault_roll < cursor:
            if int(fault_roll * 1000) % 2 == 0:
                raise GeminiRateLimitError(f"Simulated HTTP 429 rate limit for {bank_id}.")
            raise GeminiTransientApiError(f"Simulated HTTP 503 transient failure for {bank_id}.")
        cursor += self.permanent_failure_rate
        if fault_roll < cursor:
            raise GeminiPermanentApiError(
                "API_CONFIGURATION_ERROR",
                f"Simulated HTTP 403 permanent failure for {bank_id}.",
            )
        cursor += self.malformed_json_rate
        if fault_roll < cursor:
            return '{"bank_line_id": "' + bank_id + '", "broken_json": '
        cursor += self.invalid_confidence_rate
        if fault_roll < cursor:
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=str(candidates[0]["ledger_entry_id"]) if candidates else None,
                confidence_score=145.0,
                explanation="Simulated out-of-range confidence output.",
                supporting_evidence=["Same signed amount"],
                uncertainty_flags=[],
            )
        cursor += self.hallucination_rate
        if fault_roll < cursor:
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id="hallucinated-ledger-999999",
                confidence_score=94.0,
                explanation="Simulated hallucinated candidate identifier.",
                supporting_evidence=["Claimed match outside allowlist"],
                uncertainty_flags=[],
            )

        # Semantic heuristic selection strictly from supplied candidates
        if not candidates:
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=None,
                confidence_score=10.0,
                explanation="No eligible ledger candidates supplied.",
                supporting_evidence=["Empty candidate allowlist"],
                uncertainty_flags=["No eligible candidates"],
            )

        scored: list[tuple[float, dict[str, Any], list[str]]] = []
        for cand in candidates:
            sc, ev = _score_candidate_pair(bank_tx, cand)
            scored.append((sc, cand, ev))
        scored.sort(key=lambda item: (-item[0], str(item[1]["ledger_entry_id"])))

        best_score, best_cand, best_ev = scored[0]
        if best_score < 0.36:
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=None,
                confidence_score=18.0,
                explanation="Candidate counterparties do not sufficiently align with the bank description.",
                supporting_evidence=best_ev or ["Signed amount parity only; counterparty mismatch"],
                uncertainty_flags=["Weak semantic correspondence"],
            )

        # Ambiguous tie (e.g. indistinguishable multi-ledger candidates)
        uncertainty_flags: list[str] = []
        if len(scored) > 1:
            second_score, second_cand, _ = scored[1]
            if (
                abs(best_score - second_score) < 0.05
                and str(best_cand.get("counterparty") or "").lower()
                == str(second_cand.get("counterparty") or "").lower()
            ):
                return self._emit_json(
                    bank_line_id=bank_id,
                    selected_candidate_id=None,
                    confidence_score=45.0,
                    explanation="Multiple indistinguishable ledger candidates exist; deferring for human disambiguation.",
                    supporting_evidence=best_ev or ["Identical amount, date, and counterparty"],
                    uncertainty_flags=["Indistinguishable multi-ledger candidates"],
                )
            if abs(best_score - second_score) < 0.12:
                uncertainty_flags.append("Close competing candidate in allowlist")

        # Seeded plausible-but-wrong selection inside allowlist
        if len(scored) > 1 and rng.random() < self.wrong_selection_rate:
            _, wrong_cand, wrong_ev = scored[1]
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=str(wrong_cand["ledger_entry_id"]),
                confidence_score=86.0,
                explanation="Selected runner-up candidate based on amount and settlement window.",
                supporting_evidence=wrong_ev or ["Amount and currency parity within 14-day window"],
                uncertainty_flags=uncertainty_flags,
            )

        conf = round(min(97.0, max(62.0, 58.0 + best_score * 38.0)), 2)
        return self._emit_json(
            bank_line_id=bank_id,
            selected_candidate_id=str(best_cand["ledger_entry_id"]),
            confidence_score=conf,
            explanation="Bank descriptor and settlement timing align with selected ledger entry.",
            supporting_evidence=best_ev or ["Exact amount, direction, and currency parity"],
            uncertainty_flags=uncertainty_flags,
        )

    def _execute_directive(
        self,
        bank_tx: dict[str, Any],
        bank_id: str,
        candidates: list[dict[str, Any]],
        directive: MockAIScenarioDirective,
    ) -> str:
        sc = directive.scenario
        if sc == "timeout":
            raise GeminiTimeoutError(f"Simulated directive timeout for {bank_id}.")
        if sc == "transient_failure":
            raise GeminiTransientApiError(f"Simulated directive 503 transient failure for {bank_id}.")
        if sc == "permanent_failure":
            raise GeminiPermanentApiError(
                "API_CONFIGURATION_ERROR",
                f"Simulated directive 403 permanent failure for {bank_id}.",
            )
        if sc == "malformed_json":
            return "{malformed json output"
        if sc == "invalid_confidence":
            sel = (
                directive.preferred_candidate_id
                or (str(candidates[0]["ledger_entry_id"]) if candidates else None)
            )
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=sel,
                confidence_score=150.0 if directive.confidence_override is None else directive.confidence_override,
                explanation="Directive invalid confidence score output.",
                supporting_evidence=["Amount parity"],
                uncertainty_flags=list(directive.uncertainty_flags),
            )
        if sc == "hallucinated_id":
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id="hallucinated-ledger-999999",
                confidence_score=95.0,
                explanation="Directive hallucinated candidate identifier.",
                supporting_evidence=["Invented ID"],
                uncertainty_flags=list(directive.uncertainty_flags),
            )
        if sc == "legitimate_none":
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=None,
                confidence_score=12.0 if directive.confidence_override is None else directive.confidence_override,
                explanation="Directive NONE: no candidate sufficiently supported.",
                supporting_evidence=["Insufficient counterparty alignment"],
                uncertainty_flags=list(directive.uncertainty_flags) or ["No credible match"],
            )

        candidate_ids = [str(c["ledger_entry_id"]) for c in candidates]
        if sc == "wrong_in_allowlist":
            wrong_id = next(
                (cid for cid in candidate_ids if cid != directive.preferred_candidate_id),
                candidate_ids[0] if candidate_ids else None,
            )
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=wrong_id,
                confidence_score=89.0 if directive.confidence_override is None else directive.confidence_override,
                explanation="Directive wrong-in-allowlist plausible distractor selection.",
                supporting_evidence=["Matching signed amount within extended date window"],
                uncertainty_flags=list(directive.uncertainty_flags),
            )

        if sc == "close_competitor_uncertainty":
            sel_id = (
                directive.preferred_candidate_id
                if directive.preferred_candidate_id in candidate_ids
                else (candidate_ids[0] if candidate_ids else None)
            )
            flags = list(directive.uncertainty_flags) or ["Close competitor in allowlist"]
            return self._emit_json(
                bank_line_id=bank_id,
                selected_candidate_id=sel_id,
                confidence_score=90.0 if directive.confidence_override is None else directive.confidence_override,
                explanation="Directive close-competitor uncertainty downgrade scenario.",
                supporting_evidence=["Amount matches with close alternative candidate"],
                uncertainty_flags=flags,
            )

        # correct_selection, competing_selection, truncated_pool
        sel_id = (
            directive.preferred_candidate_id
            if directive.preferred_candidate_id in candidate_ids
            else None
        )
        if sel_id is None and candidates:
            scored = sorted(
                ((_score_candidate_pair(bank_tx, c)[0], str(c["ledger_entry_id"])) for c in candidates),
                key=lambda x: (-x[0], x[1]),
            )
            sel_id = scored[0][1]
        return self._emit_json(
            bank_line_id=bank_id,
            selected_candidate_id=sel_id,
            confidence_score=95.0 if directive.confidence_override is None else directive.confidence_override,
            explanation=f"Directive {sc} selection from bounded allowlist.",
            supporting_evidence=["Counterparty, currency, signed amount, and date alignment"],
            uncertainty_flags=list(directive.uncertainty_flags),
        )
