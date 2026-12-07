"""Pure-Python unit tests for Phase 6A audit policy, payload sanitization, actor attribution, and migration 0007."""
from __future__ import annotations

import ast
import os
import sys
import unittest
import uuid
from datetime import datetime, timezone
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.audit_policy import (  # noqa: E402
    build_audit_summary,
    format_audit_for_role,
    infer_actor_type,
    parse_audit_date_range,
    resolve_actor_attribution,
    role_allows_full_audit_diffs,
    sanitize_audit_payload,
    sanitize_audit_text,
)


class AuditPayloadSanitizationTests(unittest.TestCase):
    def test_sensitive_keys_and_raw_source_rows_are_excluded(self) -> None:
        raw = {
            "status": "confirmed",
            "amount": Decimal("-420.00"),
            "match_id": uuid.UUID("11111111-1111-1111-1111-111111111111"),
            "password": "SuperSecretPassword!",
            "password_hash": "$2b$12$hash",
            "access_token": "eyJhbGciOiJIUzI1NiJ9.payload.sig",
            "refresh_token": "refresh-xyz",
            "gemini_api_key": "AIzaSyFakeSecretValue1234567890",
            "source_row": {"Description": "RAW BANK ROW", "Account": "123456789"},
            "nested": {
                "authorization": "Bearer secret-jwt-token",
                "owner_email": "owner@example.com",
                "safe_count": 3,
            },
        }
        cleaned = sanitize_audit_payload(raw)
        assert cleaned is not None

        self.assertEqual(cleaned["status"], "confirmed")
        self.assertEqual(cleaned["amount"], "-420.00")
        self.assertEqual(cleaned["match_id"], "11111111-1111-1111-1111-111111111111")
        self.assertEqual(cleaned["nested"], {"safe_count": 3})

        for forbidden in (
            "password",
            "password_hash",
            "access_token",
            "refresh_token",
            "gemini_api_key",
            "source_row",
        ):
            self.assertNotIn(forbidden, cleaned)

    def test_text_sanitizer_redacts_bearer_api_keys_and_db_credentials(self) -> None:
        raw_msg = (
            "Broker error with Bearer eyJhbGciOiJIUzI1NiJ9.abc.def and "
            "AIzaSyFakeKey1234567890123 and postgresql://admin:mySecretPass@db.internal:5432/app"
        )
        cleaned = sanitize_audit_text(raw_msg)
        assert cleaned is not None
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", cleaned)
        self.assertNotIn("AIzaSyFakeKey1234567890123", cleaned)
        self.assertNotIn("mySecretPass", cleaned)
        self.assertIn("[REDACTED]", cleaned)
        self.assertIn("[REDACTED_API_KEY]", cleaned)


class ActorAttributionTests(unittest.TestCase):
    def test_distinguishes_system_active_user_and_deleted_user(self) -> None:
        uid = uuid.uuid4()

        system_attr = resolve_actor_attribution(
            actor_user_id=None, actor_type="system", actor_email=None
        )
        self.assertEqual(system_attr.actor_status, "system")
        self.assertEqual(system_attr.actor_type, "system")
        self.assertEqual(system_attr.actor_display, "System / Automated")
        self.assertIsNone(system_attr.actor_email)

        user_attr = resolve_actor_attribution(
            actor_user_id=uid, actor_type="user", actor_email="reviewer@acme.com"
        )
        self.assertEqual(user_attr.actor_status, "user")
        self.assertEqual(user_attr.actor_type, "user")
        self.assertEqual(user_attr.actor_email, "reviewer@acme.com")
        self.assertEqual(user_attr.actor_display, "reviewer@acme.com")

        # FK ON DELETE SET NULL turns actor_user_id -> None while preserving actor_type == 'user'
        deleted_after_set_null = resolve_actor_attribution(
            actor_user_id=None, actor_type="user", actor_email=None
        )
        self.assertEqual(deleted_after_set_null.actor_status, "deleted_user")
        self.assertEqual(deleted_after_set_null.actor_type, "user")
        self.assertEqual(deleted_after_set_null.actor_display, "Deleted user")
        self.assertIsNone(deleted_after_set_null.actor_email)

        # Missing user row even with non-null UUID also resolves as deleted_user
        deleted_missing_join = resolve_actor_attribution(
            actor_user_id=uid, actor_type="user", actor_email=None
        )
        self.assertEqual(deleted_missing_join.actor_status, "deleted_user")

        self.assertEqual(infer_actor_type(None), "system")
        self.assertEqual(infer_actor_type(uid), "user")


class RoleBasedAuditVisibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.event_id = uuid.uuid4()
        self.ws_id = uuid.uuid4()
        self.user_id = uuid.uuid4()
        self.entity_id = uuid.uuid4()
        self.created_at = datetime(2026, 11, 26, 2, 15, 0, tzinfo=timezone.utc)

    def test_owner_accountant_reviewer_receive_full_diffs_while_viewer_is_redacted(self) -> None:
        for role in ("owner", "accountant", "reviewer"):
            self.assertTrue(role_allows_full_audit_diffs(role))
            dto = format_audit_for_role(
                role=role,
                event_id=self.event_id,
                workspace_id=self.ws_id,
                actor_user_id=self.user_id,
                actor_type="user",
                actor_email="cpa@acme.com",
                entity_type="match",
                entity_id=self.entity_id,
                action="match.confirmed",
                previous_value={"status": "needs_review", "source_row": {"raw": "secret"}},
                updated_value={"status": "confirmed", "bank_line_id": "b1"},
                reason="Verified against INV-1001",
                created_at=self.created_at,
            )
            self.assertFalse(dto["payload_redacted"])
            self.assertEqual(dto["previous_value"], {"status": "needs_review"})
            self.assertEqual(dto["updated_value"], {"status": "confirmed", "bank_line_id": "b1"})
            self.assertEqual(dto["reason"], "Verified against INV-1001")
            self.assertEqual(dto["actor_email"], "cpa@acme.com")

        self.assertFalse(role_allows_full_audit_diffs("viewer"))
        viewer_dto = format_audit_for_role(
            role="viewer",
            event_id=self.event_id,
            workspace_id=self.ws_id,
            actor_user_id=self.user_id,
            actor_type="user",
            actor_email="cpa@acme.com",
            entity_type="match",
            entity_id=self.entity_id,
            action="match.confirmed",
            previous_value={"status": "needs_review"},
            updated_value={"status": "confirmed"},
            reason="Sensitive manual explanation",
            created_at=self.created_at,
        )
        self.assertTrue(viewer_dto["payload_redacted"])
        self.assertIsNone(viewer_dto["previous_value"])
        self.assertIsNone(viewer_dto["updated_value"])
        self.assertIsNone(viewer_dto["reason"])
        self.assertEqual(viewer_dto["action"], "match.confirmed")
        self.assertEqual(viewer_dto["summary"], build_audit_summary("match", "match.confirmed"))
        self.assertEqual(viewer_dto["actor_status"], "user")

    def test_unknown_role_rejected(self) -> None:
        with self.assertRaises(ValueError):
            role_allows_full_audit_diffs("guest")


class AuditDateRangeTests(unittest.TestCase):
    def test_date_only_upper_bound_is_next_midnight_exclusive(self) -> None:
        bounds = parse_audit_date_range("2026-11-26", "2026-11-26")
        self.assertEqual(bounds.start_inclusive, datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc))
        self.assertIsNone(bounds.end_inclusive)
        self.assertEqual(bounds.end_exclusive, datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc))

    def test_iso_datetime_bounds_and_invalid_range_validation(self) -> None:
        bounds = parse_audit_date_range("2026-11-26T08:00:00Z", "2026-11-26T18:00:00Z")
        self.assertEqual(bounds.start_inclusive, datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc))
        self.assertEqual(bounds.end_inclusive, datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc))
        self.assertIsNone(bounds.end_exclusive)

        with self.assertRaises(ValueError):
            parse_audit_date_range("2026-11-27", "2026-11-26")

        with self.assertRaises(ValueError):
            parse_audit_date_range("not-a-date", None)


class Migration0007StructureTests(unittest.TestCase):
    def test_migration_0007_links_to_0006_and_defines_indexes_and_trigger(self) -> None:
        mig_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "alembic",
                "versions",
                "20261126_0007_phase6_audit_trail_hardening.py",
            )
        )
        with open(mig_path, "r", encoding="utf-8") as fh:
            source = fh.read()
        tree = ast.parse(source)
        assignments = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name) and target.id in ("revision", "down_revision")
        }
        self.assertEqual(assignments["revision"], "20261126_0007")
        self.assertEqual(assignments["down_revision"], "20261126_0006")
        self.assertIn("ix_audit_events_ws_entity_created", source)
        self.assertIn("ix_audit_events_ws_action_created", source)
        self.assertIn("ix_audit_events_ws_actor_created", source)
        self.assertIn("trg_audit_events_immutable", source)
        self.assertIn("prevent_audit_events_mutation", source)


if __name__ == "__main__":
    unittest.main()
