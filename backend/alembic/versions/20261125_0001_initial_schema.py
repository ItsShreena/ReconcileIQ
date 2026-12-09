"""Initial ReconcileIQ PostgreSQL schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-25 01:58:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    workspace_role = postgresql.ENUM(
        "owner", "accountant", "reviewer", "viewer", name="workspace_role", create_type=False
    )
    import_source_type = postgresql.ENUM(
        "bank_statement", "ledger", name="import_source_type", create_type=False
    )
    import_status = postgresql.ENUM(
        "pending", "processing", "completed", "failed", name="import_status", create_type=False
    )
    transaction_direction = postgresql.ENUM(
        "credit", "debit", name="transaction_direction", create_type=False
    )
    bank_line_status = postgresql.ENUM(
        "unmatched",
        "auto_matched",
        "needs_review",
        "confirmed",
        "rejected",
        name="bank_line_status",
        create_type=False,
    )
    ledger_payment_status = postgresql.ENUM(
        "open", "partial", "paid", name="ledger_payment_status", create_type=False
    )
    match_stage = postgresql.ENUM(
        "stage_1_exact",
        "stage_2_amount_date",
        "stage_3_fuzzy",
        "stage_4_ai",
        "manual",
        name="match_stage",
        create_type=False,
    )
    match_status = postgresql.ENUM(
        "auto_matched",
        "needs_review",
        "confirmed",
        "rejected",
        "unmatched",
        name="match_status",
        create_type=False,
    )

    bind = op.get_bind()
    for enum_type in (
        workspace_role,
        import_source_type,
        import_status,
        transaction_direction,
        bank_line_status,
        ledger_payment_status,
        match_stage,
        match_status,
    ):
        enum_type.create(bind, checkfirst=True)

    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "workspaces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("business_name", sa.String(length=200), nullable=False),
        sa.Column("base_currency", sa.String(length=3), nullable=False, server_default="USD"),
        sa.Column("date_format", sa.String(length=32), nullable=False, server_default="YYYY-MM-DD"),
        sa.Column("date_window_days", sa.Integer(), nullable=False, server_default="5"),
        sa.Column(
            "fuzzy_threshold", sa.Numeric(precision=5, scale=2), nullable=False, server_default="82.00"
        ),
        sa.Column(
            "auto_match_threshold",
            sa.Numeric(precision=5, scale=2),
            nullable=False,
            server_default="92.00",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "workspace_memberships",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", workspace_role, nullable=False, server_default="owner"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("workspace_id", "user_id", name="uq_workspace_membership_user"),
    )

    op.create_table(
        "statements",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "uploaded_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source_type", import_source_type, nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("column_mapping", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duplicate_rows_skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", import_status, nullable=False, server_default="pending"),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "source_type",
            "file_sha256",
            name="uq_statement_workspace_source_sha256",
        ),
    )
    op.create_index("ix_statements_workspace_created", "statements", ["workspace_id", "created_at"])

    op.create_table(
        "bank_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "statement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("statements.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_tx_id", sa.String(length=128), nullable=True),
        sa.Column("tx_date", sa.Date(), nullable=False),
        sa.Column("description_raw", sa.Text(), nullable=False),
        sa.Column("description_normalized", sa.Text(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("direction", transaction_direction, nullable=False),
        sa.Column("reference_number", sa.String(length=128), nullable=True),
        sa.Column("row_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "reconciliation_status",
            bank_line_status,
            nullable=False,
            server_default="unmatched",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("amount >= 0", name="ck_bank_line_non_negative_amount"),
        sa.UniqueConstraint("workspace_id", "row_hash", name="uq_bank_line_workspace_row_hash"),
    )
    op.create_index("ix_bank_lines_ws_date", "bank_lines", ["workspace_id", "tx_date"])
    op.create_index(
        "ix_bank_lines_ws_amount_dir", "bank_lines", ["workspace_id", "amount", "direction"]
    )
    op.create_index(
        "ix_bank_lines_ws_status", "bank_lines", ["workspace_id", "reconciliation_status"]
    )

    op.create_table(
        "ledger_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "statement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("statements.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("entry_identifier", sa.String(length=128), nullable=False),
        sa.Column("invoice_reference", sa.String(length=128), nullable=True),
        sa.Column("counterparty_name", sa.String(length=255), nullable=False),
        sa.Column("counterparty_normalized", sa.String(length=255), nullable=False),
        sa.Column("tx_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("direction", transaction_direction, nullable=False),
        sa.Column(
            "payment_status", ledger_payment_status, nullable=False, server_default="open"
        ),
        sa.Column("row_hash", sa.String(length=64), nullable=False),
        sa.Column("is_reconciled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("amount >= 0", name="ck_ledger_entry_non_negative_amount"),
        sa.UniqueConstraint("workspace_id", "row_hash", name="uq_ledger_entry_workspace_row_hash"),
    )
    op.create_index("ix_ledger_entries_ws_date", "ledger_entries", ["workspace_id", "tx_date"])
    op.create_index(
        "ix_ledger_entries_ws_amount_dir",
        "ledger_entries",
        ["workspace_id", "amount", "direction"],
    )
    op.create_index(
        "ix_ledger_entries_ws_invoice", "ledger_entries", ["workspace_id", "invoice_reference"]
    )

    op.create_table(
        "reconciliation_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "triggered_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("status", import_status, nullable=False, server_default="pending"),
        sa.Column("total_processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("auto_matched_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("review_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unmatched_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ai_invoked_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "matches",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("reconciliation_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "bank_line_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("bank_lines.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ledger_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ledger_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("match_stage", match_stage, nullable=False),
        sa.Column("status", match_status, nullable=False),
        sa.Column("confidence_score", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "reviewed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 100",
            name="ck_match_confidence_range",
        ),
    )
    op.create_index("ix_matches_ws_status", "matches", ["workspace_id", "status"])
    op.create_index(
        "ix_matches_active_bank_line",
        "matches",
        ["bank_line_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('auto_matched', 'confirmed')"),
    )
    op.create_index(
        "ix_matches_active_ledger_entry",
        "matches",
        ["ledger_entry_id"],
        unique=True,
        postgresql_where=sa.text(
            "ledger_entry_id IS NOT NULL AND status IN ('auto_matched', 'confirmed')"
        ),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("previous_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("updated_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_audit_events_ws_created", "audit_events", ["workspace_id", "created_at"])
    op.create_index("ix_audit_events_entity", "audit_events", ["entity_type", "entity_id"])


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("matches")
    op.drop_table("reconciliation_runs")
    op.drop_table("ledger_entries")
    op.drop_table("bank_lines")
    op.drop_table("statements")
    op.drop_table("workspace_memberships")
    op.drop_table("workspaces")
    op.drop_table("users")

    bind = op.get_bind()
    for enum_name in (
        "match_status",
        "match_stage",
        "ledger_payment_status",
        "bank_line_status",
        "transaction_direction",
        "import_status",
        "import_source_type",
        "workspace_role",
    ):
        postgresql.ENUM(name=enum_name).drop(bind, checkfirst=True)
