
"""Support signed amounts, raw source preservation, occurrence-indexed dedup, and RESTRICT match FKs

Revision ID: 0002_signed_dedup
Create Date: 2026-11-25 02:10:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_signed_dedup"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Remove non-negative constraints so signed outflows/refunds/reversals persist accurately.
    op.drop_constraint("ck_bank_line_non_negative_amount", "bank_lines", type_="check")
    op.drop_constraint("ck_ledger_entry_non_negative_amount", "ledger_entries", type_="check")

    # 2. Add original source preservation and occurrence-indexed deduplication columns to bank_lines.
    op.add_column("bank_lines", sa.Column("raw_amount_str", sa.String(length=64), nullable=False))
    op.add_column("bank_lines", sa.Column("raw_direction_str", sa.String(length=32), nullable=True))
    op.add_column("bank_lines", sa.Column("source_row_number", sa.Integer(), nullable=False))
    op.add_column(
        "bank_lines",
        sa.Column("occurrence_index", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column("bank_lines", sa.Column("content_hash", sa.String(length=64), nullable=False))
    op.add_column(
        "bank_lines",
        sa.Column(
            "source_row",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_check_constraint(
        "ck_bank_line_occurrence_positive", "bank_lines", "occurrence_index >= 1"
    )
    op.create_index(
        "ix_bank_lines_ws_content_hash", "bank_lines", ["workspace_id", "content_hash"]
    )

    # 3. Add original source preservation and occurrence-indexed deduplication columns to ledger_entries.
    op.add_column(
        "ledger_entries", sa.Column("raw_amount_str", sa.String(length=64), nullable=False)
    )
    op.add_column(
        "ledger_entries", sa.Column("raw_direction_str", sa.String(length=32), nullable=True)
    )
    op.add_column("ledger_entries", sa.Column("source_row_number", sa.Integer(), nullable=False))
    op.add_column(
        "ledger_entries",
        sa.Column("occurrence_index", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "ledger_entries", sa.Column("content_hash", sa.String(length=64), nullable=False)
    )
    op.add_column(
        "ledger_entries",
        sa.Column(
            "source_row",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_check_constraint(
        "ck_ledger_entry_occurrence_positive", "ledger_entries", "occurrence_index >= 1"
    )
    op.create_index(
        "ix_ledger_entries_ws_content_hash", "ledger_entries", ["workspace_id", "content_hash"]
    )

    # 4. Prevent deleting bank lines or ledger entries referenced by match records.
    op.drop_constraint("matches_bank_line_id_fkey", "matches", type_="foreignkey")
    op.drop_constraint("matches_ledger_entry_id_fkey", "matches", type_="foreignkey")
    op.create_foreign_key(
        "matches_bank_line_id_fkey",
        "matches",
        "bank_lines",
        ["bank_line_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "matches_ledger_entry_id_fkey",
        "matches",
        "ledger_entries",
        ["ledger_entry_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("matches_ledger_entry_id_fkey", "matches", type_="foreignkey")
    op.drop_constraint("matches_bank_line_id_fkey", "matches", type_="foreignkey")
    op.create_foreign_key(
        "matches_bank_line_id_fkey",
        "matches",
        "bank_lines",
        ["bank_line_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "matches_ledger_entry_id_fkey",
        "matches",
        "ledger_entries",
        ["ledger_entry_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.drop_index("ix_ledger_entries_ws_content_hash", table_name="ledger_entries")
    op.drop_constraint("ck_ledger_entry_occurrence_positive", "ledger_entries", type_="check")
    op.drop_column("ledger_entries", "source_row")
    op.drop_column("ledger_entries", "content_hash")
    op.drop_column("ledger_entries", "occurrence_index")
    op.drop_column("ledger_entries", "source_row_number")
    op.drop_column("ledger_entries", "raw_direction_str")
    op.drop_column("ledger_entries", "raw_amount_str")

    op.drop_index("ix_bank_lines_ws_content_hash", table_name="bank_lines")
    op.drop_constraint("ck_bank_line_occurrence_positive", "bank_lines", type_="check")
    op.drop_column("bank_lines", "source_row")
    op.drop_column("bank_lines", "content_hash")
    op.drop_column("bank_lines", "occurrence_index")
    op.drop_column("bank_lines", "source_row_number")
    op.drop_column("bank_lines", "raw_direction_str")
    op.drop_column("bank_lines", "raw_amount_str")

    op.create_check_constraint("ck_ledger_entry_non_negative_amount", "ledger_entries", "amount >= 0")
    op.create_check_constraint("ck_bank_line_non_negative_amount", "bank_lines", "amount >= 0")
