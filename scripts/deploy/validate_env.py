#!/usr/bin/env python3
"""Fail-closed environment validator for ReconcileIQ staging/production deployments (Phase 8C).

Parses a target `.env` file without shell execution and validates required settings
without ever printing secrets or credential values to stdout/stderr.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

SEMVER_VERSION_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?$"
)

_WEAK_VALUES = {
    "",
    "changeme",
    "placeholder",
    "local-dev-secret",
    "replace-with-random-secret",
    "secret",
    "password",
    "postgres",
}


def parse_env_file(env_path: Path) -> dict[str, str]:
    if not env_path.is_file():
        raise FileNotFoundError(f"Environment file not found: {env_path}")

    parsed: dict[str, str] = {}
    for line_no, raw_line in enumerate(env_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ValueError(f"Malformed line {line_no} in {env_path} (missing '=')")
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            raise ValueError(f"Invalid variable name on line {line_no} in {env_path}")
        val = raw_val.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        parsed[key] = val
    return parsed


def _is_weak(value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in _WEAK_VALUES:
        return True
    return any(marker in lowered for marker in ("changeme", "placeholder", "<postgres", "example-only"))


def validate_deploy_env(
    env: dict[str, str],
    *,
    target_env: str,
    image_tag: str | None = None,
    require_monitoring: bool = False,
) -> dict[str, object]:
    normalized_target = target_env.strip().lower()
    if normalized_target not in {"staging", "production"}:
        raise ValueError(f"Unsupported target environment '{target_env}'. Must be 'staging' or 'production'.")

    errors: list[str] = []

    raw_env = env.get("ENVIRONMENT", "").strip().lower()
    env_aliases = {
        "staging": {"staging", "stage"},
        "production": {"production", "prod"},
    }
    if raw_env not in env_aliases[normalized_target]:
        errors.append(
            f"ENVIRONMENT must match target '{normalized_target}' (got '{raw_env or '<unset>'}')."
        )

    for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        val = env.get(key, "").strip()
        if not val or _is_weak(val):
            errors.append(f"{key} must be set to a non-placeholder value.")

    db_url = env.get("DATABASE_URL", "").strip()
    if not db_url:
        errors.append("DATABASE_URL must be configured.")
    else:
        parsed_db = urlparse(db_url)
        if parsed_db.scheme not in {"postgresql+psycopg", "postgresql"}:
            errors.append("DATABASE_URL must use PostgreSQL ('postgresql+psycopg://').")
        if not parsed_db.hostname or not parsed_db.username or not parsed_db.password or not parsed_db.path.strip("/"):
            errors.append("DATABASE_URL must include scheme, user, password, host, and database name.")
        elif _is_weak(parsed_db.password):
            errors.append("DATABASE_URL password appears to be a weak placeholder.")

    for redis_key in ("REDIS_URL", "CELERY_BROKER_URL"):
        rval = env.get(redis_key, "").strip()
        if not rval:
            errors.append(f"{redis_key} must be configured.")
        else:
            parsed_r = urlparse(rval)
            if parsed_r.scheme not in {"redis", "rediss"} or not parsed_r.hostname:
                errors.append(f"{redis_key} must be a valid redis:// or rediss:// URL.")

    jwt_secret = env.get("JWT_SECRET_KEY", "").strip()
    if len(jwt_secret) < 32 or _is_weak(jwt_secret):
        errors.append("JWT_SECRET_KEY must be at least 32 characters and non-placeholder.")

    storage_backend = env.get("STORAGE_BACKEND", "local_filesystem").strip().lower()
    if storage_backend != "local_filesystem":
        errors.append(
            f"STORAGE_BACKEND must be 'local_filesystem' in {normalized_target} (got '{storage_backend}')."
        )

    local_storage_path = env.get("LOCAL_STORAGE_PATH", "").strip()
    if not local_storage_path:
        errors.append("LOCAL_STORAGE_PATH must be non-empty.")

    trusted_hosts = env.get("TRUSTED_HOSTS", "").strip()
    if not trusted_hosts or "*" in [h.strip() for h in trusted_hosts.split(",")]:
        errors.append("TRUSTED_HOSTS must be configured and must not contain wildcard '*'.")

    cors_origins = env.get("CORS_ORIGINS", "").strip()
    if not cors_origins or "*" in [c.strip() for c in cors_origins.split(",")]:
        errors.append("CORS_ORIGINS must be configured with explicit origins (never '*').")

    resolved_tag = (image_tag or env.get("RECONCILEIQ_IMAGE_TAG", "")).strip()
    if not resolved_tag or not SEMVER_VERSION_RE.match(resolved_tag):
        errors.append(
            "Release image tag must be a valid SemVer version without 'v' prefix (e.g. '0.3.0')."
        )

    if require_monitoring:
        g_user = env.get("GRAFANA_ADMIN_USER", "").strip()
        g_pass = env.get("GRAFANA_ADMIN_PASSWORD", "").strip()
        if not g_user or _is_weak(g_user):
            errors.append("GRAFANA_ADMIN_USER must be configured when monitoring is enabled.")
        if len(g_pass) < 12 or _is_weak(g_pass):
            errors.append("GRAFANA_ADMIN_PASSWORD must be >= 12 characters when monitoring is enabled.")

    if errors:
        raise ValueError("; ".join(errors))

    return {
        "status": "valid",
        "target_env": normalized_target,
        "environment": raw_env,
        "storage_backend": storage_backend,
        "image_tag": resolved_tag,
        "monitoring_validated": require_monitoring,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate ReconcileIQ deployment .env (fail-closed)")
    parser.add_argument("--env-file", required=True, help="Path to target .env file")
    parser.add_argument("--target-env", required=True, choices=["staging", "production"])
    parser.add_argument("--image-tag", default=None, help="Expected SemVer release image tag")
    parser.add_argument(
        "--require-monitoring",
        action="store_true",
        help="Validate Grafana admin credentials for --profile monitoring",
    )
    args = parser.parse_args(argv)

    try:
        env = parse_env_file(Path(args.env_file))
        summary = validate_deploy_env(
            env,
            target_env=args.target_env,
            image_tag=args.image_tag,
            require_monitoring=args.require_monitoring,
        )
        print(json.dumps(summary, indent=2))
        return 0
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: Environment validation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
