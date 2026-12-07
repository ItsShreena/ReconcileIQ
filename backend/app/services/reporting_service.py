"""Workspace-scoped PostgreSQL reporting aggregations and streaming CSV export."""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Iterable, Iterator, Literal

from sqlalchemy import and_, case, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.models.reconciliation import (
    BankLine,
    BankLineStatus,
    LedgerEntry,
    Match,
    MatchStatus,
    Workspace,
)
from app.schemas.reconciliation import ReconciliationSummaryDTO
from app.services.currency_policy import (
    CURRENCY_FIELD_KEYS,
    resolve_currency_tags,
    resolve_record_currency,
)
from app.services.reporting_policy import (
    MATCH_STATUS_PRIORITY,
    CurrencyAggregateBucket,
    ReportCsvRowInput,
    build_reconciliation_summary_dict,
    is_match_authoritative_for_bank_status,
    iter_csv_utf8_chunks,
    quantize_money,
    strip_non_authoritative_match_fields,
    validate_export_scope,
    validate_report_date_range,
)

ExportScope = Literal["full", "matched", "unmatched", "review"]


def _currency_tags_subquery(source_row_col):
    safe_obj = case(
        (func.jsonb_typeof(source_row_col) == "object", source_row_col),
        else_=literal({}, type_=JSONB),
    )
    kv = func.jsonb_each(safe_obj).table_valued("key", "value").alias("kv")
    key_norm = func.lower(func.replace(func.btrim(kv.c.key), " ", "_"))
    return (
        select(
            func.coalesce(
                func.jsonb_agg(func.jsonb_build_array(kv.c.key, kv.c.value)),
                literal([], type_=JSONB),
            )
        )
        .select_from(kv)
        .where(key_norm.in_(tuple(CURRENCY_FIELD_KEYS)))
        .scalar_subquery()
    )


def _query_bank_currency_buckets(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    workspace_base_currency: str,
    bank_filters: list,
) -> list[CurrencyAggregateBucket]:
    tags_subq = _currency_tags_subquery(BankLine.source_row)
    base_q = (
        select(
            tags_subq.label("currency_tags"),
            BankLine.amount.label("amount"),
            BankLine.reconciliation_status.label("reconciliation_status"),
        )
        .where(*bank_filters)
        .subquery("bank_currency_rows")
    )

    unreconciled_cond = base_q.c.reconciliation_status.notin_(
        (BankLineStatus.AUTO_MATCHED, BankLineStatus.CONFIRMED)
    )
    stmt = (
        select(
            base_q.c.currency_tags,
            func.count().label("tx_count"),
            func.coalesce(func.sum(case((base_q.c.amount > 0, base_q.c.amount), else_=0)), 0),
            func.coalesce(func.sum(case((base_q.c.amount < 0, base_q.c.amount), else_=0)), 0),
            func.coalesce(func.sum(case((unreconciled_cond, 1), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case((and_(unreconciled_cond, base_q.c.amount > 0), base_q.c.amount), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((and_(unreconciled_cond, base_q.c.amount < 0), base_q.c.amount), else_=0)
                ),
                0,
            ),
        )
        .group_by(base_q.c.currency_tags)
    )

    buckets: list[CurrencyAggregateBucket] = []
    for row in db.execute(stmt).all():
        tags = row[0] or []
        resolved_ccy = resolve_currency_tags(tags, workspace_base_currency).code
        buckets.append(
            CurrencyAggregateBucket(
                currency=resolved_ccy,
                tx_count=int(row[1] or 0),
                inflows=quantize_money(row[2]),
                outflows=quantize_money(row[3]),
                unreconciled_count=int(row[4] or 0),
                unreconciled_inflows=quantize_money(row[5]),
                unreconciled_outflows=quantize_money(row[6]),
            )
        )
    return buckets


def _query_ledger_currency_buckets(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    workspace_base_currency: str,
    ledger_filters: list,
) -> list[CurrencyAggregateBucket]:
    tags_subq = _currency_tags_subquery(LedgerEntry.source_row)
    base_q = (
        select(
            tags_subq.label("currency_tags"),
            LedgerEntry.amount.label("amount"),
            LedgerEntry.is_reconciled.label("is_reconciled"),
        )
        .where(*ledger_filters)
        .subquery("ledger_currency_rows")
    )

    unreconciled_cond = base_q.c.is_reconciled.is_(False)
    stmt = (
        select(
            base_q.c.currency_tags,
            func.count().label("tx_count"),
            func.coalesce(func.sum(case((base_q.c.amount > 0, base_q.c.amount), else_=0)), 0),
            func.coalesce(func.sum(case((base_q.c.amount < 0, base_q.c.amount), else_=0)), 0),
            func.coalesce(func.sum(case((unreconciled_cond, 1), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case((and_(unreconciled_cond, base_q.c.amount > 0), base_q.c.amount), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((and_(unreconciled_cond, base_q.c.amount < 0), base_q.c.amount), else_=0)
                ),
                0,
            ),
        )
        .group_by(base_q.c.currency_tags)
    )

    buckets: list[CurrencyAggregateBucket] = []
    for row in db.execute(stmt).all():
        tags = row[0] or []
        resolved_ccy = resolve_currency_tags(tags, workspace_base_currency).code
        buckets.append(
            CurrencyAggregateBucket(
                currency=resolved_ccy,
                tx_count=int(row[1] or 0),
                inflows=quantize_money(row[2]),
                outflows=quantize_money(row[3]),
                unreconciled_count=int(row[4] or 0),
                unreconciled_inflows=quantize_money(row[5]),
                unreconciled_outflows=quantize_money(row[6]),
            )
        )
    return buckets


def get_workspace_reconciliation_summary(
    db: Session,
    *,
    workspace: Workspace,
    date_from: date | str | None = None,
    date_to: date | str | None = None,
) -> ReconciliationSummaryDTO:
    parsed_from, parsed_to = validate_report_date_range(date_from, date_to)

    bank_date_filters: list = []
    ledger_date_filters: list = []
    if parsed_from is not None:
        bank_date_filters.append(BankLine.tx_date >= parsed_from)
        ledger_date_filters.append(LedgerEntry.tx_date >= parsed_from)
    if parsed_to is not None:
        bank_date_filters.append(BankLine.tx_date <= parsed_to)
        ledger_date_filters.append(LedgerEntry.tx_date <= parsed_to)

    bank_filters = [BankLine.workspace_id == workspace.id, *bank_date_filters]
    ledger_filters = [LedgerEntry.workspace_id == workspace.id, *ledger_date_filters]

    bank_status_rows = db.execute(
        select(BankLine.reconciliation_status, func.count(func.distinct(BankLine.id)))
        .where(*bank_filters)
        .group_by(BankLine.reconciliation_status)
    ).all()
    bank_status_counts = {
        (status_val.value if hasattr(status_val, "value") else str(status_val)): int(cnt)
        for status_val, cnt in bank_status_rows
    }

    ledger_rec_rows = db.execute(
        select(LedgerEntry.is_reconciled, func.count(func.distinct(LedgerEntry.id)))
        .where(*ledger_filters)
        .group_by(LedgerEntry.is_reconciled)
    ).all()
    ledger_reconciled_counts = {bool(is_rec): int(cnt) for is_rec, cnt in ledger_rec_rows}

    ledger_pay_rows = db.execute(
        select(LedgerEntry.payment_status, func.count(func.distinct(LedgerEntry.id)))
        .where(*ledger_filters)
        .group_by(LedgerEntry.payment_status)
    ).all()
    ledger_payment_status_counts = {
        (pay_val.value if hasattr(pay_val, "value") else str(pay_val)): int(cnt)
        for pay_val, cnt in ledger_pay_rows
    }

    match_status_rows = db.execute(
        select(Match.status, func.count(func.distinct(Match.id)))
        .join(BankLine, BankLine.id == Match.bank_line_id)
        .where(
            Match.workspace_id == workspace.id,
            BankLine.workspace_id == workspace.id,
            *bank_date_filters,
        )
        .group_by(Match.status)
    ).all()
    match_status_counts = {
        (status_val.value if hasattr(status_val, "value") else str(status_val)): int(cnt)
        for status_val, cnt in match_status_rows
    }

    active_stage_rows = db.execute(
        select(Match.match_stage, func.count(func.distinct(Match.bank_line_id)))
        .join(BankLine, BankLine.id == Match.bank_line_id)
        .where(
            Match.workspace_id == workspace.id,
            BankLine.workspace_id == workspace.id,
            Match.status.in_((MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED)),
            *bank_date_filters,
        )
        .group_by(Match.match_stage)
    ).all()
    active_stage_counts = {
        (stage_val.value if hasattr(stage_val, "value") else str(stage_val)): int(cnt)
        for stage_val, cnt in active_stage_rows
    }

    bank_currency_buckets = _query_bank_currency_buckets(
        db,
        workspace_id=workspace.id,
        workspace_base_currency=workspace.base_currency,
        bank_filters=bank_filters,
    )
    ledger_currency_buckets = _query_ledger_currency_buckets(
        db,
        workspace_id=workspace.id,
        workspace_base_currency=workspace.base_currency,
        ledger_filters=ledger_filters,
    )

    payload = build_reconciliation_summary_dict(
        workspace_id=str(workspace.id),
        workspace_base_currency=workspace.base_currency,
        date_from=parsed_from,
        date_to=parsed_to,
        bank_status_counts=bank_status_counts,
        ledger_reconciled_counts=ledger_reconciled_counts,
        ledger_payment_status_counts=ledger_payment_status_counts,
        match_status_counts=match_status_counts,
        active_stage_counts=active_stage_counts,
        bank_currency_buckets=bank_currency_buckets,
        ledger_currency_buckets=ledger_currency_buckets,
    )
    return ReconciliationSummaryDTO.model_validate(payload)


def _scope_bank_statuses(scope: str) -> tuple[BankLineStatus, ...] | None:
    if scope == "full":
        return None
    if scope == "matched":
        return (BankLineStatus.AUTO_MATCHED, BankLineStatus.CONFIRMED)
    if scope == "unmatched":
        return (BankLineStatus.UNMATCHED,)
    if scope == "review":
        return (BankLineStatus.NEEDS_REVIEW, BankLineStatus.AI_SUGGESTED)
    raise ValueError(f"Unsupported export scope '{scope}'.")


def _scope_match_join_condition(scope: str, workspace_id: uuid.UUID):
    base = [
        Match.bank_line_id == BankLine.id,
        Match.workspace_id == workspace_id,
        Match.status != MatchStatus.REJECTED,
    ]
    if scope == "matched":
        base.append(Match.status.in_((MatchStatus.AUTO_MATCHED, MatchStatus.CONFIRMED)))
    elif scope == "review":
        base.append(Match.status.in_((MatchStatus.NEEDS_REVIEW, MatchStatus.AI_SUGGESTED)))
    elif scope == "unmatched":
        base.append(Match.status == MatchStatus.UNMATCHED)
    return and_(*base)


def _enum_str(value) -> str | None:
    if value is None:
        return None
    return value.value if hasattr(value, "value") else str(value)


def _row_to_csv_input(row, workspace_base_currency: str) -> ReportCsvRowInput:
    bank_ccy = resolve_record_currency(row.bank_source_row, workspace_base_currency)
    ledger_ccy = (
        resolve_record_currency(row.ledger_source_row, workspace_base_currency)
        if row.ledger_entry_id is not None
        else None
    )
    return ReportCsvRowInput(
        bank_line_id=str(row.bank_line_id),
        bank_tx_date=row.bank_tx_date,
        bank_account_identifier=row.bank_account_identifier,
        bank_reference_number=row.bank_reference_number,
        bank_external_tx_id=row.bank_external_tx_id,
        bank_description_raw=row.bank_description_raw,
        bank_direction=_enum_str(row.bank_direction) or "",
        bank_currency=bank_ccy,
        bank_amount=Decimal(row.bank_amount),
        bank_reconciliation_status=_enum_str(row.bank_reconciliation_status) or "",
        match_id=str(row.match_id) if row.match_id is not None else None,
        match_status=_enum_str(row.match_status),
        match_stage=_enum_str(row.match_stage),
        confidence_score=Decimal(row.confidence_score) if row.confidence_score is not None else None,
        decision_reason=row.decision_reason,
        reviewed_at=row.reviewed_at,
        ledger_entry_id=str(row.ledger_entry_id) if row.ledger_entry_id is not None else None,
        ledger_tx_date=row.ledger_tx_date,
        ledger_account_identifier=row.ledger_account_identifier,
        ledger_entry_identifier=row.ledger_entry_identifier,
        ledger_invoice_reference=row.ledger_invoice_reference,
        ledger_counterparty_name=row.ledger_counterparty_name,
        ledger_direction=_enum_str(row.ledger_direction),
        ledger_currency=ledger_ccy,
        ledger_amount=Decimal(row.ledger_amount) if row.ledger_amount is not None else None,
        ledger_payment_status=_enum_str(row.ledger_payment_status),
    )


def _iter_deduped_export_rows(
    db: Session,
    *,
    workspace: Workspace,
    scope: str,
    date_from: date | None,
    date_to: date | None,
) -> Iterator[ReportCsvRowInput]:
    filters: list = [BankLine.workspace_id == workspace.id]
    scoped_statuses = _scope_bank_statuses(scope)
    if scoped_statuses is not None:
        filters.append(BankLine.reconciliation_status.in_(scoped_statuses))
    if date_from is not None:
        filters.append(BankLine.tx_date >= date_from)
    if date_to is not None:
        filters.append(BankLine.tx_date <= date_to)

    stmt = (
        select(
            BankLine.id.label("bank_line_id"),
            BankLine.tx_date.label("bank_tx_date"),
            BankLine.account_identifier.label("bank_account_identifier"),
            BankLine.reference_number.label("bank_reference_number"),
            BankLine.external_tx_id.label("bank_external_tx_id"),
            BankLine.description_raw.label("bank_description_raw"),
            BankLine.direction.label("bank_direction"),
            BankLine.amount.label("bank_amount"),
            BankLine.reconciliation_status.label("bank_reconciliation_status"),
            BankLine.source_row.label("bank_source_row"),
            Match.id.label("match_id"),
            Match.status.label("match_status"),
            Match.match_stage.label("match_stage"),
            Match.confidence_score.label("confidence_score"),
            Match.decision_reason.label("decision_reason"),
            Match.reviewed_at.label("reviewed_at"),
            LedgerEntry.id.label("ledger_entry_id"),
            LedgerEntry.tx_date.label("ledger_tx_date"),
            LedgerEntry.account_identifier.label("ledger_account_identifier"),
            LedgerEntry.entry_identifier.label("ledger_entry_identifier"),
            LedgerEntry.invoice_reference.label("ledger_invoice_reference"),
            LedgerEntry.counterparty_name.label("ledger_counterparty_name"),
            LedgerEntry.direction.label("ledger_direction"),
            LedgerEntry.amount.label("ledger_amount"),
            LedgerEntry.payment_status.label("ledger_payment_status"),
            LedgerEntry.source_row.label("ledger_source_row"),
        )
        .select_from(BankLine)
        .outerjoin(
            Match,
            _scope_match_join_condition(scope, workspace.id),
        )
        .outerjoin(
            LedgerEntry,
            and_(
                LedgerEntry.id == Match.ledger_entry_id,
                LedgerEntry.workspace_id == workspace.id,
            ),
        )
        .where(*filters)
        .order_by(
            BankLine.tx_date.asc(),
            BankLine.created_at.asc(),
            BankLine.source_row_number.asc(),
            BankLine.occurrence_index.asc(),
            BankLine.id.asc(),
            Match.created_at.desc(),
        )
    )

    result = db.execute(stmt.execution_options(stream_results=True, yield_per=500))
    current_bank_id: uuid.UUID | None = None
    best_candidate: ReportCsvRowInput | None = None
    best_priority = -1

    def _normalize_candidate(raw_row) -> tuple[int, ReportCsvRowInput]:
        csv_row = _row_to_csv_input(raw_row, workspace.base_currency)
        b_status = csv_row.bank_reconciliation_status
        m_status = csv_row.match_status
        if is_match_authoritative_for_bank_status(b_status, m_status, scope=scope):
            if b_status == BankLineStatus.UNMATCHED.value and csv_row.ledger_entry_id is not None:
                return 0, strip_non_authoritative_match_fields(csv_row)
            return MATCH_STATUS_PRIORITY.get(m_status or "", 0), csv_row
        return 0, strip_non_authoritative_match_fields(csv_row)

    try:
        for row in result:
            prio, candidate = _normalize_candidate(row)
            if current_bank_id is None:
                current_bank_id = row.bank_line_id
                best_candidate = candidate
                best_priority = prio
                continue

            if row.bank_line_id == current_bank_id:
                if prio > best_priority:
                    best_candidate = candidate
                    best_priority = prio
                continue

            assert best_candidate is not None
            yield best_candidate
            current_bank_id = row.bank_line_id
            best_candidate = candidate
            best_priority = prio

        if best_candidate is not None:
            yield best_candidate
    finally:
        result.close()


def stream_workspace_report_csv(
    db: Session,
    *,
    workspace: Workspace,
    scope: str = "full",
    date_from: date | str | None = None,
    date_to: date | str | None = None,
) -> tuple[str, Iterable[bytes]]:
    """Validate parameters and return `(safe_filename, utf8_csv_chunk_iterator)`."""
    validated_scope = validate_export_scope(scope)
    parsed_from, parsed_to = validate_report_date_range(date_from, date_to)
    from app.services.reporting_policy import build_export_filename

    filename = build_export_filename(validated_scope, parsed_from, parsed_to)
    rows_iter = _iter_deduped_export_rows(
        db,
        workspace=workspace,
        scope=validated_scope,
        date_from=parsed_from,
        date_to=parsed_to,
    )
    return filename, iter_csv_utf8_chunks(rows_iter)
