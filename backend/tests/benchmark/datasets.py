"""Seeded synthetic financial reconciliation dataset generator (Phase 6D.2).

Produces deterministic, ground-truthed datasets using `random.Random(seed)` across
difficulty presets (`clean`, `realistic_noisy`, `adversarial_traps`, `skewed_scale`)
and size presets (`small=100`, `medium=1000`, `large=10000`).

Reuses production text normalization (`normalize_text`) and currency resolution
(`resolve_record_currency`) without duplicating matching or currency logic.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

from app.services.ai_reconciliation import AILedgerCandidateInput
from app.services.currency_policy import resolve_record_currency
from app.services.matching_engine import BankCandidateInput, LedgerCandidateInput
from app.services.normalization import normalize_text

GENERATOR_VERSION = "reconcileiq-synth-6d2-v1"

DifficultyPresetLiteral = Literal[
    "clean",
    "realistic_noisy",
    "adversarial_traps",
    "skewed_scale",
]
SizePresetLiteral = Literal["small", "medium", "large"]

SIZE_PRESETS: dict[SizePresetLiteral, int] = {
    "small": 100,
    "medium": 1000,
    "large": 10000,
}

DIFFICULTY_PRESETS: tuple[DifficultyPresetLiteral, ...] = (
    "clean",
    "realistic_noisy",
    "adversarial_traps",
    "skewed_scale",
)

COMMON_AMOUNTS: tuple[Decimal, ...] = (
    Decimal("-18.50"),
    Decimal("-50.00"),
    Decimal("-100.00"),
    Decimal("-25.00"),
    Decimal("-250.00"),
    Decimal("500.00"),
)

_CLEAN_COUNTERPARTIES: tuple[tuple[str, str], ...] = (
    ("Amazon Web Services", "ACH DEBIT AMAZON WEB SERVICES"),
    ("Northwind Logistics", "WIRE TRANSFER NORTHWIND LOGISTICS"),
    ("Blue Bottle Coffee", "POS PURCHASE BLUE BOTTLE COFFEE"),
    ("DigitalOcean", "ACH DEBIT DIGITALOCEAN"),
    ("Cloudflare Inc", "ACH DEBIT CLOUDFLARE INC"),
    ("Razorpay Settlement", "RAZORPAY SETTLEMENT"),
    ("Acme Industries", "ACH CREDIT ACME INDUSTRIES"),
    ("Globex Corp", "ACH CREDIT GLOBEX CORP"),
    ("Stripe Settlements", "STRIPE *STRIPE SETTLEMENTS"),
    ("Staples", "POS PURCHASE STAPLES"),
)

# Mild typos / word-order variants that score >= 82.00 for deterministic Stage 3 needs_review (at delta=6)
_STAGE3_FUZZY_COUNTERPARTIES: tuple[tuple[str, str, str], ...] = (
    ("Northwind Logistics", "NORTHWND LOGISTICS CO", "LOGISTICS NORTHWIND CORP"),
    ("Blue Bottle Coffee", "SQ *BLUEBOTTLE COFFEE SF", "COFFEE BOTTLE BLUE SFO"),
    ("Apex Cloud Services", "APEX CLOUD SERVICE", "SERVICES CLOUD APEX"),
    ("Cloudflare Inc", "CLOUDFLARE INCORPORATED", "INC CLOUDFLARE"),
    ("Figma Subscription", "FIGMA SUBSCRIPTIONS", "SUBSCRIPTION FIGMA"),
    ("Slack Technologies", "SLACK TECHNOLOGY", "TECHNOLOGIES SLACK"),
    ("Datadog Monitoring", "DATADOG MONITORNG", "MONITORING DATADOG"),
    ("Linear Orbit", "LINEAR ORBITS", "ORBIT LINEAR"),
)

# Heavy abbreviations / noisy descriptors (< 82.00 fuzzy) designed for Stage 4 semantic AI disambiguation
_STAGE4_HEAVY_ABBREV_COUNTERPARTIES: tuple[tuple[str, str], ...] = (
    ("Amazon Marketplace", "AMZN MKTP US*8842"),
    ("Microsoft Azure", "MSFT AZURE CLOUD SVCS"),
    ("Apex Cloud Services", "APEX CLD SVCS INC"),
    ("Northwind Logistics", "NORTHWND LOGISTCS FREIGHT"),
    ("Cloudflare Inc", "CLOUDFLARE DNS PRO"),
    ("Figma Subscription", "FIGMA *TEAM SUB"),
    ("Slack Technologies", "SLACK TECH MONTHLY"),
    ("Datadog Monitoring", "DATADOG INC METRICS"),
    ("Linear Orbit", "LINEAR APP WORKSPACE"),
    ("Amazon Web Services", "AWS CLOUD COMPUTE"),
)

_DISTRACTOR_VENDORS: tuple[str, ...] = (
    "Metro Parking Co",
    "FastPrint Solutions",
    "Cascade Utility Supply",
    "Harbor Freight Lines",
    "Summit Office Group",
    "Pinnacle Courier LLC",
    "Redwood Janitorial",
    "Beacon Security Ops",
    "Sierra Telecom",
    "Valiant Packaging",
)

_ACCOUNT_STREAMS: tuple[str, ...] = (
    "Chase ****1001",
    "SVB Checking ****2044",
    "Amex Corporate ****4002",
    "HDFC Current ****8891",
    "SEPA Treasury ****3310",
)


@dataclass(frozen=True)
class BenchmarkConfig:
    seed: int = 42
    size: int = 100
    preset: DifficultyPresetLiteral = "realistic_noisy"
    currency_distribution: dict[str, float] = field(
        default_factory=lambda: {"USD": 0.60, "INR": 0.20, "EUR": 0.20}
    )
    ambiguity_rate: float = 0.06
    description_noise_rate: float = 0.25
    duplicate_rate: float = 0.08
    unmatched_rate: float = 0.20
    competing_candidate_rate: float = 0.08
    unknown_currency_rate: float = 0.04
    workspace_base_currency: str = "USD"

    def __post_init__(self) -> None:
        if self.size < 20:
            raise ValueError("BenchmarkConfig.size must be at least 20 bank rows.")
        if self.preset not in DIFFICULTY_PRESETS:
            raise ValueError(f"Unsupported preset: {self.preset!r}")
        for rate_name in (
            "ambiguity_rate",
            "description_noise_rate",
            "duplicate_rate",
            "unmatched_rate",
            "competing_candidate_rate",
            "unknown_currency_rate",
        ):
            val = getattr(self, rate_name)
            if val < 0.0 or val > 0.8:
                raise ValueError(f"{rate_name} must be in [0.0, 0.8], got {val}.")
        if not self.currency_distribution or sum(self.currency_distribution.values()) <= 0:
            raise ValueError("currency_distribution must have positive total weight.")


def build_benchmark_config(
    *,
    seed: int = 42,
    preset: DifficultyPresetLiteral = "realistic_noisy",
    size: SizePresetLiteral | int = "small",
    currency_distribution: dict[str, float] | None = None,
    ambiguity_rate: float | None = None,
    description_noise_rate: float | None = None,
    duplicate_rate: float | None = None,
    unmatched_rate: float | None = None,
    competing_candidate_rate: float | None = None,
    unknown_currency_rate: float | None = None,
    workspace_base_currency: str = "USD",
) -> BenchmarkConfig:
    """Create a validated BenchmarkConfig from a difficulty preset and size preset/int."""
    resolved_size = SIZE_PRESETS[size] if isinstance(size, str) else int(size)

    preset_defaults: dict[DifficultyPresetLiteral, dict[str, Any]] = {
        "clean": {
            "currency_distribution": {"USD": 0.70, "INR": 0.15, "EUR": 0.15},
            "ambiguity_rate": 0.02,
            "description_noise_rate": 0.10,
            "duplicate_rate": 0.02,
            "unmatched_rate": 0.10,
            "competing_candidate_rate": 0.02,
            "unknown_currency_rate": 0.01,
        },
        "realistic_noisy": {
            "currency_distribution": {"USD": 0.60, "INR": 0.20, "EUR": 0.20},
            "ambiguity_rate": 0.06,
            "description_noise_rate": 0.30,
            "duplicate_rate": 0.06,
            "unmatched_rate": 0.22,
            "competing_candidate_rate": 0.06,
            "unknown_currency_rate": 0.04,
        },
        "adversarial_traps": {
            "currency_distribution": {"USD": 0.50, "INR": 0.25, "EUR": 0.25},
            "ambiguity_rate": 0.10,
            "description_noise_rate": 0.35,
            "duplicate_rate": 0.10,
            "unmatched_rate": 0.34,
            "competing_candidate_rate": 0.10,
            "unknown_currency_rate": 0.08,
        },
        "skewed_scale": {
            "currency_distribution": {"USD": 0.75, "INR": 0.15, "EUR": 0.10},
            "ambiguity_rate": 0.07,
            "description_noise_rate": 0.28,
            "duplicate_rate": 0.08,
            "unmatched_rate": 0.20,
            "competing_candidate_rate": 0.08,
            "unknown_currency_rate": 0.04,
        },
    }
    base = dict(preset_defaults[preset])
    if currency_distribution is not None:
        base["currency_distribution"] = dict(currency_distribution)
    if ambiguity_rate is not None:
        base["ambiguity_rate"] = ambiguity_rate
    if description_noise_rate is not None:
        base["description_noise_rate"] = description_noise_rate
    if duplicate_rate is not None:
        base["duplicate_rate"] = duplicate_rate
    if unmatched_rate is not None:
        base["unmatched_rate"] = unmatched_rate
    if competing_candidate_rate is not None:
        base["competing_candidate_rate"] = competing_candidate_rate
    if unknown_currency_rate is not None:
        base["unknown_currency_rate"] = unknown_currency_rate

    return BenchmarkConfig(
        seed=seed,
        size=resolved_size,
        preset=preset,
        workspace_base_currency=workspace_base_currency,
        **base,
    )


@dataclass(frozen=True)
class SyntheticBenchmarkDataset:
    """Seeded synthetic dataset with mutually exclusive Stage 1-3 and Stage 4 ground truth."""

    generator_version: str
    config: BenchmarkConfig
    dataset_hash: str
    banks: list[BankCandidateInput]
    ledgers: list[LedgerCandidateInput]
    ai_ledger_candidates: list[AILedgerCandidateInput]
    rejected_pairs: set[tuple[str, str]]
    # Deterministic Stage 1-3 ground truth (mutually exclusive partition across all bank rows)
    expected_det_auto: dict[str, str]
    expected_det_review_unique: dict[str, str]
    expected_stage4_extended_unique: dict[str, str]
    expected_review_ambiguous: dict[str, set[str]]
    expected_competing_groups: dict[str, tuple[set[str], set[str]]]
    expected_unmatched: set[str]
    # Per-row scenario metadata & Stage 4 expectations
    row_archetypes: dict[str, str]
    stage4_truncated_pool_banks: set[str]
    currency_blocked_banks: set[str]
    duplicate_import_banks: set[str]
    overlapping_export_banks: set[str]
    partial_payment_banks: set[str]
    split_settlement_trap_banks: set[str]
    scenario_metadata: dict[str, Any]

    @property
    def expected_all_unique_matchable(self) -> dict[str, str]:
        """All 1-to-1 matchable pairs across deterministic and Stage 4 extended windows."""
        return {
            **self.expected_det_auto,
            **self.expected_det_review_unique,
            **self.expected_stage4_extended_unique,
        }


def _pick_currency(rng: random.Random, dist: dict[str, float]) -> str:
    codes = sorted(dist.keys())
    weights = [max(0.0, float(dist[c])) for c in codes]
    return rng.choices(codes, weights=weights, k=1)[0]


def _pick_amount(
    rng: random.Random,
    preset: DifficultyPresetLiteral,
    *,
    positive: bool = False,
    force_common: bool = False,
) -> Decimal:
    if force_common or preset == "skewed_scale" or rng.random() < 0.45:
        base = rng.choice(COMMON_AMOUNTS)
        mag = abs(base)
    else:
        cents = rng.choice((0, 0, 25, 50, 75, 99, rng.randint(10, 95)))
        dollars = rng.randint(15, 2400)
        mag = Decimal(f"{dollars}.{cents:02d}")
    return mag if positive else -mag


def _compute_dataset_hash(
    config: BenchmarkConfig,
    banks: list[BankCandidateInput],
    ledgers: list[LedgerCandidateInput],
    rejected_pairs: set[tuple[str, str]],
    expected_det_auto: dict[str, str],
    expected_det_review_unique: dict[str, str],
    expected_stage4_extended_unique: dict[str, str],
    expected_review_ambiguous: dict[str, set[str]],
    expected_competing_groups: dict[str, tuple[set[str], set[str]]],
    expected_unmatched: set[str],
    row_archetypes: dict[str, str],
) -> str:
    payload = {
        "generator_version": GENERATOR_VERSION,
        "config": asdict(config),
        "banks": [
            {
                "id": b.id,
                "account_identifier": b.account_identifier,
                "external_tx_id": b.external_tx_id,
                "tx_date": b.tx_date.isoformat(),
                "description_raw": b.description_raw,
                "amount": str(b.amount),
                "direction": b.direction,
                "reference_number": b.reference_number,
                "currency": b.currency,
            }
            for b in banks
        ],
        "ledgers": [
            {
                "id": ledger.id,
                "account_identifier": ledger.account_identifier,
                "entry_identifier": ledger.entry_identifier,
                "invoice_reference": ledger.invoice_reference,
                "counterparty_name": ledger.counterparty_name,
                "tx_date": ledger.tx_date.isoformat(),
                "amount": str(ledger.amount),
                "direction": ledger.direction,
                "payment_status": ledger.payment_status,
                "currency": ledger.currency,
            }
for ledger in ledgers
        ],
        "rejected_pairs": sorted([list(p) for p in rejected_pairs]),
        "expected_det_auto": sorted(expected_det_auto.items()),
        "expected_det_review_unique": sorted(expected_det_review_unique.items()),
        "expected_stage4_extended_unique": sorted(expected_stage4_extended_unique.items()),
        "expected_review_ambiguous": {k: sorted(v) for k, v in sorted(expected_review_ambiguous.items())},
        "expected_competing_groups": {
            k: [sorted(v[0]), sorted(v[1])] for k, v in sorted(expected_competing_groups.items())
        },
        "expected_unmatched": sorted(expected_unmatched),
        "row_archetypes": sorted(row_archetypes.items()),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def generate_synthetic_dataset(config: BenchmarkConfig) -> SyntheticBenchmarkDataset:
    """Generate a reproducible synthetic reconciliation dataset from seed and config."""
    rng = random.Random(config.seed)
    n_banks = config.size

    # Allocate exact row counts per top-level scenario category deterministically.
    n_ambiguous = max(1, round(n_banks * config.ambiguity_rate))
    competing_groups_count = max(1, round((n_banks * config.competing_candidate_rate) / 2))
    n_competing_banks = competing_groups_count * 2
    n_unmatched = max(4, round(n_banks * config.unmatched_rate))

    remaining = n_banks - (n_ambiguous + n_competing_banks + n_unmatched)
    if remaining < 6:
        # Preserve small-size feasibility when custom high rates are combined.
        scale = max(1, (n_banks - 6))
        n_ambiguous = max(1, min(n_ambiguous, max(1, scale // 6)))
        competing_groups_count = max(1, min(competing_groups_count, max(1, scale // 6)))
        n_competing_banks = competing_groups_count * 2
        n_unmatched = max(3, min(n_unmatched, scale - n_ambiguous - n_competing_banks))
        remaining = n_banks - (n_ambiguous + n_competing_banks + n_unmatched)

    n_stage4_ext = max(2, round(remaining * min(0.35, max(0.12, config.description_noise_rate * 0.5))))
    n_det_review = max(2, round(remaining * min(0.45, max(0.15, config.description_noise_rate))))
    if n_stage4_ext + n_det_review >= remaining:
        n_stage4_ext = max(1, remaining // 4)
        n_det_review = max(1, remaining // 4)
    n_det_auto = remaining - n_stage4_ext - n_det_review

    banks: list[BankCandidateInput] = []
    ledgers: list[LedgerCandidateInput] = []
    ai_ledgers: list[AILedgerCandidateInput] = []
    rejected_pairs: set[tuple[str, str]] = set()

    expected_det_auto: dict[str, str] = {}
    expected_det_review_unique: dict[str, str] = {}
    expected_stage4_extended_unique: dict[str, str] = {}
    expected_review_ambiguous: dict[str, set[str]] = {}
    expected_competing_groups: dict[str, tuple[set[str], set[str]]] = {}
    expected_unmatched: set[str] = set()
    row_archetypes: dict[str, str] = {}

    stage4_truncated_pool_banks: set[str] = set()
    currency_blocked_banks: set[str] = set()
    duplicate_import_banks: set[str] = set()
    overlapping_export_banks: set[str] = set()
    partial_payment_banks: set[str] = set()
    split_settlement_trap_banks: set[str] = set()

    # Temporal cluster spacing (>= 25 days per cluster) prevents unintended cross-cohort
    # leakage when cohorts share common round amounts ($18.50, $50.00, $100.00).
    origin = date(2025, 1, 5)
    cluster_idx = 0
    ledger_seq = 0
    bank_seq = 0

    def next_cluster_date() -> date:
        nonlocal cluster_idx
        d = origin + timedelta(days=cluster_idx * 25)
        cluster_idx += 1
        return d

    def add_bank(
        *,
        acct: str | None,
        ext_id: str | None,
        tx_date: date,
        desc: str,
        amount: Decimal,
        direction: Literal["credit", "debit"],
        ref: str | None,
        currency: str,
        archetype: str,
    ) -> str:
        nonlocal bank_seq
        bank_seq += 1
        bid = f"b_{bank_seq:05d}"
        banks.append(
            BankCandidateInput(
                id=bid,
                account_identifier=acct,
                external_tx_id=ext_id,
                tx_date=tx_date,
                description_raw=desc,
                description_normalized=normalize_text(desc),
                amount=amount,
                direction=direction,
                reference_number=ref,
                currency=currency,
            )
        )
        row_archetypes[bid] = archetype
        return bid

    def add_ledger(
        *,
        acct: str | None,
        entry_id: str,
        inv_ref: str | None,
        counterparty: str,
        tx_date: date,
        amount: Decimal,
        direction: Literal["credit", "debit"],
        currency: str,
        payment_status: str = "open",
        is_reconciled: bool = False,
        description: str | None = None,
    ) -> str:
        nonlocal ledger_seq
        ledger_seq += 1
        lid = f"l_{ledger_seq:05d}"
        if not is_reconciled:
            ledgers.append(
                LedgerCandidateInput(
                    id=lid,
                    account_identifier=acct,
                    entry_identifier=entry_id,
                    invoice_reference=inv_ref,
                    counterparty_name=counterparty,
                    counterparty_normalized=normalize_text(counterparty),
                    tx_date=tx_date,
                    amount=amount,
                    direction=direction,
                    payment_status=payment_status,
                    currency=currency,
                )
            )
        ai_ledgers.append(
            AILedgerCandidateInput(
                id=lid,
                account_identifier=acct,
                entry_identifier=entry_id,
                invoice_reference=inv_ref,
                counterparty_name=counterparty,
                counterparty_normalized=normalize_text(counterparty),
                tx_date=tx_date,
                amount=amount,
                direction=direction,
                currency=currency,
                description=description or counterparty,
                is_reconciled=is_reconciled,
            )
        )
        return lid

    # 1. Deterministic Auto-Matched Pairs (Stage 1 exact IDs, Stage 2 counterparty+amount, reversals, partials)
    for i in range(n_det_auto):
        c_date = next_cluster_date()
        acct = rng.choice(_ACCOUNT_STREAMS)
        curr = _pick_currency(rng, config.currency_distribution)
        curr_tag = {"Currency": curr.lower() if i % 2 == 0 else curr}
        resolved_curr = resolve_record_currency(curr_tag, config.workspace_base_currency)

        sub_kind = i % 5
        if sub_kind == 0:
            # Stage 1: Exact external_tx_id + invoice ref
            cp, bdesc = rng.choice(_CLEAN_COUNTERPARTIES)
            amt = _pick_amount(rng, config.preset, positive=False)
            ext = f"TX-{config.seed}-{i+1:05d}"
            inv = f"INV-{10000 + i}"
            bid = add_bank(
                acct=acct,
                ext_id=ext,
                tx_date=c_date,
                desc=bdesc,
                amount=amt,
                direction="debit",
                ref=inv,
                currency=resolved_curr,
                archetype="det_auto_stage1_ext_id",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=ext,
                inv_ref=inv,
                counterparty=cp,
                tx_date=c_date - timedelta(days=rng.randint(0, 3)),
                amount=amt,
                direction="debit",
                currency=resolved_curr,
            )
            expected_det_auto[bid] = lid
        elif sub_kind == 1:
            # Stage 1: Description embedded INV token + credit inflow
            cp, _ = rng.choice(_CLEAN_COUNTERPARTIES)
            amt = _pick_amount(rng, config.preset, positive=True)
            inv = f"INV-{20000 + i}"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=f"CLIENT PAYMENT {inv} {cp.upper()}",
                amount=amt,
                direction="credit",
                ref=None,
                currency=resolved_curr,
                archetype="det_auto_stage1_desc_inv",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-{i:05d}",
                inv_ref=inv,
                counterparty=cp,
                tx_date=c_date - timedelta(days=rng.randint(0, 2)),
                amount=amt,
                direction="credit",
                currency=resolved_curr,
            )
            expected_det_auto[bid] = lid
        elif sub_kind == 2:
            # Stage 2: Exact normalized counterparty + common/varied amount within 5-day window
            cp, bdesc = rng.choice(_CLEAN_COUNTERPARTIES)
            amt = _pick_amount(rng, config.preset, positive=(i % 4 == 0), force_common=True)
            direction: Literal["credit", "debit"] = "credit" if amt > 0 else "debit"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=bdesc,
                amount=amt,
                direction=direction,
                ref=None,
                currency=resolved_curr,
                archetype="det_auto_stage2_common_amount",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-S2-{i:05d}",
                inv_ref=None,
                counterparty=cp,
                tx_date=c_date - timedelta(days=rng.randint(0, 3)),
                amount=amt,
                direction=direction,
                currency=resolved_curr,
            )
            expected_det_auto[bid] = lid
        elif sub_kind == 3:
            # Credit reversal (signed negative credit) + opposite-direction debit trap
            amt = Decimal("-50.00") if i % 2 == 0 else Decimal("-125.00")
            ref = f"REV-{30000 + i}"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=f"CUSTOMER REFUND REVERSAL {ref}",
                amount=amt,
                direction="credit",
                ref=ref,
                currency=resolved_curr,
                archetype="det_auto_credit_reversal",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-REV-{i:05d}",
                inv_ref=ref,
                counterparty="Customer Refund Reversal",
                tx_date=c_date,
                amount=amt,
                direction="credit",
                currency=resolved_curr,
            )
            # Opposite direction trap (same amount, debit instead of credit)
            add_ledger(
                acct=acct,
                entry_id=f"LED-TRAP-DIR-{i:05d}",
                inv_ref=None,
                counterparty="Customer Refund Reversal",
                tx_date=c_date,
                amount=amt,
                direction="debit",
                currency=resolved_curr,
            )
            expected_det_auto[bid] = lid
        else:
            # Partial payment installment matching open partial ledger entry via ref
            cp, _ = rng.choice(_CLEAN_COUNTERPARTIES)
            amt = Decimal("-250.00") if i % 2 == 0 else Decimal("-100.00")
            ref = f"PO-{40000 + i}"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=f"PARTIAL INSTALLMENT {cp.upper()}",
                amount=amt,
                direction="debit",
                ref=ref,
                currency=resolved_curr,
                archetype="det_auto_partial_installment",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-PART-{i:05d}",
                inv_ref=ref,
                counterparty=cp,
                tx_date=c_date - timedelta(days=1),
                amount=amt,
                direction="debit",
                currency=resolved_curr,
                payment_status="partial",
            )
            partial_payment_banks.add(bid)
            expected_det_auto[bid] = lid

    # 2. Deterministic Needs-Review Unique Pairs (Stage 3 typos/word-order, date anomaly, generic desc)
    for i in range(n_det_review):
        c_date = next_cluster_date()
        acct = rng.choice(_ACCOUNT_STREAMS)
        curr = _pick_currency(rng, config.currency_distribution)
        cp, noisy_desc, word_order_desc = rng.choice(_STAGE3_FUZZY_COUNTERPARTIES)
        amt = _pick_amount(rng, config.preset, positive=False, force_common=(i % 2 == 0))

        sub_kind = i % 4
        if sub_kind == 0:
            # Merchant typo / light variation at delta=6 (Stage 3 needs_review)
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=noisy_desc,
                amount=amt,
                direction="debit",
                ref=None,
                currency=curr,
                archetype="det_review_abbrev_fuzzy",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-FUZ-{i:05d}",
                inv_ref=None,
                counterparty=cp,
                tx_date=c_date - timedelta(days=6),
                amount=amt,
                direction="debit",
                currency=curr,
            )
            expected_det_review_unique[bid] = lid
        elif sub_kind == 1:
            # Word-order permutation at delta=6 -> Stage 3 needs_review
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=word_order_desc,
                amount=amt,
                direction="debit",
                ref=None,
                currency=curr,
                archetype="det_review_word_order",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-WO-{i:05d}",
                inv_ref=None,
                counterparty=cp,
                tx_date=c_date - timedelta(days=6),
                amount=amt,
                direction="debit",
                currency=curr,
            )
            expected_det_review_unique[bid] = lid
        elif sub_kind == 2:
            # Stage 1 exact ref with date anomaly (> 7 days) -> deterministic needs_review
            inv = f"INV-ANOM-{i:05d}"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=f"SETTLEMENT {inv} {cp.upper()}",
                amount=amt,
                direction="debit",
                ref=inv,
                currency=curr,
                archetype="det_review_stage1_date_anomaly",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-ANOM-{i:05d}",
                inv_ref=inv,
                counterparty=cp,
                tx_date=c_date - timedelta(days=10),
                amount=amt,
                direction="debit",
                currency=curr,
            )
            expected_det_review_unique[bid] = lid
        else:
            # Generic bank descriptor within 5 days (Stage 2 low text -> needs_review)
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc="WIRE TRANSFER PAYMENT",
                amount=amt,
                direction="debit",
                ref=None,
                currency=curr,
                archetype="det_review_generic_desc",
            )
            lid = add_ledger(
                acct=acct,
                entry_id=f"LED-GEN-{i:05d}",
                inv_ref=None,
                counterparty=cp,
                tx_date=c_date - timedelta(days=2),
                amount=amt,
                direction="debit",
                currency=curr,
            )
            expected_det_review_unique[bid] = lid

    # 3. Stage 4 Extended-Window & Heavy-Abbreviation Unique Pairs (8..13 day lag + >5 candidate pools)
    for i in range(n_stage4_ext):
        c_date = next_cluster_date()
        acct = rng.choice(_ACCOUNT_STREAMS)
        curr = _pick_currency(rng, config.currency_distribution)
        cp, noisy_desc = rng.choice(_STAGE4_HEAVY_ABBREV_COUNTERPARTIES)
        amt = _pick_amount(rng, config.preset, positive=False, force_common=True)

        use_truncated_pool = (i % 3 == 0)
        bid = add_bank(
            acct=acct,
            ext_id=None,
            tx_date=c_date,
            desc=noisy_desc,
            amount=amt,
            direction="debit",
            ref=None,
            currency=curr,
            archetype="stage4_truncated_pool_match" if use_truncated_pool else "stage4_extended_window_match",
        )
        # True ledger entry at 9-12 day delta (outside deterministic 7-day cap, inside Stage 4 14-day window)
        true_lid = add_ledger(
            acct=acct,
            entry_id=f"LED-S4-{i:05d}",
            inv_ref=None,
            counterparty=cp,
            tx_date=c_date - timedelta(days=9 + (i % 3)),
            amount=amt,
            direction="debit",
            currency=curr,
            payment_status="partial" if i % 4 == 0 else "open",
        )
        if i % 4 == 0:
            partial_payment_banks.add(bid)

        if use_truncated_pool:
            # Add 7 same-amount, same-direction, same-currency distractors at 8..13 day deltas
            # so Stage 4 prepares 8 eligible candidates and truncates to top 5.
            stage4_truncated_pool_banks.add(bid)
            for j in range(7):
                dist_vendor = _DISTRACTOR_VENDORS[(i + j) % len(_DISTRACTOR_VENDORS)]
                add_ledger(
                    acct=acct,
                    entry_id=f"LED-S4-POOL-{i:04d}-{j}",
                    inv_ref=None,
                    counterparty=f"{dist_vendor} {j}",
                    tx_date=c_date - timedelta(days=8 + (j % 6)),
                    amount=amt,
                    direction="debit",
                    currency=curr,
                )
        expected_stage4_extended_unique[bid] = true_lid

    # 4. Ambiguous Multi-Ledger Rows (1 bank -> 2+ indistinguishable ledger entries)
    for i in range(n_ambiguous):
        c_date = next_cluster_date()
        acct = rng.choice(_ACCOUNT_STREAMS)
        curr = _pick_currency(rng, config.currency_distribution)
        amt = rng.choice((Decimal("-45.00"), Decimal("-50.00"), Decimal("-100.00")))
        cp = "Office Depot" if i % 2 == 0 else "Metro Fiber LLC"
        bid = add_bank(
            acct=acct,
            ext_id=None,
            tx_date=c_date,
            desc=f"ACH DEBIT {cp.upper()}",
            amount=amt,
            direction="debit",
            ref=None,
            currency=curr,
            archetype="ambiguous_multi_ledger",
        )
        lid_a = add_ledger(
            acct=acct,
            entry_id=f"LED-AMB-A-{i:05d}",
            inv_ref=None,
            counterparty=cp,
            tx_date=c_date,
            amount=amt,
            direction="debit",
            currency=curr,
        )
        lid_b = add_ledger(
            acct=acct,
            entry_id=f"LED-AMB-B-{i:05d}",
            inv_ref=None,
            counterparty=cp,
            tx_date=c_date,
            amount=amt,
            direction="debit",
            currency=curr,
        )
        expected_review_ambiguous[bid] = {lid_a, lid_b}

    # 5. Competing Multi-Bank Groups (2+ bank lines -> 1 shared ledger entry; covers duplicate imports / overlapping exports)
    for i in range(competing_groups_count):
        c_date = next_cluster_date()
        acct = rng.choice(_ACCOUNT_STREAMS)
        curr = _pick_currency(rng, config.currency_distribution)
        amt = rng.choice((Decimal("-22.50"), Decimal("-50.00"), Decimal("-100.00")))
        is_overlap = (i % 2 == 1)
        if is_overlap:
            cp = "Figma Subscription"
            bdesc_a = "FIGMA *TEAM SUB"
            bdesc_b = "FIGMA *TEAM SUB"
            archetype = "competing_overlapping_export"
        else:
            cp = "Uber"
            bdesc_a = "UBER TRIP"
            bdesc_b = "UBER TRIP"
            archetype = "competing_duplicate_import"

        bid_1 = add_bank(
            acct=acct,
            ext_id=None,
            tx_date=c_date,
            desc=bdesc_a,
            amount=amt,
            direction="debit",
            ref=None,
            currency=curr,
            archetype=archetype,
        )
        bid_2 = add_bank(
            acct=acct,
            ext_id=None,
            tx_date=c_date + timedelta(days=1 if is_overlap else 0),
            desc=bdesc_b,
            amount=amt,
            direction="debit",
            ref=None,
            currency=curr,
            archetype=archetype,
        )
        shared_lid = add_ledger(
            acct=acct,
            entry_id=f"LED-COMP-{i:05d}",
            inv_ref=None,
            counterparty=cp,
            tx_date=c_date,
            amount=amt,
            direction="debit",
            currency=curr,
        )
        if is_overlap:
            overlapping_export_banks.update({bid_1, bid_2})
        else:
            duplicate_import_banks.update({bid_1, bid_2})
        expected_competing_groups[f"competing_group_{i:04d}"] = ({bid_1, bid_2}, {shared_lid})

    # 6. Explicit Unmatched Traps (currency mismatch/unknown/conflict, sign/direction, ID conflict,
    #    stream mismatch, split-settlement trap, rejected pairs, bank fees, common-amount distractors)
    n_unknown_curr_traps = max(1, min(n_unmatched // 3, round(n_banks * config.unknown_currency_rate)))
    for i in range(n_unmatched):
        c_date = next_cluster_date()
        acct = rng.choice(_ACCOUNT_STREAMS)
        curr = _pick_currency(rng, config.currency_distribution)
        other_curr = "EUR" if curr != "EUR" else "USD"

        if i < n_unknown_curr_traps:
            # Unknown or conflicting currency alias resolved strictly via currency_policy
            if i % 3 == 0:
                resolved = resolve_record_currency({"Currency": ""}, config.workspace_base_currency)
                archetype = "trap_unknown_blank_currency"
            elif i % 3 == 1:
                resolved = resolve_record_currency({"ccy": "EURO"}, config.workspace_base_currency)
                archetype = "trap_malformed_currency"
            else:
                resolved = resolve_record_currency({"currency": "USD", "ccy": "EUR"}, config.workspace_base_currency)
                archetype = "trap_conflicting_currency_aliases"
            amt = _pick_amount(rng, config.preset, positive=False)
            ref = f"INV-UNK-{i:05d}"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=f"VENDOR UNKNOWN CCY {ref}",
                amount=amt,
                direction="debit",
                ref=ref,
                currency=resolved,
                archetype=archetype,
            )
            add_ledger(
                acct=acct,
                entry_id=f"LED-UNK-{i:05d}",
                inv_ref=ref,
                counterparty="Vendor Unknown Ccy",
                tx_date=c_date,
                amount=amt,
                direction="debit",
                currency="USD",
            )
            currency_blocked_banks.add(bid)
            expected_unmatched.add(bid)
            continue

        trap_kind = (i - n_unknown_curr_traps) % 7
        if trap_kind == 0:
            # Currency mismatch trap (identical amount, date, ref; different ISO currency)
            amt = _pick_amount(rng, config.preset, positive=False)
            ref = f"INV-FX-{i:05d}"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc=f"CROSS CURRENCY WIRE {ref}",
                amount=amt,
                direction="debit",
                ref=ref,
                currency=curr,
                archetype="trap_currency_mismatch",
            )
            add_ledger(
                acct=acct,
                entry_id=f"LED-FX-{i:05d}",
                inv_ref=ref,
                counterparty="Cross Currency Wire",
                tx_date=c_date,
                amount=amt,
                direction="debit",
                currency=other_curr,
            )
            currency_blocked_banks.add(bid)
            expected_unmatched.add(bid)
        elif trap_kind == 1:
            # Pure bank fee / recurring charge with no ledger counterpart
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc="MONTHLY ACCOUNT MAINTENANCE FEE",
                amount=Decimal("-18.50") if i % 2 == 0 else Decimal("-15.00"),
                direction="debit",
                ref=None,
                currency=curr,
                archetype="trap_unmatched_bank_fee",
            )
            expected_unmatched.add(bid)
        elif trap_kind == 2:
            # Opposite sign & direction trap
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc="ACME CORP SETTLEMENT",
                amount=Decimal("500.00"),
                direction="credit",
                ref=None,
                currency=curr,
                archetype="trap_sign_direction_mismatch",
            )
            add_ledger(
                acct=acct,
                entry_id=f"LED-SIGN-{i:05d}",
                inv_ref=None,
                counterparty="Acme Corp Settlement",
                tx_date=c_date,
                amount=Decimal("-500.00"),
                direction="debit",
                currency=curr,
            )
            expected_unmatched.add(bid)
        elif trap_kind == 3:
            # Explicit invoice reference conflict
            amt = _pick_amount(rng, config.preset, positive=False, force_common=True)
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc="ZETA SOFTWARE PAYMENT",
                amount=amt,
                direction="debit",
                ref=f"INV-A-{i:05d}",
                currency=curr,
                archetype="trap_ref_conflict",
            )
            add_ledger(
                acct=acct,
                entry_id=f"LED-REFC-{i:05d}",
                inv_ref=f"INV-B-{i:05d}",
                counterparty="Zeta Software Payment",
                tx_date=c_date,
                amount=amt,
                direction="debit",
                currency=curr,
            )
            expected_unmatched.add(bid)
        elif trap_kind == 4:
            # Account stream isolation mismatch
            other_acct = next(a for a in _ACCOUNT_STREAMS if a != acct)
            amt = Decimal("-100.00")
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc="METRO PARKING GARAGE",
                amount=amt,
                direction="debit",
                ref=None,
                currency=curr,
                archetype="trap_account_stream_mismatch",
            )
            add_ledger(
                acct=other_acct,
                entry_id=f"LED-ACCT-{i:05d}",
                inv_ref=None,
                counterparty="Metro Parking Garage",
                tx_date=c_date,
                amount=amt,
                direction="debit",
                currency=curr,
            )
            expected_unmatched.add(bid)
        elif trap_kind == 5:
            # Split-settlement trap: single -$150.00 bank debit vs two -$75.00 ledger bills
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc="COMBINED SPLIT SETTLEMENT HARBOR FREIGHT",
                amount=Decimal("-150.00"),
                direction="debit",
                ref=None,
                currency=curr,
                archetype="trap_split_settlement",
            )
            add_ledger(
                acct=acct,
                entry_id=f"LED-SPLIT-1-{i:05d}",
                inv_ref=None,
                counterparty="Harbor Freight",
                tx_date=c_date,
                amount=Decimal("-75.00"),
                direction="debit",
                currency=curr,
            )
            add_ledger(
                acct=acct,
                entry_id=f"LED-SPLIT-2-{i:05d}",
                inv_ref=None,
                counterparty="Harbor Freight",
                tx_date=c_date,
                amount=Decimal("-75.00"),
                direction="debit",
                currency=curr,
            )
            split_settlement_trap_banks.add(bid)
            expected_unmatched.add(bid)
        else:
            # Previously human-rejected pair + unrelated common-amount distractor for Stage 4 NONE test
            amt = Decimal("-50.00")
            ref = f"INV-REJ-{i:05d}"
            bid = add_bank(
                acct=acct,
                ext_id=None,
                tx_date=c_date,
                desc="UNMATCHED RECURRING SOFTWARE CHARGE",
                amount=amt,
                direction="debit",
                ref=None,
                currency=curr,
                archetype="trap_rejected_and_none_distractor",
            )
            rej_lid = add_ledger(
                acct=acct,
                entry_id=f"LED-REJ-{i:05d}",
                inv_ref=ref,
                counterparty="Recurring Software Charge",
                tx_date=c_date,
                amount=amt,
                direction="debit",
                currency=curr,
            )
            rejected_pairs.add((bid, rej_lid))
            # Also add an unrelated distractor at date_delta=9 so Stage 4 can invoke AI and verify NONE
            add_ledger(
                acct=acct,
                entry_id=f"LED-DIST-NONE-{i:05d}",
                inv_ref=None,
                counterparty="Pinnacle Courier Hardware",
                tx_date=c_date - timedelta(days=9),
                amount=amt,
                direction="debit",
                currency=curr,
            )
            expected_unmatched.add(bid)

    assert len(banks) == config.size
    assigned = (
        set(expected_det_auto.keys())
        | set(expected_det_review_unique.keys())
        | set(expected_stage4_extended_unique.keys())
        | set(expected_review_ambiguous.keys())
        | {bid for grp_banks, _ in expected_competing_groups.values() for bid in grp_banks}
        | expected_unmatched
    )
    assert len(assigned) == len(banks)

    dataset_hash = _compute_dataset_hash(
        config=config,
        banks=banks,
        ledgers=ledgers,
        rejected_pairs=rejected_pairs,
        expected_det_auto=expected_det_auto,
        expected_det_review_unique=expected_det_review_unique,
        expected_stage4_extended_unique=expected_stage4_extended_unique,
        expected_review_ambiguous=expected_review_ambiguous,
        expected_competing_groups=expected_competing_groups,
        expected_unmatched=expected_unmatched,
        row_archetypes=row_archetypes,
    )

    scenario_metadata: dict[str, Any] = {
        "bank_rows_total": len(banks),
        "ledger_rows_total": len(ledgers),
        "ai_ledger_candidates_total": len(ai_ledgers),
        "expected_det_auto": len(expected_det_auto),
        "expected_det_review_unique": len(expected_det_review_unique),
        "expected_stage4_extended_unique": len(expected_stage4_extended_unique),
        "expected_review_ambiguous": len(expected_review_ambiguous),
        "expected_competing_groups": len(expected_competing_groups),
        "expected_competing_bank_rows": sum(len(b) for b, _ in expected_competing_groups.values()),
        "expected_unmatched": len(expected_unmatched),
        "rejected_pairs_seeded": len(rejected_pairs),
        "stage4_truncated_pool_rows": len(stage4_truncated_pool_banks),
        "currency_blocked_rows": len(currency_blocked_banks),
        "duplicate_import_rows": len(duplicate_import_banks),
        "overlapping_export_rows": len(overlapping_export_banks),
        "partial_payment_rows": len(partial_payment_banks),
        "split_settlement_trap_rows": len(split_settlement_trap_banks),
    }

    return SyntheticBenchmarkDataset(
        generator_version=GENERATOR_VERSION,
        config=config,
        dataset_hash=dataset_hash,
        banks=banks,
        ledgers=ledgers,
        ai_ledger_candidates=ai_ledgers,
        rejected_pairs=rejected_pairs,
        expected_det_auto=expected_det_auto,
        expected_det_review_unique=expected_det_review_unique,
        expected_stage4_extended_unique=expected_stage4_extended_unique,
        expected_review_ambiguous=expected_review_ambiguous,
        expected_competing_groups=expected_competing_groups,
        expected_unmatched=expected_unmatched,
        row_archetypes=row_archetypes,
        stage4_truncated_pool_banks=stage4_truncated_pool_banks,
        currency_blocked_banks=currency_blocked_banks,
        duplicate_import_banks=duplicate_import_banks,
        overlapping_export_banks=overlapping_export_banks,
        partial_payment_banks=partial_payment_banks,
        split_settlement_trap_banks=split_settlement_trap_banks,
        scenario_metadata=scenario_metadata,
    )
