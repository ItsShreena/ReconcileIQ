"""Shared deterministic and AI-stage currency resolution and compatibility policy.

Single-Workspace-Currency & Explicit Currency Safety Rules:
1. Supported explicit row keys (case-insensitive, spaces normalized to underscores):
   - currency
   - ccy
   - currency_code
   - iso_currency
   - tx_currency
2. Valid ISO 4217 3-letter alphabetic codes are normalized to uppercase (e.g. 'inr' -> 'INR').
   Non-ISO sentinel/placeholder 3-letter strings (e.g. 'UNK', 'ZZZ', 'XXX', 'XTS', 'BAD'),
   malformed values (e.g. '???', 'EURO', '123', 'U$D'), or conflicting values across aliases
   in the same row always resolve to 'UNKNOWN'.
3. Currency is NEVER inferred from currency symbols ($, EUR sign, etc.), free-text descriptions,
   or locale. FX conversion is never performed.
4. When workspace `base_currency` IS a valid fallback:
   - Only when `source_row` is absent (`None`) or contains NONE of the supported currency alias
     keys, AND `workspace_currency` itself is a valid ISO 4217 code. This preserves compatibility
     for single-currency CSV imports that have no currency column.
5. When workspace `base_currency` is NOT a valid fallback:
   - When `source_row` declares a currency alias key whose cell value is blank/null.
   - When `source_row` supplies any malformed or non-ISO currency value.
   - When `source_row` supplies conflicting currency values across alias keys.
   - Inside direct `matching_engine` candidate DTOs (`BankCandidateInput` / `LedgerCandidateInput`)
     when callers omit `currency` or pass `None` / empty / `'UNKNOWN'`.
6. Compatibility Gate:
   - Both records must resolve to valid ISO 4217 currency codes AND match identically.
   - If either record is 'UNKNOWN' (including when BOTH are 'UNKNOWN'), matching is blocked
     with `exclusion_reason = 'currency_unknown'`.
   - If both records are valid but distinct (e.g. 'EUR' vs 'USD'), matching is blocked with
     `exclusion_reason = 'currency_mismatch'`.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

UNKNOWN_CURRENCY = "UNKNOWN"

CURRENCY_FIELD_KEYS: frozenset[str] = frozenset(
    {
        "currency",
        "ccy",
        "currency_code",
        "iso_currency",
        "tx_currency",
    }
)

# Official active ISO 4217 3-letter alphabetic currency codes.
# Excludes sentinel/non-currency/test codes such as XXX, XTS, UNK, ZZZ.
ISO_4217_CURRENCY_CODES: frozenset[str] = frozenset(
    {
        "AED", "AFN", "ALL", "AMD", "ANG", "AOA", "ARS", "AUD", "AWG", "AZN",
        "BAM", "BBD", "BDT", "BGN", "BHD", "BIF", "BMD", "BND", "BOB", "BOV", "BRL", "BSD", "BTN", "BWP", "BYN", "BZD",
        "CAD", "CDF", "CHE", "CHF", "CHW", "CLF", "CLP", "CNY", "COP", "COU", "CRC", "CUC", "CUP", "CVE", "CZK",
        "DJF", "DKK", "DOP", "DZD",
        "EGP", "ERN", "ETB", "EUR",
        "FJD", "FKP",
        "GBP", "GEL", "GHS", "GIP", "GMD", "GNF", "GTQ", "GYD",
        "HKD", "HNL", "HTG", "HUF",
        "IDR", "ILS", "INR", "IQD", "IRR", "ISK",
        "JMD", "JOD", "JPY",
        "KES", "KGS", "KHR", "KMF", "KPW", "KRW", "KWD", "KYD", "KZT",
        "LAK", "LBP", "LKR", "LRD", "LSL", "LYD",
        "MAD", "MDL", "MGA", "MKD", "MMK", "MNT", "MOP", "MRU", "MUR", "MVR", "MWK", "MXN", "MXV", "MYR", "MZN",
        "NAD", "NGN", "NIO", "NOK", "NPR", "NZD",
        "OMR",
        "PAB", "PEN", "PGK", "PHP", "PKR", "PLN", "PYG",
        "QAR",
        "RON", "RSD", "RUB", "RWF",
        "SAR", "SBD", "SCR", "SDG", "SEK", "SGD", "SHP", "SLE", "SLL", "SOS", "SRD", "SSP", "STN", "SVC", "SYP", "SZL",
        "THB", "TJS", "TMT", "TND", "TOP", "TRY", "TTD", "TWD", "TZS",
        "UAH", "UGX", "USD", "USN", "UYI", "UYU", "UYW", "UZS",
        "VED", "VES", "VND", "VUV",
        "WST",
        "XAF", "XCD", "XCG", "XOF", "XPF",
        "YER",
        "ZAR", "ZMW", "ZWG", "ZWL",
    }
)

CurrencyResolutionSource = Literal[
    "explicit_row",
    "workspace_fallback",
    "malformed",
    "conflict",
    "missing",
]
CurrencyExclusionReason = Literal["currency_mismatch", "currency_unknown"]


@dataclass(frozen=True)
class CurrencyResolution:
    code: str
    source: CurrencyResolutionSource
    explicit_values: tuple[str, ...] = ()
    conflict_detected: bool = False


@dataclass(frozen=True)
class CurrencyCompatibilityResult:
    compatible: bool
    bank_currency: str
    ledger_currency: str
    exclusion_reason: CurrencyExclusionReason | None
    matched_currency: str | None


def normalize_currency_code(raw_value: Any) -> str:
    """Normalize a raw currency string to uppercase ISO 4217 or return UNKNOWN."""
    if not isinstance(raw_value, str):
        return UNKNOWN_CURRENCY
    text = raw_value.strip().upper()
    if len(text) == 3 and text.isascii() and text.isalpha() and text in ISO_4217_CURRENCY_CODES:
        return text
    return UNKNOWN_CURRENCY


def is_valid_iso4217_currency(raw_value: Any) -> bool:
    return normalize_currency_code(raw_value) != UNKNOWN_CURRENCY


def resolve_currency_tags(
    tags: Iterable[tuple[Any, Any]] | None,
    workspace_currency: str | None = None,
) -> CurrencyResolution:
    """Resolve currency from an iterable of raw (key, value) pairs with workspace fallback."""
    has_currency_key = False
    valid_codes: list[str] = []
    raw_explicit_values: list[str] = []
    any_malformed = False

    if tags:
        for raw_key, raw_val in tags:
            key_norm = str(raw_key).strip().lower().replace(" ", "_")
            if key_norm not in CURRENCY_FIELD_KEYS:
                continue
            has_currency_key = True
            if raw_val is None:
                continue
            if not isinstance(raw_val, str):
                raw_explicit_values.append(str(raw_val))
                any_malformed = True
                continue
            trimmed = raw_val.strip()
            if not trimmed:
                continue
            raw_explicit_values.append(trimmed)
            normalized = normalize_currency_code(trimmed)
            if normalized == UNKNOWN_CURRENCY:
                any_malformed = True
            else:
                valid_codes.append(normalized)

    distinct_valid = sorted(set(valid_codes))

    if len(distinct_valid) > 1:
        return CurrencyResolution(
            code=UNKNOWN_CURRENCY,
            source="conflict",
            explicit_values=tuple(raw_explicit_values),
            conflict_detected=True,
        )

    if any_malformed:
        return CurrencyResolution(
            code=UNKNOWN_CURRENCY,
            source="malformed",
            explicit_values=tuple(raw_explicit_values),
            conflict_detected=False,
        )

    if len(distinct_valid) == 1:
        return CurrencyResolution(
            code=distinct_valid[0],
            source="explicit_row",
            explicit_values=tuple(raw_explicit_values),
            conflict_detected=False,
        )

    # A currency column was explicitly supplied in source_row, but this row's value is blank/null.
    # Conservatively refuse to fabricate currency via workspace fallback.
    if has_currency_key:
        return CurrencyResolution(
            code=UNKNOWN_CURRENCY,
            source="missing",
            explicit_values=(),
            conflict_detected=False,
        )

    fallback = normalize_currency_code(workspace_currency)
    if fallback != UNKNOWN_CURRENCY:
        return CurrencyResolution(
            code=fallback,
            source="workspace_fallback",
            explicit_values=(),
            conflict_detected=False,
        )

    return CurrencyResolution(
        code=UNKNOWN_CURRENCY,
        source="missing",
        explicit_values=(),
        conflict_detected=False,
    )


def resolve_record_currency_details(
    source_row: Mapping[str, Any] | None,
    workspace_currency: str | None = None,
) -> CurrencyResolution:
    """Resolve record currency from raw source_row aliases with conservative fallback rules."""
    return resolve_currency_tags(
        source_row.items() if source_row else None,
        workspace_currency=workspace_currency,
    )


def resolve_record_currency(
    source_row: Mapping[str, Any] | None,
    workspace_currency: str | None = None,
) -> str:
    """Resolve uppercase ISO 4217 currency code or 'UNKNOWN'."""
    return resolve_record_currency_details(source_row, workspace_currency).code


def check_currency_compatibility(
    bank_currency: Any,
    ledger_currency: Any,
) -> CurrencyCompatibilityResult:
    """Enforce exact shared ISO 4217 currency compatibility without conversion."""
    b_code = normalize_currency_code(bank_currency)
    l_code = normalize_currency_code(ledger_currency)

    if b_code == UNKNOWN_CURRENCY or l_code == UNKNOWN_CURRENCY:
        return CurrencyCompatibilityResult(
            compatible=False,
            bank_currency=b_code,
            ledger_currency=l_code,
            exclusion_reason="currency_unknown",
            matched_currency=None,
        )

    if b_code != l_code:
        return CurrencyCompatibilityResult(
            compatible=False,
            bank_currency=b_code,
            ledger_currency=l_code,
            exclusion_reason="currency_mismatch",
            matched_currency=None,
        )

    return CurrencyCompatibilityResult(
        compatible=True,
        bank_currency=b_code,
        ledger_currency=l_code,
        exclusion_reason=None,
        matched_currency=b_code,
    )
