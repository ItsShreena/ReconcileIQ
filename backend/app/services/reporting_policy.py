"""Pure-Python reporting policy, Decimal aggregation, and CSV hardening helpers.

This module uses only Python standard library modules plus `currency_policy`
so all financial summary formulas, per-currency segmentation, date-range checks,
RBAC rules, and CSV formula-injection protections can be verified deterministically.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable, Mapping

from app.services.currency_policy import (
    UNKNOWN_CURRENCY,
    check_currency_compatibility,
    normalize_currency_code,
)

VALID_EXPORT_SCOPES: frozenset[str] = frozenset({"full", "matched", "unmatched", "review"})
EXPORT_ALLOWED_ROLES: frozenset[str] = frozenset({"owner", "accountant", "reviewer"})
SUMMARY_ALLOWED_ROLES: frozenset[str] = frozenset({"owner", "accountant", "reviewer", "viewer"})

ALL_MATCH_STAGES: tuple[str, ...] = (
    "stage_1_exact",
    "stage_2_amount_date",
    "stage_3_fuzzy",
    "stage_4_ai",
    "manual",
)

ALL_BANK_STATUSES: tuple[str, ...] = (
    "unmatched",
    "auto_matched",
    "needs_review",
    "ai_suggested",
    "confirmed",
    "rejected",
)

ALL_LEDGER_PAYMENT_STATUSES: tuple[str, ...] = ("open", "partial", "paid")

CSV_EXPORT_COLUMNS: tuple[str, ...] = (
    "bank_line_id",
    "bank_tx_date",
    "bank_account_identifier",
    "bank_reference_number",
    "bank_external_tx_id",
    "bank_description_raw",
    "bank_direction",
    "bank_currency",
    "bank_amount",
    "bank_reconciliation_status",
    "match_id",
    "match_status",
    "match_stage",
    "confidence_score",
    "decision_reason",
    "reviewed_at",
    "ledger_entry_id",
    "ledger_tx_date",
    "ledger_account_identifier",
    "ledger_entry_identifier",
    "ledger_invoice_reference",
    "ledger_counterparty_name",
    "ledger_direction",
    "ledger_currency",
    "ledger_amount",
    "ledger_payment_status",
    "amount_delta_bank_minus_ledger",
)

_ZERO_MONEY = Decimal("0.00")
_QUANT_2DP = Decimal("0.01")
_FORMULA_TRIGGER_CHARS: frozenset[str] = frozenset({"=", "+", "-", "@"})
_RAW_LEADING_DANGER_CHARS: frozenset[str] = frozenset({"=", "+", "-", "@", "\t", "\r", "\n"})
_SAFE_FILENAME_PART_RE = re.compile(r"[^a-z0-9_-]+")


@dataclass(frozen=True)
class CurrencyAggregateBucket:
    currency: str
    tx_count: int = 0
    inflows: Decimal = _ZERO_MONEY
    outflows: Decimal = _ZERO_MONEY
    unreconciled_count: int = 0
    unreconciled_inflows: Decimal = _ZERO_MONEY
    unreconciled_outflows: Decimal = _ZERO_MONEY


@dataclass(frozen=True)
class ReportCsvRowInput:
    bank_line_id: str
    bank_tx_date: date | str
    bank_account_identifier: str | None
    bank_reference_number: str | None
    bank_external_tx_id: str | None
    bank_description_raw: str
    bank_direction: str
    bank_currency: str
    bank_amount: Decimal
    bank_reconciliation_status: str
    match_id: str | None = None
    match_status: str | None = None
    match_stage: str | None = None
    confidence_score: Decimal | None = None
    decision_reason: str | None = None
    reviewed_at: datetime | str | None = None
    ledger_entry_id: str | None = None
    ledger_tx_date: date | str | None = None
    ledger_account_identifier: str | None = None
    ledger_entry_identifier: str | None = None
    ledger_invoice_reference: str | None = None
    ledger_counterparty_name: str | None = None
    ledger_direction: str | None = None
    ledger_currency: str | None = None
    ledger_amount: Decimal | None = None
    ledger_payment_status: str | None = None


def quantize_money(value: Decimal | int | str | None) -> Decimal:
    if value is None:
        return _ZERO_MONEY
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return dec.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)


def compute_rate_pct(numerator: int, denominator: int) -> Decimal:
    if denominator <= 0:
        return _ZERO_MONEY
    raw = (Decimal(numerator) * Decimal("100")) / Decimal(denominator)
    return raw.quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)


def parse_report_date(value: date | str | None, *, field_name: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name} date format; expected YYYY-MM-DD.") from exc


def validate_report_date_range(
    date_from: date | str | None,
    date_to: date | str | None,
) -> tuple[date | None, date | None]:
    parsed_from = parse_report_date(date_from, field_name="date_from")
    parsed_to = parse_report_date(date_to, field_name="date_to")
    if parsed_from is not None and parsed_to is not None and parsed_from > parsed_to:
        raise ValueError("date_from cannot be after date_to.")
    return parsed_from, parsed_to


def validate_export_scope(scope: str) -> str:
    cleaned = str(scope).strip().lower()
    if cleaned not in VALID_EXPORT_SCOPES:
        allowed = ", ".join(sorted(VALID_EXPORT_SCOPES))
        raise ValueError(f"Unsupported export scope '{scope}'. Allowed scopes: {allowed}.")
    return cleaned


def can_role_view_summary(role: str) -> bool:
    return str(role).strip().lower() in SUMMARY_ALLOWED_ROLES


def can_role_export_csv(role: str) -> bool:
    return str(role).strip().lower() in EXPORT_ALLOWED_ROLES


def build_export_filename(scope: str, date_from: date | None, date_to: date | None) -> str:
    safe_scope = _SAFE_FILENAME_PART_RE.sub("", validate_export_scope(scope)) or "full"
    if date_from and date_to:
        date_tag = f"{date_from.isoformat()}_to_{date_to.isoformat()}"
    elif date_from:
        date_tag = f"from_{date_from.isoformat()}"
    elif date_to:
        date_tag = f"to_{date_to.isoformat()}"
    else:
        date_tag = "all_dates"
    safe_tag = _SAFE_FILENAME_PART_RE.sub("", date_tag.lower()) or "all_dates"
    return f"reconcileiq-report-{safe_scope}-{safe_tag}.csv"


def build_content_disposition(filename: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "", filename)
    if not cleaned:
        cleaned = "reconcileiq-report.csv"
    return f'attachment; filename="{cleaned}"'


def sanitize_csv_text_cell(value: str | None) -> str:
    """Neutralize spreadsheet formula-injection payloads on untrusted textual cells.

    Prefixes a leading apostrophe (`'`) whenever a non-empty text cell starts with
    `=`, `+`, `-`, `@`, `\\t`, `\\r`, `\\n`, any ASCII control character, or leading
    whitespace/control characters followed by `=`, `+`, `-`, or `@`.

    Numeric Decimal cells (such as signed monetary amounts) MUST NOT call this helper,
    preserving legitimate negative amounts like `-420.00`.
    """
    if value is None:
        return ""
    text = str(value)
    if not text:
        return ""

    first = text[0]
    if first in _RAW_LEADING_DANGER_CHARS or ord(first) < 0x20 or ord(first) == 0x7F:
        return f"'{text}"

    idx = 0
    length = len(text)
    while idx < length and (text[idx].isspace() or ord(text[idx]) < 0x20 or ord(text[idx]) == 0x7F):
        idx += 1
    if idx < length and text[idx] in _FORMULA_TRIGGER_CHARS:
        return f"'{text}"

    return text


def format_csv_decimal(value: Decimal | int | str | None) -> str:
    if value is None:
        return ""
    return f"{quantize_money(value):.2f}"


def compute_same_currency_amount_delta(
    bank_amount: Decimal | None,
    ledger_amount: Decimal | None,
    bank_currency: str | None,
    ledger_currency: str | None,
) -> str:
    """Compute signed Bank - Ledger delta only when currencies are identical valid ISO codes."""
    if bank_amount is None or ledger_amount is None:
        return ""
    compat = check_currency_compatibility(bank_currency, ledger_currency)
    if not compat.compatible:
        return ""
    return format_csv_decimal(quantize_money(bank_amount) - quantize_money(ledger_amount))


def _format_date_iso(value: date | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _format_datetime_iso(value: datetime | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def format_csv_row(row: ReportCsvRowInput) -> list[str]:
    """Serialize one BankLine + optional active/open Match + optional LedgerEntry row."""
    bank_currency = normalize_currency_code(row.bank_currency)
    ledger_currency = (
        normalize_currency_code(row.ledger_currency)
        if row.ledger_entry_id is not None
        else ""
    )
    delta_str = (
        compute_same_currency_amount_delta(
            row.bank_amount,
            row.ledger_amount,
            bank_currency,
            ledger_currency,
        )
        if row.ledger_entry_id is not None
        else ""
    )

    return [
        str(row.bank_line_id),
        _format_date_iso(row.bank_tx_date),
        sanitize_csv_text_cell(row.bank_account_identifier),
        sanitize_csv_text_cell(row.bank_reference_number),
        sanitize_csv_text_cell(row.bank_external_tx_id),
        sanitize_csv_text_cell(row.bank_description_raw),
        str(row.bank_direction),
        bank_currency,
        format_csv_decimal(row.bank_amount),
        str(row.bank_reconciliation_status),
        str(row.match_id) if row.match_id is not None else "",
        str(row.match_status) if row.match_status is not None else "",
        str(row.match_stage) if row.match_stage is not None else "",
        format_csv_decimal(row.confidence_score) if row.confidence_score is not None else "",
        sanitize_csv_text_cell(row.decision_reason),
        _format_datetime_iso(row.reviewed_at),
        str(row.ledger_entry_id) if row.ledger_entry_id is not None else "",
        _format_date_iso(row.ledger_tx_date),
        sanitize_csv_text_cell(row.ledger_account_identifier),
        sanitize_csv_text_cell(row.ledger_entry_identifier),
        sanitize_csv_text_cell(row.ledger_invoice_reference),
        sanitize_csv_text_cell(row.ledger_counterparty_name),
        str(row.ledger_direction) if row.ledger_direction is not None else "",
        ledger_currency,
        format_csv_decimal(row.ledger_amount) if row.ledger_amount is not None else "",
        str(row.ledger_payment_status) if row.ledger_payment_status is not None else "",
        delta_str,
    ]


MATCH_STATUS_PRIORITY: dict[str, int] = {
    "confirmed": 5,
    "auto_matched": 4,
    "ai_suggested": 3,
    "needs_review": 2,
    "unmatched": 1,
}


def is_match_authoritative_for_bank_status(
    bank_status: str,
    match_status: str | None,
    *,
    scope: str = "full",
) -> bool:
    """Return True only when a Match record represents authoritative current state.

    Historical `rejected` Match records are NEVER authoritative for any export scope.
    Unmatched bank lines may only pair with an `unmatched` Match record (no ledger link).
    """
    if match_status is None:
        return True
    if match_status == "rejected":
        return False
    if scope == "matched":
        return bank_status in ("auto_matched", "confirmed") and match_status in (
            "auto_matched",
            "confirmed",
        )
    if scope == "review":
        return bank_status in ("needs_review", "ai_suggested") and match_status in (
            "needs_review",
            "ai_suggested",
        )
    if scope == "unmatched":
        return bank_status == "unmatched" and match_status == "unmatched"

    # scope == "full": ensure current BankLine state governs authoritative Match selection
    if bank_status in ("auto_matched", "confirmed"):
        return match_status in ("auto_matched", "confirmed")
    if bank_status in ("needs_review", "ai_suggested"):
        return match_status in ("needs_review", "ai_suggested")
    if bank_status == "unmatched":
        return match_status == "unmatched"
    return False


def strip_non_authoritative_match_fields(row: ReportCsvRowInput) -> ReportCsvRowInput:
    """Return a BankLine-only CSV row with no Match or Ledger association."""
    return ReportCsvRowInput(
        bank_line_id=row.bank_line_id,
        bank_tx_date=row.bank_tx_date,
        bank_account_identifier=row.bank_account_identifier,
        bank_reference_number=row.bank_reference_number,
        bank_external_tx_id=row.bank_external_tx_id,
        bank_description_raw=row.bank_description_raw,
        bank_direction=row.bank_direction,
        bank_currency=row.bank_currency,
        bank_amount=row.bank_amount,
        bank_reconciliation_status=row.bank_reconciliation_status,
    )


def dedupe_export_rows(
    rows: Iterable[ReportCsvRowInput],
    *,
    scope: str = "full",
) -> list[ReportCsvRowInput]:
    """Select at most one authoritative CSV row per distinct bank_line_id."""
    validated_scope = validate_export_scope(scope)
    selected_by_bank: dict[str, tuple[int, ReportCsvRowInput]] = {}
    order: list[str] = []

    for row in rows:
        b_status = str(row.bank_reconciliation_status)
        if validated_scope == "matched" and b_status not in ("auto_matched", "confirmed"):
            continue
        if validated_scope == "review" and b_status not in ("needs_review", "ai_suggested"):
            continue
        if validated_scope == "unmatched" and b_status != "unmatched":
            continue

        if is_match_authoritative_for_bank_status(
            b_status, row.match_status, scope=validated_scope
        ):
            candidate = row
            if b_status == "unmatched" and candidate.ledger_entry_id is not None:
                candidate = strip_non_authoritative_match_fields(candidate)
            prio = MATCH_STATUS_PRIORITY.get(candidate.match_status or "", 0)
        else:
            candidate = strip_non_authoritative_match_fields(row)
            prio = 0

        existing = selected_by_bank.get(row.bank_line_id)
        if existing is None:
            order.append(row.bank_line_id)
            selected_by_bank[row.bank_line_id] = (prio, candidate)
        elif prio > existing[0]:
            selected_by_bank[row.bank_line_id] = (prio, candidate)

    return [selected_by_bank[bank_id][1] for bank_id in order]


def iter_csv_utf8_chunks(
    rows: Iterable[ReportCsvRowInput],
    *,
    flush_every_rows: int = 200,
) -> Iterable[bytes]:
    """Stream RFC 4180 UTF-8 CSV chunks without loading the entire export into memory."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_EXPORT_COLUMNS)
    yield buffer.getvalue().encode("utf-8")
    buffer.seek(0)
    buffer.truncate(0)

    count = 0
    for row in rows:
        writer.writerow(format_csv_row(row))
        count += 1
        if count >= flush_every_rows:
            chunk = buffer.getvalue()
            if chunk:
                yield chunk.encode("utf-8")
                buffer.seek(0)
                buffer.truncate(0)
            count = 0

    remainder = buffer.getvalue()
    if remainder:
        yield remainder.encode("utf-8")


def _merge_currency_buckets(
    buckets: Iterable[CurrencyAggregateBucket],
) -> dict[str, CurrencyAggregateBucket]:
    merged: dict[str, CurrencyAggregateBucket] = {}
    for item in buckets:
        code = normalize_currency_code(item.currency)
        prev = merged.get(code)
        if prev is None:
            merged[code] = CurrencyAggregateBucket(
                currency=code,
                tx_count=int(item.tx_count),
                inflows=quantize_money(item.inflows),
                outflows=quantize_money(item.outflows),
                unreconciled_count=int(item.unreconciled_count),
                unreconciled_inflows=quantize_money(item.unreconciled_inflows),
                unreconciled_outflows=quantize_money(item.unreconciled_outflows),
            )
        else:
            merged[code] = CurrencyAggregateBucket(
                currency=code,
                tx_count=prev.tx_count + int(item.tx_count),
                inflows=prev.inflows + quantize_money(item.inflows),
                outflows=prev.outflows + quantize_money(item.outflows),
                unreconciled_count=prev.unreconciled_count + int(item.unreconciled_count),
                unreconciled_inflows=prev.unreconciled_inflows + quantize_money(item.unreconciled_inflows),
                unreconciled_outflows=prev.unreconciled_outflows + quantize_money(item.unreconciled_outflows),
            )
    return merged


def build_reconciliation_summary_dict(
    *,
    workspace_id: str,
    workspace_base_currency: str,
    date_from: date | None,
    date_to: date | None,
    bank_status_counts: Mapping[str, int],
    ledger_reconciled_counts: Mapping[bool, int],
    ledger_payment_status_counts: Mapping[str, int],
    match_status_counts: Mapping[str, int],
    active_stage_counts: Mapping[str, int],
    bank_currency_buckets: Iterable[CurrencyAggregateBucket],
    ledger_currency_buckets: Iterable[CurrencyAggregateBucket],
) -> dict[str, Any]:
    """Assemble workspace-scoped current-state summary strictly preserving per-currency isolation."""
    normalized_bank_statuses = {
        status_key: int(bank_status_counts.get(status_key, 0))
        for status_key in ALL_BANK_STATUSES
    }
    auto_matched = normalized_bank_statuses["auto_matched"]
    confirmed = normalized_bank_statuses["confirmed"]
    matched_transactions = auto_matched + confirmed

    needs_review_only = normalized_bank_statuses["needs_review"]
    ai_suggested = normalized_bank_statuses["ai_suggested"]
    needs_review_transactions = needs_review_only + ai_suggested

    # Rejected Match rows are historical and transition BankLine.reconciliation_status to `unmatched`.
    # Current unmatched transactions must strictly count distinct BankLine rows in `unmatched` state.
    unmatched_transactions = normalized_bank_statuses["unmatched"]

    total_bank_transactions = sum(normalized_bank_statuses.values())
    reconciliation_rate_pct = compute_rate_pct(matched_transactions, total_bank_transactions)

    reconciled_ledger = int(ledger_reconciled_counts.get(True, 0))
    unreconciled_ledger = int(ledger_reconciled_counts.get(False, 0))
    total_ledger_entries = reconciled_ledger + unreconciled_ledger
    ledger_rate_pct = compute_rate_pct(reconciled_ledger, total_ledger_entries)

    normalized_payment_counts = {
        status_key: int(ledger_payment_status_counts.get(status_key, 0))
        for status_key in ALL_LEDGER_PAYMENT_STATUSES
    }

    active_auto_matched_records = int(match_status_counts.get("auto_matched", 0))
    active_confirmed_records = int(match_status_counts.get("confirmed", 0))
    open_needs_review_records = int(match_status_counts.get("needs_review", 0))
    open_ai_suggested_records = int(match_status_counts.get("ai_suggested", 0))
    open_unmatched_records = int(match_status_counts.get("unmatched", 0))
    historical_rejected_records = int(match_status_counts.get("rejected", 0))

    stage_breakdown = {
        stage_key: int(active_stage_counts.get(stage_key, 0))
        for stage_key in ALL_MATCH_STAGES
    }

    bank_by_ccy = _merge_currency_buckets(bank_currency_buckets)
    ledger_by_ccy = _merge_currency_buckets(ledger_currency_buckets)
    all_ccy_keys = set(bank_by_ccy.keys()) | set(ledger_by_ccy.keys())
    sorted_ccys = sorted(c for c in all_ccy_keys if c != UNKNOWN_CURRENCY)
    if UNKNOWN_CURRENCY in all_ccy_keys:
        sorted_ccys.append(UNKNOWN_CURRENCY)

    currency_breakdown: list[dict[str, Any]] = []
    for ccy in sorted_ccys:
        bank_bucket = bank_by_ccy.get(ccy) or CurrencyAggregateBucket(currency=ccy)
        ledger_bucket = ledger_by_ccy.get(ccy) or CurrencyAggregateBucket(currency=ccy)
        currency_breakdown.append(
            {
                "currency": ccy,
                "is_unknown_currency": ccy == UNKNOWN_CURRENCY,
                "bank_transaction_count": bank_bucket.tx_count,
                "ledger_entry_count": ledger_bucket.tx_count,
                "bank_inflows": bank_bucket.inflows,
                "bank_outflows": bank_bucket.outflows,
                "bank_net_amount": bank_bucket.inflows + bank_bucket.outflows,
                "unreconciled_bank_count": bank_bucket.unreconciled_count,
                "unreconciled_bank_inflows": bank_bucket.unreconciled_inflows,
                "unreconciled_bank_outflows": bank_bucket.unreconciled_outflows,
                "unreconciled_bank_net_amount": bank_bucket.unreconciled_inflows + bank_bucket.unreconciled_outflows,
                "ledger_inflows": ledger_bucket.inflows,
                "ledger_outflows": ledger_bucket.outflows,
                "ledger_net_amount": ledger_bucket.inflows + ledger_bucket.outflows,
                "unreconciled_ledger_count": ledger_bucket.unreconciled_count,
                "unreconciled_ledger_inflows": ledger_bucket.unreconciled_inflows,
                "unreconciled_ledger_outflows": ledger_bucket.unreconciled_outflows,
                "unreconciled_ledger_net_amount": ledger_bucket.unreconciled_inflows + ledger_bucket.unreconciled_outflows,
            }
        )

    return {
        "workspace_id": workspace_id,
        "workspace_base_currency": normalize_currency_code(workspace_base_currency),
        "date_filter_semantics": {
            "date_from": date_from,
            "date_to": date_to,
            "bank_and_match_date_field": "bank_lines.tx_date",
            "ledger_date_field": "ledger_entries.tx_date",
        },
        "total_bank_transactions": total_bank_transactions,
        "matched_transactions": matched_transactions,
        "needs_review_transactions": needs_review_transactions,
        "unmatched_transactions": unmatched_transactions,
        "auto_matched_transactions": auto_matched,
        "confirmed_transactions": confirmed,
        "needs_review_only_transactions": needs_review_only,
        "ai_suggested_transactions": ai_suggested,
        "bank_status_counts": normalized_bank_statuses,
        "reconciliation_progress_pct": float(reconciliation_rate_pct),
        "reconciliation_rate_pct": reconciliation_rate_pct,
        "total_ledger_entries": total_ledger_entries,
        "reconciled_ledger_entries": reconciled_ledger,
        "unreconciled_ledger_entries": unreconciled_ledger,
        "ledger_reconciliation_rate_pct": ledger_rate_pct,
        "ledger_payment_status_counts": normalized_payment_counts,
        "match_record_counts": {
            "active_auto_matched": active_auto_matched_records,
            "active_confirmed": active_confirmed_records,
            "active_total": active_auto_matched_records + active_confirmed_records,
            "open_needs_review": open_needs_review_records,
            "open_ai_suggested": open_ai_suggested_records,
            "open_unmatched_records": open_unmatched_records,
            "historical_rejected": historical_rejected_records,
        },
        "stage_breakdown": stage_breakdown,
        "currencies_detected": sorted_ccys,
        "has_multiple_currencies": len(sorted_ccys) > 1,
        "has_unknown_currency": UNKNOWN_CURRENCY in all_ccy_keys,
        "currency_breakdown": currency_breakdown,
    }
