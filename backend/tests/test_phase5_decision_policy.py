"""Pure-Python unit tests for Phase 5A decision-reason policy and migration 20261126_0006 structure."""
from __future__ import annotations

import ast
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.decision_policy import (  # noqa: E402
    DecisionReasonRequiredError,
    is_stage4_ai_match,
    validate_decision_reason_policy,
)


class DecisionReasonPolicyTests(unittest.TestCase):
    def test_identifies_ai_suggested_and_stage4_ai_matches_only(self) -> None:
        self.assertTrue(is_stage4_ai_match(match_stage="stage_4_ai", match_status="ai_suggested"))
        self.assertTrue(is_stage4_ai_match(match_stage="stage_4_ai", match_status="needs_review"))
        self.assertTrue(is_stage4_ai_match(match_stage="stage_3_fuzzy", match_status="ai_suggested"))

        self.assertFalse(is_stage4_ai_match(match_stage="stage_1_exact", match_status="auto_matched"))
        self.assertFalse(is_stage4_ai_match(match_stage="stage_2_amount_date", match_status="needs_review"))
        self.assertFalse(is_stage4_ai_match(match_stage="stage_3_fuzzy", match_status="needs_review"))
        self.assertFalse(is_stage4_ai_match(match_stage="manual", match_status="confirmed"))

    def test_ai_suggested_requires_non_blank_three_char_reason_when_enabled(self) -> None:
        for bad_reason in (None, "", "   ", "ab", "  xy  "):
            with self.subTest(bad_reason=bad_reason):
                with self.assertRaises(DecisionReasonRequiredError):
                    validate_decision_reason_policy(
                        require_decision_reason=True,
                        match_stage="stage_4_ai",
                        match_status="ai_suggested",
                        reason=bad_reason,
                        action="confirm",
                    )
                with self.assertRaises(DecisionReasonRequiredError):
                    validate_decision_reason_policy(
                        require_decision_reason=True,
                        match_stage="stage_4_ai",
                        match_status="ai_suggested",
                        reason=bad_reason,
                        action="reject",
                    )

    def test_stage4_downgraded_needs_review_also_enforces_reason_when_enabled(self) -> None:
        with self.assertRaises(DecisionReasonRequiredError):
            validate_decision_reason_policy(
                require_decision_reason=True,
                match_stage="stage_4_ai",
                match_status="needs_review",
                reason="  ",
                action="confirm",
            )
        cleaned = validate_decision_reason_policy(
            require_decision_reason=True,
            match_stage="stage_4_ai",
            match_status="needs_review",
            reason="  Verified invoice #1004  ",
            action="confirm",
        )
        self.assertEqual(cleaned, "Verified invoice #1004")

    def test_disabled_policy_permits_missing_reason_for_ai_matches(self) -> None:
        self.assertIsNone(
            validate_decision_reason_policy(
                require_decision_reason=False,
                match_stage="stage_4_ai",
                match_status="ai_suggested",
                reason=None,
                action="confirm",
            )
        )
        self.assertIsNone(
            validate_decision_reason_policy(
                require_decision_reason=False,
                match_stage="stage_4_ai",
                match_status="ai_suggested",
                reason="   ",
                action="reject",
            )
        )

    def test_deterministic_matches_remain_optional_even_when_policy_enabled(self) -> None:
        for stage, status in (
            ("stage_1_exact", "auto_matched"),
            ("stage_2_amount_date", "needs_review"),
            ("stage_3_fuzzy", "needs_review"),
        ):
            self.assertIsNone(
                validate_decision_reason_policy(
                    require_decision_reason=True,
                    match_stage=stage,
                    match_status=status,
                    reason=None,
                    action="confirm",
                )
            )
            self.assertIsNone(
                validate_decision_reason_policy(
                    require_decision_reason=True,
                    match_stage=stage,
                    match_status=status,
                    reason="",
                    action="reject",
                )
            )

    def test_migration_0006_revision_chain_and_column_definition(self) -> None:
        mig_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "alembic",
                "versions",
                "20261126_0006_workspace_decision_reason_policy.py",
            )
        )
        with open(mig_path, encoding="utf-8") as fh:
            source = fh.read()

        tree = ast.parse(source)
        assignments: dict[str, str] = {}
        func_names: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    assignments[node.targets[0].id] = node.value.value
            elif isinstance(node, ast.FunctionDef):
                func_names.add(node.name)

        self.assertEqual(assignments.get("revision"), "20261126_0006")
        self.assertEqual(assignments.get("down_revision"), "20261125_0005")
        self.assertIn("upgrade", func_names)
        self.assertIn("downgrade", func_names)
        self.assertIn("require_2fa_for_confirm", source)
        self.assertIn('sa.text("true")', source)


if __name__ == "__main__":
    unittest.main()
