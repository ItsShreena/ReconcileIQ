"""Phase 4 Gemini AI-assisted reconciliation schema, thresholds, and suggestion audit logs.

Revision ID: 20261125_0005
Revises: 20261125_0004
Create Date: 2026-11-25 03:05:00
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261125_0005"
down_revision = "20261125_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE bank_line_status ADD VALUE IF NOT EXISTS 'ai_suggested'")
        op.execute("ALTER TYPE match_status ADD VALUE IF NOT EXISTS 'ai_suggested'")

    ai_suggestion_status = postgresql.ENUM(
        "pending",
        "processing",
        "completed",
        "skipped",
        "failed",
        "rejected_output",
        name="ai_suggestion_status",
        create_type=False,
    )
    ai_suggestion_status.create(op.get_bind(), checkfirst=True)

    op.add_column(
        "workspaces",
        sa.Column(
            "ai_suggested_threshold",
            sa.Numeric(5, 2),
            nullable=False,
            server_default="85.00",
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "ai_review_threshold",
            sa.Numeric(5, 2),
            nullable=False,
            server_default="60.00",
        ),
    )

    op.create_index(
        "ix_matches_ai_suggested_bank_line",
        "matches",
        ["bank_line_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ai_suggested'"),
    )

    op.create_table(
        "ai_suggestion_logs",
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
            "match_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("matches.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", ai_suggestion_status, nullable=False),
        sa.Column("model_identifier", sa.String(128), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column(
            "candidate_ids_supplied",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "selected_candidate_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ledger_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("model_confidence_score", sa.Numeric(5, 2), nullable=True),
        sa.Column("backend_confidence_score", sa.Numeric(5, 2), nullable=True),
        sa.Column("decision_status", sa.String(32), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column(
            "supporting_evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "uncertainty_flags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("error_category", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "model_confidence_score IS NULL OR (model_confidence_score >= 0 AND model_confidence_score <= 100)",
            name="ck_ai_log_model_confidence_range",
        ),
        sa.CheckConstraint(
            "backend_confidence_score IS NULL OR (backend_confidence_score >= 0 AND backend_confidence_score <= 100)",
            name="ck_ai_log_backend_confidence_range",
        ),
    )
    op.create_index(
        "ix_ai_suggestion_logs_run_bank",
        "ai_suggestion_logs",
        ["run_id", "bank_line_id"],
        unique=True,
        postgresql_where=sa.text("run_id IS NOT NULL"),
    )
    op.create_index(
        "ix_ai_suggestion_logs_ws_processed",
        "ai_suggestion_logs",
        ["workspace_id", "processed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_ai_suggestion_logs_ws_processed", table_name="ai_suggestion_logs")
    op.drop_index("ix_ai_suggestion_logs_run_bank", table_name="ai_suggestion_logs")
    op.drop_table("ai_suggestion_logs")

    op.drop_index("ix_matches_ai_suggested_bank_line", table_name="matches")
    op.drop_column("workspaces", "ai_review_threshold")
    op.drop_column("workspaces", "ai_suggested_threshold")
    sa.Enum(name="ai_suggestion_status").drop(op.get_bind(), checkfirst=True)
