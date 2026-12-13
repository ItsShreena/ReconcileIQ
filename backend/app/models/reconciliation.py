from __future__ import annotations

import sqlalchemy as sa
import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import Enum as PyEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _enum_values(enum_cls: type[PyEnum]) -> list[str]:
    return [member.value for member in enum_cls]


class WorkspaceRole(str, PyEnum):
    OWNER = "owner"
    ACCOUNTANT = "accountant"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


class ImportSourceType(str, PyEnum):
    BANK_STATEMENT = "bank_statement"
    LEDGER = "ledger"


class ImportStatus(str, PyEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class TransactionDirection(str, PyEnum):
    CREDIT = "credit"
    DEBIT = "debit"


class BankLineStatus(str, PyEnum):
    UNMATCHED = "unmatched"
    AUTO_MATCHED = "auto_matched"
    NEEDS_REVIEW = "needs_review"
    AI_SUGGESTED = "ai_suggested"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class LedgerPaymentStatus(str, PyEnum):
    OPEN = "open"
    PARTIAL = "partial"
    PAID = "paid"


class MatchStage(str, PyEnum):
    STAGE_1_EXACT = "stage_1_exact"
    STAGE_2_AMOUNT_DATE = "stage_2_amount_date"
    STAGE_3_FUZZY = "stage_3_fuzzy"
    STAGE_4_AI = "stage_4_ai"
    MANUAL = "manual"


class MatchStatus(str, PyEnum):
    AUTO_MATCHED = "auto_matched"
    NEEDS_REVIEW = "needs_review"
    AI_SUGGESTED = "ai_suggested"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    UNMATCHED = "unmatched"


class AISuggestionStatus(str, PyEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"
    REJECTED_OUTPUT = "rejected_output"


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    memberships: Mapped[list[WorkspaceMembership]] = relationship(back_populates="user")


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    business_name: Mapped[str] = mapped_column(String(200), nullable=False)
    base_currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    date_format: Mapped[str] = mapped_column(String(32), default="YYYY-MM-DD", nullable=False)
    date_window_days: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    fuzzy_threshold: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("82.00"), nullable=False
    )
    auto_match_threshold: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("92.00"), nullable=False
    )
    ambiguity_gap_threshold: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("10.00"), nullable=False
    )
    ai_suggested_threshold: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("85.00"), nullable=False
    )
    ai_review_threshold: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("60.00"), nullable=False
    )
    # Compatibility name: enforces a mandatory written decision reason when confirming/rejecting
    # AI-suggested or Stage 4 AI matches (not two-factor authentication).
    require_2fa_for_confirm: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    memberships: Mapped[list[WorkspaceMembership]] = relationship(back_populates="workspace")
    statements: Mapped[list[Statement]] = relationship(back_populates="workspace")


class WorkspaceMembership(Base):
    __tablename__ = "workspace_memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_membership_user"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[WorkspaceRole] = mapped_column(
        Enum(WorkspaceRole, name="workspace_role", values_callable=_enum_values),
        default=WorkspaceRole.OWNER,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    workspace: Mapped[Workspace] = relationship(back_populates="memberships")
    user: Mapped[User] = relationship(back_populates="memberships")


class Statement(Base):
    """Represents an uploaded CSV file (either Bank Statement or Ledger CSV)."""

    __tablename__ = "statements"
    __table_args__ = (
        Index(
            "uq_statement_workspace_source_sha256_stream",
            "workspace_id",
            "source_type",
            "file_sha256",
            sa.text("COALESCE(source_stream, '')"),
            unique=True,
        ),
        Index("ix_statements_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    source_type: Mapped[ImportSourceType] = mapped_column(
        Enum(ImportSourceType, name="import_source_type", values_callable=_enum_values),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    source_stream: Mapped[str | None] = mapped_column(String(128), nullable=True)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    column_mapping: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duplicate_rows_skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[ImportStatus] = mapped_column(
        Enum(ImportStatus, name="import_status", values_callable=_enum_values),
        default=ImportStatus.PENDING,
        nullable=False,
    )
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    workspace: Mapped[Workspace] = relationship(back_populates="statements")
    bank_lines: Mapped[list[BankLine]] = relationship(back_populates="statement")
    ledger_entries: Mapped[list[LedgerEntry]] = relationship(back_populates="statement")


class BankLine(Base):
    """Normalized bank statement transaction preserving signed amount and raw source row."""

    __tablename__ = "bank_lines"
    __table_args__ = (
        UniqueConstraint("workspace_id", "row_hash", name="uq_bank_line_workspace_row_hash"),
        CheckConstraint("occurrence_index >= 1", name="ck_bank_line_occurrence_positive"),
        Index("ix_bank_lines_ws_date", "workspace_id", "tx_date"),
        Index("ix_bank_lines_ws_amount_dir", "workspace_id", "amount", "direction"),
        Index("ix_bank_lines_ws_status", "workspace_id", "reconciliation_status"),
        Index("ix_bank_lines_ws_content_hash", "workspace_id", "content_hash"),
        Index("ix_bank_lines_ws_acct", "workspace_id", "account_identifier"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    statement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("statements.id", ondelete="CASCADE"), nullable=False
    )
    account_identifier: Mapped[str | None] = mapped_column(String(128), nullable=True)
    external_tx_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tx_date: Mapped[date] = mapped_column(Date, nullable=False)
    description_raw: Mapped[str] = mapped_column(Text, nullable=False)
    description_normalized: Mapped[str] = mapped_column(Text, nullable=False)
    # Signed net monetary amount: positive for cash inflows, negative for outflows/reversals.
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    raw_amount_str: Mapped[str] = mapped_column(String(64), nullable=False)
    direction: Mapped[TransactionDirection] = mapped_column(
        Enum(TransactionDirection, name="transaction_direction", values_callable=_enum_values),
        nullable=False,
    )
    raw_direction_str: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reference_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    occurrence_index: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_row: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    reconciliation_status: Mapped[BankLineStatus] = mapped_column(
        Enum(BankLineStatus, name="bank_line_status", values_callable=_enum_values),
        default=BankLineStatus.UNMATCHED,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    statement: Mapped[Statement] = relationship(back_populates="bank_lines")


class LedgerEntry(Base):
    """Normalized imported business ledger record preserving signed amount and raw source row."""

    __tablename__ = "ledger_entries"
    __table_args__ = (
        UniqueConstraint("workspace_id", "row_hash", name="uq_ledger_entry_workspace_row_hash"),
        CheckConstraint("occurrence_index >= 1", name="ck_ledger_entry_occurrence_positive"),
        Index("ix_ledger_entries_ws_date", "workspace_id", "tx_date"),
        Index("ix_ledger_entries_ws_amount_dir", "workspace_id", "amount", "direction"),
        Index("ix_ledger_entries_ws_invoice", "workspace_id", "invoice_reference"),
        Index("ix_ledger_entries_ws_content_hash", "workspace_id", "content_hash"),
        Index("ix_ledger_entries_ws_acct", "workspace_id", "account_identifier"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    statement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("statements.id", ondelete="CASCADE"), nullable=False
    )
    account_identifier: Mapped[str | None] = mapped_column(String(128), nullable=True)
    entry_identifier: Mapped[str] = mapped_column(String(128), nullable=False)
    invoice_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    counterparty_name: Mapped[str] = mapped_column(String(255), nullable=False)
    counterparty_normalized: Mapped[str] = mapped_column(String(255), nullable=False)
    tx_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    raw_amount_str: Mapped[str] = mapped_column(String(64), nullable=False)
    direction: Mapped[TransactionDirection] = mapped_column(
        Enum(TransactionDirection, name="transaction_direction", values_callable=_enum_values),
        nullable=False,
    )
    raw_direction_str: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payment_status: Mapped[LedgerPaymentStatus] = mapped_column(
        Enum(LedgerPaymentStatus, name="ledger_payment_status", values_callable=_enum_values),
        default=LedgerPaymentStatus.OPEN,
        nullable=False,
    )
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    occurrence_index: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_row: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    is_reconciled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    statement: Mapped[Statement] = relationship(back_populates="ledger_entries")


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        Index("ix_reconciliation_runs_ws_started", "workspace_id", "started_at"),
        Index(
            "ix_reconciliation_runs_ws_idempotency",
            "workspace_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "ix_reconciliation_runs_active_ws",
            "workspace_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'processing')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    triggered_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[ImportStatus] = mapped_column(
        Enum(ImportStatus, name="import_status", values_callable=_enum_values),
        default=ImportStatus.PENDING,
        nullable=False,
    )
    total_processed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    auto_matched_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    review_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    unmatched_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_invoked_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Match(Base):
    __tablename__ = "matches"
    __table_args__ = (
        CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 100",
            name="ck_match_confidence_range",
        ),
        Index(
            "ix_matches_active_bank_line",
            "bank_line_id",
            unique=True,
            postgresql_where=text("status IN ('auto_matched', 'confirmed')"),
        ),
        Index(
            "ix_matches_active_ledger_entry",
            "ledger_entry_id",
            unique=True,
            postgresql_where=text(
                "ledger_entry_id IS NOT NULL AND status IN ('auto_matched', 'confirmed')"
            ),
        ),
        Index(
            "ix_matches_open_review_pair",
            "bank_line_id",
            "ledger_entry_id",
            unique=True,
            postgresql_where=text("ledger_entry_id IS NOT NULL AND status = 'needs_review'"),
        ),
        Index(
            "ix_matches_unmatched_bank_line",
            "bank_line_id",
            unique=True,
            postgresql_where=text("status = 'unmatched'"),
        ),
        Index(
            "ix_matches_ai_suggested_bank_line",
            "bank_line_id",
            unique=True,
            postgresql_where=text("status = 'ai_suggested'"),
        ),
        Index("ix_matches_ws_status", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reconciliation_runs.id", ondelete="SET NULL"), nullable=True
    )
    bank_line_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bank_lines.id", ondelete="RESTRICT"), nullable=False
    )
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ledger_entries.id", ondelete="RESTRICT"), nullable=True
    )
    match_stage: Mapped[MatchStage] = mapped_column(
        Enum(MatchStage, name="match_stage", values_callable=_enum_values), nullable=False
    )
    status: Mapped[MatchStatus] = mapped_column(
        Enum(MatchStatus, name="match_status", values_callable=_enum_values), nullable=False
    )
    confidence_score: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AuditEvent(Base):
    """Append-only immutable audit log for every reconciliation, import, and setting mutation."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint("actor_type IN ('system', 'user')", name="ck_audit_events_actor_type"),
        Index("ix_audit_events_ws_created", "workspace_id", "created_at"),
        Index("ix_audit_events_ws_entity_created", "workspace_id", "entity_type", "created_at"),
        Index("ix_audit_events_ws_action_created", "workspace_id", "action", "created_at"),
        Index("ix_audit_events_ws_actor_created", "workspace_id", "actor_user_id", "created_at"),
        Index("ix_audit_events_entity", "entity_type", "entity_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="user", server_default="user"
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    previous_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    updated_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AISuggestionLog(Base):
    """Audit record for every Stage 4 Gemini evaluation (idempotent per run & bank line)."""

    __tablename__ = "ai_suggestion_logs"
    __table_args__ = (
        CheckConstraint(
            "model_confidence_score IS NULL OR (model_confidence_score >= 0 AND model_confidence_score <= 100)",
            name="ck_ai_log_model_confidence_range",
        ),
        CheckConstraint(
            "backend_confidence_score IS NULL OR (backend_confidence_score >= 0 AND backend_confidence_score <= 100)",
            name="ck_ai_log_backend_confidence_range",
        ),
        Index(
            "ix_ai_suggestion_logs_run_bank",
            "run_id",
            "bank_line_id",
            unique=True,
            postgresql_where=text("run_id IS NOT NULL"),
        ),
        Index("ix_ai_suggestion_logs_ws_processed", "workspace_id", "processed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reconciliation_runs.id", ondelete="SET NULL"), nullable=True
    )
    bank_line_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bank_lines.id", ondelete="CASCADE"), nullable=False
    )
    match_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("matches.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[AISuggestionStatus] = mapped_column(
        Enum(AISuggestionStatus, name="ai_suggestion_status", values_callable=_enum_values),
        default=AISuggestionStatus.PENDING,
        nullable=False,
    )
    model_identifier: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_ids_supplied: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    selected_candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ledger_entries.id", ondelete="SET NULL"), nullable=True
    )
    model_confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    backend_confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    decision_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    supporting_evidence: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    uncertainty_flags: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
