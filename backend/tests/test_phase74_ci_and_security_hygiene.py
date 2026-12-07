"""Phase 7.4 pure-Python verification for GitHub Actions CI, Dependabot, and secret hygiene."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


class Phase74CiWorkflowAndDependabotTests(unittest.TestCase):
    def test_ci_workflow_triggers_least_privilege_pinned_shas_and_zero_bypass(self) -> None:
        workflow_dir = REPO_ROOT / ".github" / "workflows"
        workflow_files = sorted(workflow_dir.glob("*.yml")) + sorted(workflow_dir.glob("*.yaml"))
        self.assertEqual(
            [p.name for p in workflow_files],
            ["ci.yml", "deploy.yml", "release.yml"],
            "Expected only ci.yml, release.yml, and deploy.yml without unauthorized cloud deployment workflows.",
        )

        ci_text = (workflow_dir / "ci.yml").read_text(encoding="utf-8")

        # Required triggers
        self.assertIn("pull_request:", ci_text)
        self.assertIn("push:", ci_text)
        self.assertIn("workflow_dispatch:", ci_text)

        # Standard free-allowance runners & least-privilege permissions
        self.assertIn("runs-on: ubuntu-latest", ci_text)
        self.assertIn("permissions:\n  contents: read", ci_text)
        self.assertNotIn("write-all", ci_text)
        self.assertNotIn("packages: write", ci_text)

        # Zero cloud/AWS/registry push/deployment or error-masking bypasses
        self.assertNotIn("|| true", ci_text)
        self.assertNotIn("continue-on-error: true", ci_text)
        self.assertNotIn("push: true", ci_text)
        self.assertNotIn("deploy-staging", ci_text)
        self.assertNotIn("terraform", ci_text.lower())
        self.assertNotIn("aws", ci_text.lower())
        self.assertNotIn("GITLEAKS_LICENSE", ci_text)
        self.assertNotIn("ALLOW_DESTRUCTIVE_MIGRATION_TESTS:", ci_text)
        self.assertNotIn("TEST_DATABASE_URL:", ci_text)
        self.assertNotIn("DATABASE_URL:", ci_text.split("containers:", 1)[0])

        # Correct packaging install, Ruff, Mypy, stale test exclusion, and Docker checks
        self.assertIn('pip install -e ".[dev]"', ci_text)
        self.assertNotIn(".[dev,aws]", ci_text)
        self.assertIn("--ignore=tests/test_phase6d3_scale.py", ci_text)
        self.assertIn("npm audit --audit-level=high", ci_text)
        self.assertIn("pip-audit --skip-editable", ci_text)
        self.assertIn("gitleaks git --redact --no-banner", ci_text)
        self.assertIn("docker compose -f infrastructure/docker-compose.yml config -q", ci_text)
        self.assertIn("docker compose -f infrastructure/docker-compose.yml --profile monitoring config -q", ci_text)

        # Every external `uses:` must be pinned to a 40-char immutable commit SHA
        uses_refs = re.findall(r"uses:\s*([^\s#]+)", ci_text)
        self.assertGreaterEqual(len(uses_refs), 7)
        for ref in uses_refs:
            self.assertRegex(
                ref,
                r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                f"GitHub Action must be pinned to an immutable 40-char commit SHA: {ref}",
            )

    def test_dependabot_covers_npm_pip_and_github_actions_weekly(self) -> None:
        dep_path = REPO_ROOT / ".github" / "dependabot.yml"
        self.assertTrue(dep_path.is_file(), "Missing .github/dependabot.yml")
        dep_text = dep_path.read_text(encoding="utf-8")

        self.assertIn("version: 2", dep_text)
        self.assertIn('package-ecosystem: "npm"', dep_text)
        self.assertIn('package-ecosystem: "pip"', dep_text)
        self.assertIn('directory: "/backend"', dep_text)
        self.assertIn('package-ecosystem: "github-actions"', dep_text)
        self.assertEqual(dep_text.count('interval: "weekly"'), 3)
        self.assertIn("open-pull-requests-limit: 5", dep_text)


class Phase74RepositoryAndBuildContextHygieneTests(unittest.TestCase):
    def test_gitignore_and_dockerignore_protect_secrets_keys_dbs_and_artifacts(self) -> None:
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for pattern in (
            ".env",
            ".env.*",
            "!.env.example",
            "*.pem",
            "*.key",
            "*.sqlite",
            "*.db",
            "node_modules/",
            "backend/.venv/",
            "dist/",
        ):
            self.assertIn(pattern, gitignore)

        root_dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
        for pattern in (
            ".git/",
            ".env",
            ".env.*",
            ".venv/",
            "node_modules/",
            "dist/",
            "backend/",
            "*.pem",
            "*.key",
            "*.db",
            "junit-*.xml",
        ):
            self.assertIn(pattern, root_dockerignore)

        backend_dockerignore = (REPO_ROOT / "backend" / ".dockerignore").read_text(encoding="utf-8")
        for pattern in (
            ".git/",
            ".venv/",
            "node_modules/",
            ".env",
            ".env.*",
            "*.pem",
            "*.key",
            "*.db",
            "tests/",
            "dist/",
            "junit-*.xml",
        ):
            self.assertIn(pattern, backend_dockerignore)

    def test_env_example_contains_placeholders_only_and_no_live_secrets(self) -> None:
        env_text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"AIza[0-9A-Za-z_-]{30,}", env_text))
        self.assertNotIn("PRIVATE KEY", env_text)
        for obsolete in (
            "AWS_REGION",
            "AWS_S3_IMPORTS_BUCKET",
            "AWS_S3_KMS_KEY_ID",
            "AWS_S3_PRESIGN_EXPIRY_SECONDS",
        ):
            self.assertNotIn(obsolete, env_text)
        self.assertIn('STORAGE_BACKEND="local_filesystem"', env_text)
        trusted_match = re.search(r'^TRUSTED_HOSTS="(.*)"$', env_text, re.MULTILINE)
        self.assertIsNotNone(trusted_match, "Missing TRUSTED_HOSTS in .env.example")
        assert trusted_match is not None
        self.assertIn("api", trusted_match.group(1))
        for secret_var in (
            "GEMINI_API_KEY",
            "POSTGRES_PASSWORD",
            "DATABASE_URL",
            "JWT_SECRET_KEY",
            "GRAFANA_ADMIN_PASSWORD",
        ):
            match = re.search(rf"^{secret_var}=(.*)$", env_text, re.MULTILINE)
            self.assertIsNotNone(match, f"Missing {secret_var} in .env.example")
            assert match is not None
            self.assertEqual(match.group(1).strip(), '""', f"{secret_var} must be empty placeholder")


if __name__ == "__main__":
    unittest.main()
