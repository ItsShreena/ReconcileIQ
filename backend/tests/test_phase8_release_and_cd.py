"""Phase 8 verification tests for Release Management, Continuous Delivery, Deployment & Rollback."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "release"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "deploy"))

import release_tool  # noqa: E402
import validate_env  # noqa: E402

FULL_BACKEND_AVAILABLE = importlib.util.find_spec("fastapi") is not None


class Phase8ReleaseManagementTests(unittest.TestCase):
    def test_semver_tag_validation_and_repo_manifest_parity(self) -> None:
        current_ver = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        parsed_ver, is_pre = release_tool.parse_semver_tag(f"v{current_ver}")
        self.assertEqual(parsed_ver, current_ver)
        self.assertFalse(is_pre)

        pre_ver, pre_flag = release_tool.parse_semver_tag("v1.2.3-rc.1")
        self.assertEqual(pre_ver, "1.2.3-rc.1")
        self.assertTrue(pre_flag)

        for bad_tag in ("0.3.0", "v01.2.3", "v1.2", "v1.2.3+meta", "release-1", "v1.2.3;rm"):
            with self.assertRaises(ValueError):
                release_tool.parse_semver_tag(bad_tag)

        parity = release_tool.validate_tag_parity(f"v{current_ver}", REPO_ROOT)
        self.assertEqual(parity["version"], current_ver)
        self.assertEqual(
            parity["manifests"],
            {
                "VERSION": current_ver,
                "package.json": current_ver,
                "backend/pyproject.toml": current_ver,
            },
        )

        with self.assertRaises(ValueError):
            release_tool.validate_tag_parity("v99.0.0", REPO_ROOT)

    def test_changelog_generation_from_temp_git_history_and_fallback(self) -> None:
        fallback_md = release_tool.build_changelog_markdown(
            tag="v0.3.0",
            repo_root=Path(tempfile.gettempdir()),
            git_sha="deadbeef1234",
        )
        self.assertIn("# ReconcileIQ v0.3.0", fallback_md)
        self.assertIn("`deadbeef1234`", fallback_md)
        self.assertIn("sha256sum -c SHA256SUMS.txt", fallback_md)

        git_bin = shutil.which("git")
        if not git_bin:
            self.skipTest("git CLI not installed in environment")

        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = Path(tmp_dir)
            subprocess.run([git_bin, "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                [git_bin, "config", "user.email", "ci@reconcileiq.local"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [git_bin, "config", "user.name", "ReconcileIQ CI"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            (repo / "README.md").write_text("v0.2.0\n", encoding="utf-8")
            subprocess.run([git_bin, "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                [git_bin, "commit", "-m", "chore: initial release"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            subprocess.run([git_bin, "tag", "v0.2.0"], cwd=repo, check=True, capture_output=True)

            (repo / "feature.txt").write_text("x\n", encoding="utf-8")
            subprocess.run([git_bin, "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                [git_bin, "commit", "-m", "feat: add release metadata endpoint"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            (repo / "fix.txt").write_text("y\n", encoding="utf-8")
            subprocess.run([git_bin, "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                [git_bin, "commit", "-m", "security: verify SHA-256 bundles"],
                cwd=repo,
                check=True,
                capture_output=True,
            )

            md = release_tool.build_changelog_markdown(tag="v0.3.0", repo_root=repo)
            self.assertIn("- **Previous Tag:** `v0.2.0`", md)
            self.assertIn("### Features", md)
            self.assertIn("feat: add release metadata endpoint", md)
            self.assertIn("### Security & Hardening", md)
            self.assertIn("security: verify SHA-256 bundles", md)

    def test_cyclonedx_sboms_checksums_and_manifest_generation(self) -> None:
        fe_sbom = release_tool.generate_frontend_sbom("0.3.0", REPO_ROOT)
        self.assertEqual(fe_sbom["bomFormat"], "CycloneDX")
        self.assertEqual(fe_sbom["specVersion"], "1.5")
        fe_names = {c["name"] for c in fe_sbom["components"]}  # type: ignore[index]
        self.assertIn("react", fe_names)
        self.assertIn("vite", fe_names)

        be_sbom = release_tool.generate_backend_sbom("0.3.0", REPO_ROOT)
        self.assertEqual(be_sbom["bomFormat"], "CycloneDX")
        self.assertEqual(be_sbom["specVersion"], "1.5")
        be_names = {c["name"].lower() for c in be_sbom["components"]}  # type: ignore[index]
        self.assertIn("fastapi", be_names)
        self.assertIn("sqlalchemy", be_names)

        with tempfile.TemporaryDirectory() as tmp_dir:
            bundle = Path(tmp_dir)
            (bundle / "reconcileiq-frontend-0.3.0.cdx.json").write_text(
                json.dumps(fe_sbom), encoding="utf-8"
            )
            (bundle / "reconcileiq-backend-0.3.0.cdx.json").write_text(
                json.dumps(be_sbom), encoding="utf-8"
            )
            manifest_path = release_tool.write_release_manifest(
                version="0.3.0",
                tag="v0.3.0",
                git_sha="abc123def456",
                build_date="2026-12-01T00:00:00Z",
                artifact_dir=bundle,
                output_file=bundle / "release-manifest.json",
            )
            checksum_path = release_tool.write_checksums(bundle, bundle / "SHA256SUMS.txt")

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["version"], "0.3.0")
            self.assertEqual(manifest["images"], ["reconcileiq-backend:0.3.0", "reconcileiq-frontend:0.3.0"])
            self.assertEqual(len(manifest["artifacts"]), 2)

            sums_lines = checksum_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(sums_lines), 3)
            for line in sums_lines:
                digest, fname = line.split("  ", 1)
                self.assertEqual(len(digest), 64)
                self.assertEqual(digest, release_tool.compute_sha256(bundle / fname))


class Phase8DeployEnvAndScriptsSecurityTests(unittest.TestCase):
    def _valid_env(self, target_env: str = "staging") -> dict[str, str]:
        return {
            "ENVIRONMENT": target_env,
            "POSTGRES_USER": "reconcileiq_app",
            "POSTGRES_PASSWORD": "StrongDbPasswordValue99",
            "POSTGRES_DB": f"reconcileiq_{target_env}",
            "DATABASE_URL": f"postgresql+psycopg://reconcileiq_app:StrongDbPasswordValue99@postgres:5432/reconcileiq_{target_env}",
            "REDIS_URL": "redis://redis:6379/15",
            "CELERY_BROKER_URL": "redis://redis:6379/15",
            "JWT_SECRET_KEY": "a" * 48,
            "STORAGE_BACKEND": "local_filesystem",
            "LOCAL_STORAGE_PATH": "/var/lib/reconcileiq/imports",
            "TRUSTED_HOSTS": "localhost,127.0.0.1,frontend,api",
            "CORS_ORIGINS": "https://reconcileiq.internal",
            "RECONCILEIQ_IMAGE_TAG": "0.3.0",
            "GRAFANA_ADMIN_USER": "opsadmin",
            "GRAFANA_ADMIN_PASSWORD": "GrafanaStrongPass99",
        }

    def test_validate_env_accepts_hardened_config_and_fails_closed_on_violations(self) -> None:
        summary = validate_env.validate_deploy_env(
            self._valid_env("production"),
            target_env="production",
            image_tag="0.3.0",
            require_monitoring=True,
        )
        self.assertEqual(summary["status"], "valid")
        self.assertEqual(summary["target_env"], "production")
        self.assertEqual(summary["image_tag"], "0.3.0")

        # Environment mismatch fails closed
        with self.assertRaises(ValueError):
            validate_env.validate_deploy_env(
                self._valid_env("staging"),
                target_env="production",
                image_tag="0.3.0",
            )

        # Weak JWT or ephemeral storage or wildcard host/CORS fails closed
        for field, bad_val in (
            ("JWT_SECRET_KEY", "short"),
            ("STORAGE_BACKEND", "local_memory"),
            ("TRUSTED_HOSTS", "*"),
            ("CORS_ORIGINS", "*"),
            ("POSTGRES_PASSWORD", "changeme"),
        ):
            env = self._valid_env("staging")
            env[field] = bad_val
            with self.assertRaises(ValueError, msg=f"Expected failure for {field}={bad_val}"):
                validate_env.validate_deploy_env(env, target_env="staging", image_tag="0.3.0")

    def test_release_and_deploy_workflows_security_and_constraints(self) -> None:
        release_text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        deploy_text = (REPO_ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")

        for name, text in (("release.yml", release_text), ("deploy.yml", deploy_text)):
            # Never run on untrusted pull requests or use paid cloud/registry infrastructure
            self.assertNotIn("pull_request:", text, name)
            self.assertNotIn("pull_request_target:", text, name)
            self.assertNotIn("push: true", text, name)
            self.assertNotIn("continue-on-error: true", text, name)
            self.assertNotIn("|| true", text, name)
            self.assertNotIn("write-all", text, name)
            self.assertNotIn("terraform", text.lower(), name)
            self.assertNotIn("aws", text.lower(), name)
            self.assertNotIn("kubectl", text.lower(), name)

            # Every external GitHub Action must remain pinned to a 40-char immutable SHA
            uses_refs = re.findall(r"uses:\s*([^\s#]+)", text)
            self.assertGreaterEqual(len(uses_refs), 2, name)
            for ref in uses_refs:
                self.assertRegex(
                    ref,
                    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                    f"Action in {name} must be pinned to 40-char SHA: {ref}",
                )

        # Release workflow checks: SemVer tag + manual dispatch, CI verification, SBOM, Trivy, prod approval
        self.assertIn("tags:", release_text)
        self.assertIn("workflow_dispatch:", release_text)
        self.assertIn("actions/workflows/ci.yml/runs", release_text)
        self.assertIn("generate-sbom", release_text)
        self.assertIn("sha256sum -c SHA256SUMS.txt", release_text)
        self.assertIn("environment: production", release_text)

        # Deploy workflow checks: workflow_dispatch only, staging/production choices, Environment gate
        self.assertNotIn("push:", deploy_text)
        self.assertIn("workflow_dispatch:", deploy_text)
        self.assertIn("- staging", deploy_text)
        self.assertIn("- production", deploy_text)
        self.assertIn("environment: ${{ inputs.target_environment }}", deploy_text)
        self.assertIn("runs-on: [self-hosted, linux]", deploy_text)
        self.assertIn("scripts/deploy/deploy.sh", deploy_text)
        self.assertIn("scripts/deploy/rollback.sh", deploy_text)

    def test_deploy_rollback_and_restore_scripts_enforce_safety_guards(self) -> None:
        deploy_sh = (REPO_ROOT / "scripts" / "deploy" / "deploy.sh").read_text(encoding="utf-8")
        rollback_sh = (REPO_ROOT / "scripts" / "deploy" / "rollback.sh").read_text(encoding="utf-8")
        restore_sh = (REPO_ROOT / "scripts" / "deploy" / "restore_db_backup.sh").read_text(encoding="utf-8")
        smoke_sh = (REPO_ROOT / "scripts" / "deploy" / "smoke_test.sh").read_text(encoding="utf-8")

        for name, script in (
            ("deploy.sh", deploy_sh),
            ("rollback.sh", rollback_sh),
            ("restore_db_backup.sh", restore_sh),
            ("smoke_test.sh", smoke_sh),
        ):
            self.assertIn("set -euo pipefail", script, name)

        # Deploy must verify bundle, dump DB + verify pg_restore --list BEFORE migrate, then smoke test
        self.assertIn("sha256sum -c SHA256SUMS.txt", deploy_sh)
        self.assertIn("pg_dump", deploy_sh)
        self.assertIn("pg_restore --list", deploy_sh)
        self.assertLess(deploy_sh.index("pg_dump"), deploy_sh.index("run --rm migrate"))
        self.assertIn("smoke_test.sh", deploy_sh)

        # Rollback must never run alembic downgrade automatically
        executable_lines = "\n".join(
            line for line in rollback_sh.splitlines()
            if not line.lstrip().startswith("#") and not line.lstrip().startswith("echo ")
        )
        self.assertNotRegex(executable_lines, r"alembic\s+downgrade")
        self.assertIn("alembic", rollback_sh)
        self.assertIn("--no-build", rollback_sh)
        self.assertIn("smoke_test.sh", rollback_sh)

        # Explicit DB restore requires exact confirmation token and checksum + archive checks
        self.assertIn("--confirm-restore", restore_sh)
        self.assertIn("RESTORE-{db}", restore_sh)
        self.assertIn("pg_restore --list", restore_sh)

        # Smoke test checks public /metrics isolation, readiness, version, and auth fail-closed
        self.assertIn("/api/v1/health/ready", smoke_sh)
        self.assertIn("/api/v1/version", smoke_sh)
        self.assertIn("/metrics", smoke_sh)
        self.assertIn("401", smoke_sh)

    def test_dockerfiles_and_compose_include_version_metadata(self) -> None:
        backend_df = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
        frontend_df = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        compose_yml = (REPO_ROOT / "infrastructure" / "docker-compose.yml").read_text(encoding="utf-8")

        self.assertIn("ARG APP_VERSION=", backend_df)
        self.assertIn("org.opencontainers.image.version", backend_df)
        self.assertIn("ARG VITE_APP_VERSION=", frontend_df)
        self.assertIn("org.opencontainers.image.version", frontend_df)
        self.assertIn("reconcileiq-backend:${RECONCILEIQ_IMAGE_TAG:-local}", compose_yml)
        self.assertIn("reconcileiq-frontend:${RECONCILEIQ_IMAGE_TAG:-local}", compose_yml)


@unittest.skipUnless(FULL_BACKEND_AVAILABLE, "FastAPI dependencies not installed in environment")
class Phase8BackendVersionEndpointTests(unittest.TestCase):
    def test_version_and_health_endpoints_report_build_metadata(self) -> None:
        backend_dir = str(REPO_ROOT / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)

        from fastapi.testclient import TestClient

        from app.core.config import get_settings
        from app.main import create_app

        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "test",
                "APP_VERSION": "0.3.0",
                "GIT_SHA": "abc123def456",
                "BUILD_DATE": "2026-12-01T00:00:00Z",
            },
        ):
            get_settings.cache_clear()
            app = create_app()
            client = TestClient(app, base_url="http://testserver")

            ver_resp = client.get("/api/v1/version")
            self.assertEqual(ver_resp.status_code, 200)
            ver_data = ver_resp.json()
            self.assertEqual(ver_data["version"], "0.3.0")
            self.assertEqual(ver_data["git_sha"], "abc123def456")
            self.assertEqual(ver_data["build_date"], "2026-12-01T00:00:00Z")

            health_resp = client.get("/api/v1/health")
            self.assertEqual(health_resp.status_code, 200)
            health_data = health_resp.json()
            self.assertEqual(health_data["version"], "0.3.0")
            self.assertEqual(health_data["git_sha"], "abc123def456")

            live_resp = client.get("/api/v1/health/live")
            self.assertEqual(live_resp.status_code, 200)
            self.assertEqual(live_resp.json()["version"], "0.3.0")
            get_settings.cache_clear()


if __name__ == "__main__":
    unittest.main()
