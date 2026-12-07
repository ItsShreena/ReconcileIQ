from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

SourceTypeLiteral = Literal["bank_statement", "ledger"]
DirectionLiteral = Literal["credit", "debit"]
PaymentStatusLiteral = Literal["open", "partial", "paid"]

MAX_CSV_ROWS = 50_000

_NOISE_PREFIX_RE = re.compile(
    r"\b(ach\s+debit|ach\s+credit|pos\s+purchase|wire\s+transfer|sq\s*\*|stripe\s*\*|paypal\s*\*)\b",
    re.IGNORECASE,
)
_CARD_MASK_RE = re.compile(r"(\*{2,}|\bxxxx\b)\d{2,4}", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_CURRENCY_STRIP_RE = re.compile(r"[$€£₹,\s]")

_SUPPORTED_DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%m-%d-%Y",
)

REQUIRED_FIELDS: dict[SourceTypeLiteral, tuple[str, ...]] = {
    "bank_statement": ("tx_date", "description"),
    "ledger": ("entry_identifier", "tx_date", "counterparty_name"),
}


class CsvValidationError(ValueError):
    """Raised when an uploaded CSV fails structural, encoding, or financial validation."""

    def __init__(self, message: str, row_errors: list[dict[str, str | int]] | None = None):
        super().__init__(message)
        self.message = message
        self.row_errors = row_errors or []


class CrossFileExplicitIdConflictError(ValueError):
    """Raised when an existing explicit ID reappears in the same stream with modified data."""


@dataclass(frozen=True)
class NormalizedBankRow:
    account_identifier: str | None
    external_tx_id: str | None
    tx_date: date
    description_raw: str
    description_normalized: str
    amount: Decimal
    raw_amount_str: str
    direction: DirectionLiteral
    raw_direction_str: str | None
    reference_number: str | None
    source_row_number: int
    occurrence_index: int
    content_hash: str
    row_hash: str
    source_row: dict[str, str]


@dataclass(frozen=True)
class NormalizedLedgerRow:
    account_identifier: str | None
    entry_identifier: str
    invoice_reference: str | None
    counterparty_name: str
    counterparty_normalized: str
    tx_date: date
    amount: Decimal
    raw_amount_str: str
    direction: DirectionLiteral
    raw_direction_str: str | None
    payment_status: PaymentStatusLiteral
    source_row_number: int
    occurrence_index: int
    content_hash: str
    row_hash: str
    source_row: dict[str, str]


@dataclass(frozen=True)
class CrossFileDeduplicationPlan:
    rows_to_insert: list[NormalizedBankRow] | list[NormalizedLedgerRow]
    duplicate_rows_skipped: int
    repeated_pattern_rows: int


@dataclass(frozen=True)
class CsvPreviewResult:
    headers: list[str]
    sample_rows: list[dict[str, str]]
    suggested_mapping: dict[str, str]
    detected_row_count: int


def compute_sha256_bytes(raw_bytes: bytes) -> str:
    return hashlib.sha256(raw_bytes).hexdigest()


def decode_csv_bytes(raw_bytes: bytes, max_bytes: int) -> str:
    if not raw_bytes:
        raise CsvValidationError("Uploaded CSV file is empty.")
    if len(raw_bytes) > max_bytes:
        raise CsvValidationError(f"CSV exceeds maximum allowed size of {max_bytes} bytes.")
    if b"\x00" in raw_bytes:
        raise CsvValidationError("Binary or null bytes detected in uploaded CSV file.")
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvValidationError("CSV must be valid UTF-8 encoded text.") from exc


def normalize_text(value: str) -> str:
    cleaned = _NOISE_PREFIX_RE.sub(" ", value.strip().lower())
    cleaned = _CARD_MASK_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^a-z0-9\s\-/]", " ", cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def normalize_account_stream(value: str | None) -> str:
    if not value:
        return ""
    return _WHITESPACE_RE.sub(" ", value.strip().lower())


def parse_signed_decimal(raw_value: str) -> Decimal:
    """Parse monetary input into a signed Decimal(14,2) preserving negative signs."""
    text = raw_value.strip()
    if not text:
        raise ValueError("Amount is empty.")

    is_negative = False
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
        is_negative = True

    cleaned = _CURRENCY_STRIP_RE.sub("", text)
    if not cleaned:
        raise ValueError(f"Invalid monetary value: {raw_value!r}")

    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Malformed monetary value: {raw_value!r}") from exc

    if not dec.is_finite():
        raise ValueError(f"Non-finite monetary value: {raw_value!r}")

    if is_negative:
        if dec < Decimal("0"):
            raise ValueError(f"Ambiguous double-negative monetary value: {raw_value!r}")
        dec = -dec

    quantized = dec.quantize(Decimal("0.01"))
    if dec != quantized:
        raise ValueError(
            f"Monetary value {raw_value!r} exceeds 2 decimal places (silent rounding prohibited)."
        )

    if abs(quantized) >= Decimal("1000000000000.00"):
        raise ValueError(f"Monetary value exceeds NUMERIC(14,2) capacity: {raw_value!r}")

    return quantized


def parse_transaction_date(raw_value: str, preferred_format: str = "YYYY-MM-DD") -> date:
    text = raw_value.strip()
    if not text:
        raise ValueError("Date is empty.")

    format_map = {
        "YYYY-MM-DD": "%Y-%m-%d",
        "MM/DD/YYYY": "%m/%d/%Y",
        "DD/MM/YYYY": "%d/%m/%Y",
    }
    ordered_formats: list[str] = []
    if preferred_format in format_map:
        ordered_formats.append(format_map[preferred_format])
    for fmt in _SUPPORTED_DATE_FORMATS:
        if fmt not in ordered_formats:
            ordered_formats.append(fmt)

    for fmt in ordered_formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    raise ValueError(f"Unrecognized date format: {raw_value!r}")


def parse_direction_token(raw_direction: str) -> DirectionLiteral:
    token = raw_direction.strip().lower()
    if token in {"credit", "cr", "c", "deposit", "inflow"}:
        return "credit"
    if token in {"debit", "dr", "d", "withdrawal", "outflow", "payment"}:
        return "debit"
    raise ValueError(f"Invalid credit/debit indicator: {raw_direction!r}")


def resolve_signed_amount_and_direction(
    clean_row: dict[str, str],
    column_mapping: dict[str, str],
) -> tuple[Decimal, str, DirectionLiteral, str | None]:
    """Resolve signed net amount and direction without silently stripping negative signs.

    Supports:
    1. Separate `debit_amount` & `credit_amount` columns.
    2. Single signed `amount` column (optional `direction` column).
    """
    debit_col = column_mapping.get("debit_amount", "")
    credit_col = column_mapping.get("credit_amount", "")
    amount_col = column_mapping.get("amount", "")
    direction_col = column_mapping.get("direction", "")

    if debit_col or credit_col:
        raw_debit = clean_row.get(debit_col, "").strip() if debit_col else ""
        raw_credit = clean_row.get(credit_col, "").strip() if credit_col else ""

        debit_val = parse_signed_decimal(raw_debit) if raw_debit else None
        credit_val = parse_signed_decimal(raw_credit) if raw_credit else None

        has_non_zero_debit = debit_val is not None and debit_val != Decimal("0.00")
        has_non_zero_credit = credit_val is not None and credit_val != Decimal("0.00")

        if has_non_zero_debit and has_non_zero_credit:
            raise ValueError(
                "Ambiguous row: both Debit and Credit columns contain non-zero amounts."
            )
        if not raw_debit and not raw_credit:
            raise ValueError("Both Debit and Credit columns are empty.")

        if has_non_zero_credit or (credit_val is not None and not has_non_zero_debit):
            assert credit_val is not None
            # Negative credit preserves credit reversals/refunds accurately.
            return credit_val, raw_credit, "credit", "Credit column"

        assert debit_val is not None
        # Unsigned debit (250.00) becomes -250.00 net outflow; pre-signed -250.00 stays -250.00.
        signed_debit = -debit_val if debit_val > Decimal("0.00") else debit_val
        return signed_debit, raw_debit, "debit", "Debit column"

    if not amount_col:
        raise ValueError("Either 'amount' or 'debit_amount'/'credit_amount' must be mapped.")

    raw_amount = clean_row.get(amount_col, "").strip()
    signed_dec = parse_signed_decimal(raw_amount)
    raw_dir = clean_row.get(direction_col, "").strip() if direction_col else ""

    if raw_dir:
        direction = parse_direction_token(raw_dir)
        # Never convert a negative imported value into a positive value.
        if signed_dec < Decimal("0.00"):
            return signed_dec, raw_amount, direction, raw_dir
        if direction == "debit" and signed_dec > Decimal("0.00"):
            return -signed_dec, raw_amount, "debit", raw_dir
        return signed_dec, raw_amount, direction, raw_dir

    inferred_direction: DirectionLiteral = "debit" if signed_dec < Decimal("0.00") else "credit"
    return signed_dec, raw_amount, inferred_direction, None


def parse_payment_status(raw_status: str | None) -> PaymentStatusLiteral:
    if not raw_status or not raw_status.strip():
        return "open"
    token = raw_status.strip().lower()
    if token in {"open", "unpaid", "pending"}:
        return "open"
    if token in {"partial", "partially_paid"}:
        return "partial"
    if token in {"paid", "settled", "closed"}:
        return "paid"
    raise ValueError(f"Invalid payment status: {raw_status!r}")


def suggest_column_mapping(headers: list[str], source_type: SourceTypeLiteral) -> dict[str, str]:
    heuristics: dict[SourceTypeLiteral, dict[str, tuple[str, ...]]] = {
        "bank_statement": {
            "tx_date": ("date", "tx_date", "transaction_date", "posted_date"),
            "description": ("description", "memo", "narrative", "details", "payee"),
            "amount": ("amount", "value", "tx_amount"),
            "debit_amount": ("debit", "debit_amount", "withdrawal", "dr"),
            "credit_amount": ("credit", "credit_amount", "deposit", "cr"),
            "direction": ("direction", "type", "credit_debit", "dr_cr"),
            "reference_number": ("reference", "ref", "reference_number", "check_no"),
            "external_tx_id": ("id", "tx_id", "transaction_id", "external_id"),
            "account_identifier": (
                "account",
                "account_id",
                "account_number",
                "account_name",
                "bank_account",
                "source_account",
            ),
        },
        "ledger": {
            "entry_identifier": ("entry_id", "entry_identifier", "id", "record_id"),
            "tx_date": ("date", "tx_date", "invoice_date", "bill_date"),
            "counterparty_name": ("counterparty", "customer", "vendor", "name", "party"),
            "amount": ("amount", "total", "invoice_amount"),
            "debit_amount": ("debit", "debit_amount"),
            "credit_amount": ("credit", "credit_amount"),
            "invoice_reference": ("invoice", "invoice_ref", "invoice_reference", "ref"),
            "direction": ("direction", "type", "credit_debit"),
            "payment_status": ("status", "payment_status"),
            "account_identifier": ("account", "account_id", "ledger_book", "source_stream"),
        },
    }

    suggested: dict[str, str] = {}
    normalized_headers = {h: re.sub(r"[^a-z0-9]", "", h.lower()) for h in headers}
    for target_field, candidates in heuristics[source_type].items():
        clean_candidates = [re.sub(r"[^a-z0-9]", "", c) for c in candidates]
        matched_header: str | None = None
        for header, clean_header in normalized_headers.items():
            if clean_header in clean_candidates:
                matched_header = header
                break
        if matched_header is None:
            long_candidates = [c for c in clean_candidates if len(c) >= 4]
            for header, clean_header in normalized_headers.items():
                if any(c in clean_header for c in long_candidates):
                    matched_header = header
                    break
        if matched_header is not None:
            suggested[target_field] = matched_header
    return suggested


def preview_csv(
    raw_bytes: bytes,
    max_bytes: int,
    source_type: SourceTypeLiteral = "bank_statement",
    sample_limit: int = 20,
) -> CsvPreviewResult:
    text = decode_csv_bytes(raw_bytes, max_bytes=max_bytes)
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if len(rows) < 2:
        raise CsvValidationError("CSV must contain a header row and at least one data row.")

    headers = [h.strip() for h in rows[0]]
    if not any(headers) or len(set(headers)) != len(headers):
        raise CsvValidationError("CSV headers must be non-empty and unique.")

    data_rows = [r for r in rows[1:] if any(cell.strip() for cell in r)]
    if not data_rows:
        raise CsvValidationError("CSV contains no non-empty data rows.")

    sample_rows: list[dict[str, str]] = []
    for raw_row in data_rows[:sample_limit]:
        sample_rows.append(
            {
                header: (raw_row[idx].strip() if idx < len(raw_row) else "")
                for idx, header in enumerate(headers)
            }
        )

    return CsvPreviewResult(
        headers=headers,
        sample_rows=sample_rows,
        suggested_mapping=suggest_column_mapping(headers, source_type),
        detected_row_count=len(data_rows),
    )


def validate_and_normalize_csv(
    raw_bytes: bytes,
    workspace_id: str,
    source_type: SourceTypeLiteral,
    column_mapping: dict[str, str],
    max_bytes: int,
    preferred_date_format: str = "YYYY-MM-DD",
    default_source_stream: str | None = None,
) -> list[NormalizedBankRow] | list[NormalizedLedgerRow]:
    text = decode_csv_bytes(raw_bytes, max_bytes=max_bytes)

    missing_mappings = [f for f in REQUIRED_FIELDS[source_type] if not column_mapping.get(f)]
    has_amount_mapping = bool(column_mapping.get("amount")) or (
        bool(column_mapping.get("debit_amount")) and bool(column_mapping.get("credit_amount"))
    )
    if not has_amount_mapping:
        missing_mappings.append("amount (or both debit_amount & credit_amount)")

    if missing_mappings:
        raise CsvValidationError(
            f"Missing required column mappings for {source_type}: {', '.join(missing_mappings)}"
        )

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise CsvValidationError("CSV header row is missing.")

    header_set = {h.strip() for h in reader.fieldnames if h}
    for target_field, csv_col in column_mapping.items():
        if csv_col and csv_col not in header_set:
            raise CsvValidationError(
                f"Mapped column {csv_col!r} for {target_field!r} does not exist in CSV headers."
            )

    clean_default_stream = (default_source_stream or "").strip() or None
    bank_rows: list[NormalizedBankRow] = []
    ledger_rows: list[NormalizedLedgerRow] = []
    row_errors: list[dict[str, str | int]] = []
    occurrence_counts: dict[str, int] = {}
    seen_explicit_ids: set[tuple[str, str]] = set()

    for row_idx, raw_row in enumerate(reader, start=2):
        if row_idx - 1 > MAX_CSV_ROWS:
            raise CsvValidationError(f"CSV exceeds maximum row limit of {MAX_CSV_ROWS}.")

        if None in raw_row or any(isinstance(v, list) for v in raw_row.values()):
            row_errors.append(
                {
                    "row": row_idx,
                    "error": "Row column count exceeds CSV header count (check unquoted commas).",
                }
            )
            if len(row_errors) >= 25:
                break
            continue

        clean_row = {
            k.strip(): (v or "").strip()
            for k, v in raw_row.items()
            if k is not None and not isinstance(v, list)
        }
        if not any(clean_row.values()):
            continue

        try:
            acct_col = column_mapping.get("account_identifier", "")
            acct_raw = (clean_row.get(acct_col, "") if acct_col else "") or clean_default_stream
            acct_id = acct_raw.strip()[:128] if acct_raw and acct_raw.strip() else None
            acct_norm = normalize_account_stream(acct_id)

            if source_type == "bank_statement":
                tx_date = parse_transaction_date(
                    clean_row.get(column_mapping["tx_date"], ""),
                    preferred_format=preferred_date_format,
                )
                desc_raw = clean_row.get(column_mapping["description"], "")
                if not desc_raw:
                    raise ValueError("Bank description is empty.")

                signed_amount, raw_amount_str, direction, raw_dir_str = (
                    resolve_signed_amount_and_direction(clean_row, column_mapping)
                )
                ref_num = clean_row.get(column_mapping.get("reference_number", ""), "") or None
                ext_id = clean_row.get(column_mapping.get("external_tx_id", ""), "") or None
                if ext_id:
                    explicit_key = (ext_id, acct_norm)
                    if explicit_key in seen_explicit_ids:
                        raise ValueError(
                            f"Duplicate explicit external_tx_id {ext_id!r} within CSV."
                        )
                    seen_explicit_ids.add(explicit_key)

                desc_norm = normalize_text(desc_raw)
                content_digest_input = "|".join(
                    [
                        workspace_id,
                        acct_norm,
                        tx_date.isoformat(),
                        str(signed_amount),
                        direction,
                        desc_norm,
                        ref_num or "",
                        ext_id or "",
                    ]
                )
                content_hash = hashlib.sha256(content_digest_input.encode("utf-8")).hexdigest()
                occurrence_index = occurrence_counts.get(content_hash, 0) + 1
                occurrence_counts[content_hash] = occurrence_index
                row_hash = hashlib.sha256(
                    f"{content_hash}|{occurrence_index}".encode("utf-8")
                ).hexdigest()

                bank_rows.append(
                    NormalizedBankRow(
                        account_identifier=acct_id,
                        external_tx_id=ext_id,
                        tx_date=tx_date,
                        description_raw=desc_raw,
                        description_normalized=desc_norm,
                        amount=signed_amount,
                        raw_amount_str=raw_amount_str,
                        direction=direction,
                        raw_direction_str=raw_dir_str,
                        reference_number=ref_num,
                        source_row_number=row_idx,
                        occurrence_index=occurrence_index,
                        content_hash=content_hash,
                        row_hash=row_hash,
                        source_row=clean_row,
                    )
                )
            else:
                entry_id = clean_row.get(column_mapping["entry_identifier"], "")
                if not entry_id:
                    raise ValueError("Ledger entry_identifier is empty.")
                explicit_key = (entry_id, acct_norm)
                if explicit_key in seen_explicit_ids:
                    raise ValueError(
                        f"Duplicate explicit entry_identifier {entry_id!r} within CSV."
                    )
                seen_explicit_ids.add(explicit_key)

                tx_date = parse_transaction_date(
                    clean_row.get(column_mapping["tx_date"], ""),
                    preferred_format=preferred_date_format,
                )
                counterparty_raw = clean_row.get(column_mapping["counterparty_name"], "")
                if not counterparty_raw:
                    raise ValueError("Counterparty name is empty.")

                signed_amount, raw_amount_str, direction, raw_dir_str = (
                    resolve_signed_amount_and_direction(clean_row, column_mapping)
                )
                invoice_ref = clean_row.get(column_mapping.get("invoice_reference", ""), "") or None
                payment_status = parse_payment_status(
                    clean_row.get(column_mapping.get("payment_status", ""), "")
                )
                counterparty_norm = normalize_text(counterparty_raw)

                content_digest_input = "|".join(
                    [
                        workspace_id,
                        acct_norm,
                        entry_id,
                        tx_date.isoformat(),
                        str(signed_amount),
                        direction,
                        counterparty_norm,
                        invoice_ref or "",
                    ]
                )
                content_hash = hashlib.sha256(content_digest_input.encode("utf-8")).hexdigest()
                occurrence_index = occurrence_counts.get(content_hash, 0) + 1
                occurrence_counts[content_hash] = occurrence_index
                row_hash = hashlib.sha256(
                    f"{content_hash}|{occurrence_index}".encode("utf-8")
                ).hexdigest()

                ledger_rows.append(
                    NormalizedLedgerRow(
                        account_identifier=acct_id,
                        entry_identifier=entry_id,
                        invoice_reference=invoice_ref,
                        counterparty_name=counterparty_raw,
                        counterparty_normalized=counterparty_norm,
                        tx_date=tx_date,
                        amount=signed_amount,
                        raw_amount_str=raw_amount_str,
                        direction=direction,
                        raw_direction_str=raw_dir_str,
                        payment_status=payment_status,
                        source_row_number=row_idx,
                        occurrence_index=occurrence_index,
                        content_hash=content_hash,
                        row_hash=row_hash,
                        source_row=clean_row,
                    )
                )
        except ValueError as exc:
            row_errors.append({"row": row_idx, "error": str(exc)})
            if len(row_errors) >= 25:
                break

    if row_errors:
        raise CsvValidationError(
            f"Validation failed on {len(row_errors)} row(s).",
            row_errors=row_errors,
        )

    if source_type == "bank_statement":
        if not bank_rows:
            raise CsvValidationError("No valid transaction rows found in CSV.")
        return bank_rows

    if not ledger_rows:
        raise CsvValidationError("No valid transaction rows found in CSV.")
    return ledger_rows


def plan_cross_file_deduplication(
    normalized_rows: list[NormalizedBankRow] | list[NormalizedLedgerRow],
    *,
    existing_row_hashes: set[str],
    existing_explicit_hashes: dict[tuple[str, str], set[str]],
) -> CrossFileDeduplicationPlan:
    """Determine which rows to insert vs. safely skip across statement uploads.

    - Matching `(explicit_id, acct_norm)` with identical `row_hash` -> skip as cross-file duplicate.
    - Matching `(explicit_id, acct_norm)` with different `row_hash` -> raise conflict (never overwrite/discard).
    - Matching `row_hash` (occurrence-indexed) -> skip as cross-file duplicate.
    - Otherwise -> insert, preserving intra-file repeated patterns (`occurrence_index >= 1`).
    """
    rows_to_insert: list[NormalizedBankRow] | list[NormalizedLedgerRow] = []
    duplicate_skipped = 0
    repeated_pattern_rows = 0

    for row in normalized_rows:
        if row.occurrence_index > 1:
            repeated_pattern_rows += 1

        acct_norm = normalize_account_stream(row.account_identifier)
        explicit_id = (
            row.external_tx_id
            if isinstance(row, NormalizedBankRow)
            else row.entry_identifier
        )

        if explicit_id:
            persisted_hashes = existing_explicit_hashes.get((explicit_id, acct_norm))
            if persisted_hashes is not None:
                if row.row_hash in persisted_hashes:
                    duplicate_skipped += 1
                    continue
                raise CrossFileExplicitIdConflictError(
                    f"Explicit transaction identifier {explicit_id!r} already exists in this "
                    "account stream with different transaction fields."
                )

        if row.row_hash in existing_row_hashes:
            duplicate_skipped += 1
            continue

        rows_to_insert.append(row)  # type: ignore[arg-type]

    return CrossFileDeduplicationPlan(
        rows_to_insert=rows_to_insert,
        duplicate_rows_skipped=duplicate_skipped,
        repeated_pattern_rows=repeated_pattern_rows,
    )
