"""Harden audit_events immutability, actor_type attribution, and composite audit query indexes.

Revision ID: 20261126_0007
Revises: 20261126_0006
Create Date: 2026-11-26 02:30:00
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261126_0007"
down_revision = "20261126_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "audit_events",
        sa.Column(
            "actor_type",
            sa.String(length=16),
            nullable=False,
            server_default="user",
        ),
    )
    op.execute(
        "UPDATE audit_events SET actor_type = 'system' WHERE actor_user_id IS NULL"
    )
    op.create_check_constraint(
        "ck_audit_events_actor_type",
        "audit_events",
        "actor_type IN ('system', 'user')",
    )

    op.create_index(
        "ix_audit_events_ws_entity_created",
        "audit_events",
        ["workspace_id", "entity_type", "created_at"],
    )
    op.create_index(
        "ix_audit_events_ws_action_created",
        "audit_events",
        ["workspace_id", "action", "created_at"],
    )
    op.create_index(
        "ix_audit_events_ws_actor_created",
        "audit_events",
        ["workspace_id", "actor_user_id", "created_at"],
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_audit_events_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                -- Permit ONLY PostgreSQL FK ON DELETE SET NULL for actor_user_id
                -- after the referenced user account has been deleted.
                IF OLD.actor_user_id IS NOT NULL
                   AND NEW.actor_user_id IS NULL
                   AND NEW.id = OLD.id
                   AND NEW.workspace_id = OLD.workspace_id
                   AND NEW.actor_type = OLD.actor_type
                   AND NEW.entity_type = OLD.entity_type
                   AND NEW.entity_id = OLD.entity_id
                   AND NEW.action = OLD.action
                   AND NEW.previous_value IS NOT DISTINCT FROM OLD.previous_value
                   AND NEW.updated_value IS NOT DISTINCT FROM OLD.updated_value
                   AND NEW.reason IS NOT DISTINCT FROM OLD.reason
                   AND NEW.created_at = OLD.created_at
                   AND NOT EXISTS (
                       SELECT 1 FROM users u WHERE u.id = OLD.actor_user_id
                   )
                THEN
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'audit_events records are immutable and cannot be updated directly'
                    USING ERRCODE = 'check_violation';
            ELSIF TG_OP = 'DELETE' THEN
                -- Permit ONLY FK ON DELETE CASCADE after the parent workspace has been deleted.
                IF NOT EXISTS (
                    SELECT 1 FROM workspaces w WHERE w.id = OLD.workspace_id
                ) THEN
                    RETURN OLD;
                END IF;
                RAISE EXCEPTION 'audit_events records are immutable and cannot be deleted while workspace exists'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_immutable
            BEFORE UPDATE OR DELETE ON audit_events
            FOR EACH ROW
            EXECUTE FUNCTION prevent_audit_events_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_immutable ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_events_mutation()")

    op.drop_index("ix_audit_events_ws_actor_created", table_name="audit_events")
    op.drop_index("ix_audit_events_ws_action_created", table_name="audit_events")
    op.drop_index("ix_audit_events_ws_entity_created", table_name="audit_events")
    op.drop_constraint("ck_audit_events_actor_type", "audit_events", type_="check")
    op.drop_column("audit_events", "actor_type")
