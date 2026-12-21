"""Add account/source-stream identity to statements, bank_lines, and ledger_entries.

Revision ID: 20261125_0003
Revises: 0002_signed_dedup
Create Date: 2026-11-25 02:25:00
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261125_0003"
down_revision = "0002_signed_dedup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("statements", sa.Column("source_stream", sa.String(length=128), nullable=True))

    op.add_column(
        "bank_lines", sa.Column("account_identifier", sa.String(length=128), nullable=True)
    )
    op.create_index("ix_bank_lines_ws_acct", "bank_lines", ["workspace_id", "account_identifier"])

    op.add_column(
        "ledger_entries", sa.Column("account_identifier", sa.String(length=128), nullable=True)
    )
    op.create_index(
        "ix_ledger_entries_ws_acct", "ledger_entries", ["workspace_id", "account_identifier"]
    )


def downgrade() -> None:
    op.drop_index("ix_ledger_entries_ws_acct", table_name="ledger_entries")
    op.drop_column("ledger_entries", "account_identifier")

    op.drop_index("ix_bank_lines_ws_acct", table_name="bank_lines")
    op.drop_column("bank_lines", "account_identifier")

    op.drop_column("statements", "source_stream")
