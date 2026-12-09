"""Phase 3 deterministic reconciliation engine tracking, idempotency, and match indexes.

Revision ID: 20261125_0004
Revises: 20261125_0003
Create Date: 2026-11-25 02:35:00
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261125_0004"
down_revision = "20261125_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column(
            "ambiguity_gap_threshold",
            sa.Numeric(5, 2),
            nullable=False,
            server_default="10.00",
        ),
    )

    op.add_column("reconciliation_runs", sa.Column("celery_task_id", sa.String(128), nullable=True))
    op.add_column(
        "reconciliation_runs", sa.Column("idempotency_key", sa.String(128), nullable=True)
    )
    op.add_column("reconciliation_runs", sa.Column("duration_ms", sa.Integer(), nullable=True))
    op.add_column("reconciliation_runs", sa.Column("error_message", sa.Text(), nullable=True))
    op.add_column(
        "reconciliation_runs",
        sa.Column(
            "config_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index(
        "ix_reconciliation_runs_ws_started",
        "reconciliation_runs",
        ["workspace_id", "started_at"],
    )
    op.create_index(
        "ix_reconciliation_runs_ws_idempotency",
        "reconciliation_runs",
        ["workspace_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "ix_reconciliation_runs_active_ws",
        "reconciliation_runs",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )

    op.add_column("matches", sa.Column("decision_reason", sa.Text(), nullable=True))
    op.create_index(
        "ix_matches_open_review_pair",
        "matches",
        ["bank_line_id", "ledger_entry_id"],
        unique=True,
        postgresql_where=sa.text("ledger_entry_id IS NOT NULL AND status = 'needs_review'"),
    )
    op.create_index(
        "ix_matches_unmatched_bank_line",
        "matches",
        ["bank_line_id"],
        unique=True,
        postgresql_where=sa.text("status = 'unmatched'"),
    )


def downgrade() -> None:
    op.drop_index("ix_matches_unmatched_bank_line", table_name="matches")
    op.drop_index("ix_matches_open_review_pair", table_name="matches")
    op.drop_column("matches", "decision_reason")

    op.drop_index("ix_reconciliation_runs_active_ws", table_name="reconciliation_runs")
    op.drop_index("ix_reconciliation_runs_ws_idempotency", table_name="reconciliation_runs")
    op.drop_index("ix_reconciliation_runs_ws_started", table_name="reconciliation_runs")
    op.drop_column("reconciliation_runs", "config_snapshot")
    op.drop_column("reconciliation_runs", "error_message")
    op.drop_column("reconciliation_runs", "duration_ms")
    op.drop_column("reconciliation_runs", "idempotency_key")
    op.drop_column("reconciliation_runs", "celery_task_id")

    op.drop_column("workspaces", "ambiguity_gap_threshold")
