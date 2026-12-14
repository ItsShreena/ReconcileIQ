"""Add workspace require_2fa_for_confirm decision-reason policy column.

Note: `require_2fa_for_confirm` enforces a mandatory non-blank decision reason
on AI-suggested / Stage 4 AI match confirmations and rejections (not two-factor
authentication). The column name is preserved for schema/API compatibility.

Revision ID: 20261126_0006
Revises: 20261125_0005
Create Date: 2026-11-26 00:56:00
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261126_0006"
down_revision = "20261125_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column(
            "require_2fa_for_confirm",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "require_2fa_for_confirm")
