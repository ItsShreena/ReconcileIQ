"""Scope statement file deduplication to account streams.

Revision ID: 20261213_0008
Revises: 20261126_0007
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261213_0008"
down_revision = "20261126_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "uq_statement_workspace_source_sha256",
        "statements",
        type_="unique",
    )
    op.create_index(
        "uq_statement_workspace_source_sha256_stream",
        "statements",
        [
            "workspace_id",
            "source_type",
            "file_sha256",
            sa.text("COALESCE(source_stream, '')"),
        ],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_statement_workspace_source_sha256_stream",
        table_name="statements",
    )
    op.create_unique_constraint(
        "uq_statement_workspace_source_sha256",
        "statements",
        ["workspace_id", "source_type", "file_sha256"],
    )
