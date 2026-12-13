from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.reconciliation import (
    BankLine,
    ImportSourceType,
    ImportStatus,
    LedgerEntry,
    LedgerPaymentStatus,
    Statement,
    TransactionDirection,
    Workspace,
)
from app.services.audit_service import record_audit_event
from app.services.normalization import (
    CrossFileExplicitIdConflictError,
    CsvValidationError,
    NormalizedBankRow,
    NormalizedLedgerRow,
    compute_sha256_bytes,
    normalize_account_stream,
    plan_cross_file_deduplication,
    validate_and_normalize_csv,
)

_QUERY_CHUNK_SIZE = 5_000


def _chunked(values: list[str], size: int = _QUERY_CHUNK_SIZE):
    for idx in range(0, len(values), size):
        yield values[idx : idx + size]


def ingest_csv_statement(
    db: Session,
    *,
    workspace: Workspace,
    user_id: uuid.UUID,
    source_type: ImportSourceType,
    filename: str,
    raw_bytes: bytes,
    column_mapping: dict[str, str],
    source_stream: str | None = None,
    archive_fn: Callable[[Statement], Any] | None = None,
    rollback_archive_fn: Callable[[Any], None] | None = None,
) -> Statement:
    """Ingest a bank statement or ledger CSV inside a single atomic DB transaction.

    Deduplication strategy:
    1. File-level SHA-256 prevents identical file re-imports (409 Conflict).
    2. Intra-file repeated identical transactions receive distinct occurrence_index values
       (1, 2, ...) keyed by content_hash (including normalized account_identifier when available).
    3. Cross-file overlapping rows matching an already-persisted occurrence-indexed row_hash
       (or identical explicit ID + row_hash in the same stream) are skipped with audit logging;
       conflicting payloads for an already-persisted explicit ID raise 409 Conflict.
    """
    settings = get_settings()
    file_sha256 = compute_sha256_bytes(raw_bytes)
    clean_stream = (source_stream or "").strip()[:128] or None

    existing_statement = db.scalar(
        select(Statement).where(
            Statement.workspace_id == workspace.id,
            Statement.source_type == source_type,
            Statement.file_sha256 == file_sha256,
            Statement.source_stream == clean_stream,
        )
    )
    if existing_statement:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Duplicate import rejected: file SHA-256 ({file_sha256[:12]}...) "
                f"was already imported as '{existing_statement.filename}'."
            ),
        )

    try:
        normalized_rows = validate_and_normalize_csv(
            raw_bytes=raw_bytes,
            workspace_id=str(workspace.id),
            source_type=source_type.value,
            column_mapping=column_mapping,
            max_bytes=settings.MAX_CSV_UPLOAD_BYTES,
            preferred_date_format=workspace.date_format,
            default_source_stream=clean_stream,
        )
    except CsvValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": exc.message, "row_errors": exc.row_errors},
        ) from exc

    archived_artifact: Any | None = None
    try:
        statement = Statement(
            workspace_id=workspace.id,
            uploaded_by=user_id,
            source_type=source_type,
            filename=filename[:255],
            source_stream=clean_stream,
            file_sha256=file_sha256,
            file_size_bytes=len(raw_bytes),
            column_mapping=column_mapping,
            status=ImportStatus.PROCESSING,
        )
        db.add(statement)
        db.flush()

        candidate_hashes = [row.row_hash for row in normalized_rows]
        existing_hashes: set[str] = set()
        existing_explicit_hashes: dict[tuple[str, str], set[str]] = defaultdict(set)

        if source_type == ImportSourceType.BANK_STATEMENT:
            for batch in _chunked(candidate_hashes):
                existing_hashes.update(
                    db.scalars(
                        select(BankLine.row_hash).where(
                            BankLine.workspace_id == workspace.id,
                            BankLine.row_hash.in_(batch),
                        )
                    ).all()
                )
            explicit_ids = [
                r.external_tx_id
                for r in normalized_rows
                if isinstance(r, NormalizedBankRow) and r.external_tx_id
            ]
            for batch in _chunked(explicit_ids):
                bank_rows = db.execute(
                    select(
                        BankLine.external_tx_id,
                        BankLine.account_identifier,
                        BankLine.row_hash,
                    ).where(
                        BankLine.workspace_id == workspace.id,
                        BankLine.external_tx_id.in_(batch),
                    )
                ).all()
                for ext_id, acct_id, r_hash in bank_rows:
                    if ext_id:
                        existing_explicit_hashes[
                            (ext_id, normalize_account_stream(acct_id))
                        ].add(r_hash)
        else:
            for batch in _chunked(candidate_hashes):
                existing_hashes.update(
                    db.scalars(
                        select(LedgerEntry.row_hash).where(
                            LedgerEntry.workspace_id == workspace.id,
                            LedgerEntry.row_hash.in_(batch),
                        )
                    ).all()
                )
            explicit_ids = [
                r.entry_identifier
                for r in normalized_rows
                if isinstance(r, NormalizedLedgerRow)
            ]
            for batch in _chunked(explicit_ids):
                ledger_rows = db.execute(
                    select(
                        LedgerEntry.entry_identifier,
                        LedgerEntry.account_identifier,
                        LedgerEntry.row_hash,
                    ).where(
                        LedgerEntry.workspace_id == workspace.id,
                        LedgerEntry.entry_identifier.in_(batch),
                    )
                ).all()
                for entry_id, acct_id, r_hash in ledger_rows:
                    existing_explicit_hashes[
                        (entry_id, normalize_account_stream(acct_id))
                    ].add(r_hash)

        try:
            plan = plan_cross_file_deduplication(
                normalized_rows,
                existing_row_hashes=existing_hashes,
                existing_explicit_hashes=dict(existing_explicit_hashes),
            )
        except CrossFileExplicitIdConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

        for row in plan.rows_to_insert:
            if source_type == ImportSourceType.BANK_STATEMENT:
                assert isinstance(row, NormalizedBankRow)
                db.add(
                    BankLine(
                        workspace_id=workspace.id,
                        statement_id=statement.id,
                        account_identifier=row.account_identifier,
                        external_tx_id=row.external_tx_id,
                        tx_date=row.tx_date,
                        description_raw=row.description_raw,
                        description_normalized=row.description_normalized,
                        amount=row.amount,
                        raw_amount_str=row.raw_amount_str,
                        direction=TransactionDirection(row.direction),
                        raw_direction_str=row.raw_direction_str,
                        reference_number=row.reference_number,
                        source_row_number=row.source_row_number,
                        occurrence_index=row.occurrence_index,
                        content_hash=row.content_hash,
                        row_hash=row.row_hash,
                        source_row=row.source_row,
                    )
                )
            else:
                assert isinstance(row, NormalizedLedgerRow)
                db.add(
                    LedgerEntry(
                        workspace_id=workspace.id,
                        statement_id=statement.id,
                        account_identifier=row.account_identifier,
                        entry_identifier=row.entry_identifier,
                        invoice_reference=row.invoice_reference,
                        counterparty_name=row.counterparty_name,
                        counterparty_normalized=row.counterparty_normalized,
                        tx_date=row.tx_date,
                        amount=row.amount,
                        raw_amount_str=row.raw_amount_str,
                        direction=TransactionDirection(row.direction),
                        raw_direction_str=row.raw_direction_str,
                        payment_status=LedgerPaymentStatus(row.payment_status),
                        source_row_number=row.source_row_number,
                        occurrence_index=row.occurrence_index,
                        content_hash=row.content_hash,
                        row_hash=row.row_hash,
                        source_row=row.source_row,
                    )
                )

        inserted_count = len(plan.rows_to_insert)
        statement.row_count = inserted_count
        statement.duplicate_rows_skipped = plan.duplicate_rows_skipped
        statement.status = ImportStatus.COMPLETED

        record_audit_event(
            db,
            workspace_id=workspace.id,
            actor_user_id=user_id,
            entity_type="statement",
            entity_id=statement.id,
            action="statement.imported",
            previous_value=None,
            updated_value={
                "source_type": source_type.value,
                "filename": statement.filename,
                "source_stream": clean_stream,
                "file_sha256": file_sha256,
                "rows_inserted": inserted_count,
                "cross_file_duplicates_skipped": plan.duplicate_rows_skipped,
                "repeated_pattern_rows_preserved": plan.repeated_pattern_rows,
            },
            reason="CSV upload validated, normalized, and persisted with source preservation.",
        )

        # Flush SQL changes so statement.id and server-default statement.created_at exist
        # and unique constraints are verified BEFORE archiving the raw CSV to storage.
        db.flush()
        if archive_fn is not None:
            archived_artifact = archive_fn(statement)

        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if archived_artifact is not None and rollback_archive_fn is not None:
            try:
                rollback_archive_fn(archived_artifact)
            except Exception:
                pass
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Concurrent duplicate import or duplicate transaction hash detected.",
        ) from exc
    except Exception:
        db.rollback()
        if archived_artifact is not None and rollback_archive_fn is not None:
            try:
                rollback_archive_fn(archived_artifact)
            except Exception:
                pass
        raise

    db.refresh(statement)
    return statement
