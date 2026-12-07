#!/usr/bin/env bash
# Zero-cost self-hosted rollback script for ReconcileIQ (Phase 8D).
# Rolls back application containers to a known-good preserved image version.
# NEVER executes `alembic downgrade` automatically to protect financial/audit data integrity.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

TARGET_ENV=""
TARGET_VERSION=""
DEPLOY_DIR=""
ALLOW_FORWARD_SCHEMA="false"
ENABLE_MONITORING="false"
SMOKE_TIMEOUT="90"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-env)
      TARGET_ENV="${2:?Missing value for --target-env}"
      shift 2
      ;;
    --target-version)
      TARGET_VERSION="${2:?Missing value for --target-version}"
      shift 2
      ;;
    --deploy-dir)
      DEPLOY_DIR="${2:?Missing value for --deploy-dir}"
      shift 2
      ;;
    --repo-dir)
      REPO_DIR="${2:?Missing value for --repo-dir}"
      shift 2
      ;;
    --allow-forward-schema)
      ALLOW_FORWARD_SCHEMA="${2:?Missing value for --allow-forward-schema}"
      shift 2
      ;;
    --enable-monitoring)
      ENABLE_MONITORING="${2:?Missing value for --enable-monitoring}"
      shift 2
      ;;
    --smoke-timeout)
      SMOKE_TIMEOUT="${2:?Missing value for --smoke-timeout}"
      shift 2
      ;;
    *)
      echo "ERROR: Unknown option '$1'" >&2
      exit 1
      ;;
  esac
done

if [[ "${TARGET_ENV}" != "staging" && "${TARGET_ENV}" != "production" ]]; then
  echo "ERROR: --target-env must be 'staging' or 'production'." >&2
  exit 1
fi
if [[ -z "${DEPLOY_DIR}" ]]; then
  echo "ERROR: --deploy-dir is required." >&2
  exit 1
fi

ENV_FILE="${DEPLOY_DIR}/.env"
COMPOSE_FILE="${REPO_DIR}/infrastructure/docker-compose.yml"
STATE_DIR="${DEPLOY_DIR}/.deploy_state"

if [[ -z "${TARGET_VERSION}" ]]; then
  if [[ -f "${STATE_DIR}/previous_version" ]]; then
    TARGET_VERSION="$(tr -d '[:space:]' < "${STATE_DIR}/previous_version")"
  fi
fi

if [[ -z "${TARGET_VERSION}" ]]; then
  echo "ERROR: No --target-version specified and no recorded previous_version in ${STATE_DIR}." >&2
  exit 1
fi
TARGET_VERSION="${TARGET_VERSION#v}"

echo "==> 1. Validating target environment (${TARGET_ENV}) for rollback to v${TARGET_VERSION}..."
VALIDATE_ARGS=(
  --env-file "${ENV_FILE}"
  --target-env "${TARGET_ENV}"
  --image-tag "${TARGET_VERSION}"
)
if [[ "${ENABLE_MONITORING}" == "true" ]]; then
  VALIDATE_ARGS+=(--require-monitoring)
fi
python3 "${REPO_DIR}/scripts/deploy/validate_env.py" "${VALIDATE_ARGS[@]}"

echo "==> 2. Ensuring rollback Docker images for v${TARGET_VERSION} are available locally..."
if ! docker image inspect "reconcileiq-backend:${TARGET_VERSION}" >/dev/null 2>&1 || \
   ! docker image inspect "reconcileiq-frontend:${TARGET_VERSION}" >/dev/null 2>&1; then
  SAVED_DIR="${DEPLOY_DIR}/releases/${TARGET_VERSION}"
  SAVED_ARCHIVE="${SAVED_DIR}/reconcileiq-images-${TARGET_VERSION}.tar.gz"
  if [[ ! -f "${SAVED_ARCHIVE}" || ! -f "${SAVED_DIR}/SHA256SUMS.txt" ]]; then
    echo "ERROR: Images for v${TARGET_VERSION} not found locally and no verified archive exists in ${SAVED_DIR}." >&2
    exit 1
  fi
  (cd "${SAVED_DIR}" && sha256sum -c SHA256SUMS.txt)
  gzip -dc "${SAVED_ARCHIVE}" | docker load
fi

export RECONCILEIQ_IMAGE_TAG="${TARGET_VERSION}"
export APP_VERSION="${TARGET_VERSION}"

MANIFEST_FILE="${DEPLOY_DIR}/releases/${TARGET_VERSION}/release-manifest.json"
GIT_SHA="unknown"
BUILD_DATE="unknown"
if [[ -f "${MANIFEST_FILE}" ]]; then
  read -r GIT_SHA BUILD_DATE < <(
    python3 - "${MANIFEST_FILE}" <<'PY'
import json, sys
m = json.loads(open(sys.argv[1], encoding="utf-8").read())
print(m.get("git_sha", "unknown"), m.get("build_date", "unknown"))
PY
  )
fi
export GIT_SHA
export BUILD_DATE

echo "==> 3. Checking Alembic schema compatibility (automatic downgrade is strictly disabled)..."
CURRENT_REV="$(
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" run --rm --no-deps \
    --entrypoint alembic migrate current 2>/dev/null | awk '{print $1}' | tail -n 1 || true
)"
TARGET_HEAD="$(
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" run --rm --no-deps \
    --entrypoint alembic migrate heads 2>/dev/null | awk '{print $1}' | tail -n 1 || true
)"

echo "Database Alembic revision: ${CURRENT_REV:-unknown}; target image head: ${TARGET_HEAD:-unknown}"
if [[ -n "${CURRENT_REV}" && -n "${TARGET_HEAD}" && "${CURRENT_REV}" != "${TARGET_HEAD}" ]]; then
  if [[ "${ALLOW_FORWARD_SCHEMA}" != "true" ]]; then
    LAST_BACKUP="(none recorded)"
    if [[ -f "${STATE_DIR}/last_backup_path" ]]; then
      LAST_BACKUP="$(cat "${STATE_DIR}/last_backup_path")"
    fi
    echo "ERROR: Live PostgreSQL schema (${CURRENT_REV}) differs from target v${TARGET_VERSION} head (${TARGET_HEAD})." >&2
    echo "Automatic 'alembic downgrade' is blocked to preserve financial and audit data." >&2
    echo "If v${TARGET_VERSION} is compatible with the additive forward schema, re-run with --allow-forward-schema true." >&2
    echo "Otherwise, restore the verified pre-migration backup explicitly using scripts/deploy/restore_db_backup.sh (latest: ${LAST_BACKUP})." >&2
    exit 1
  fi
  echo "WARNING: Proceeding with forward-schema compatibility override (--allow-forward-schema true)."
fi

COMPOSE_PROFILE_ARGS=()
if [[ "${ENABLE_MONITORING}" == "true" ]]; then
  COMPOSE_PROFILE_ARGS=(--profile monitoring)
fi

echo "==> 4. Restarting services on preserved image tag v${TARGET_VERSION}..."
SERVICES=(api celery-worker frontend)
if [[ "${ENABLE_MONITORING}" == "true" ]]; then
  SERVICES+=(prometheus grafana)
fi
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" "${COMPOSE_PROFILE_ARGS[@]}" \
  up -d --no-build --wait "${SERVICES[@]}"

echo "==> 5. Running post-rollback smoke tests..."
"${REPO_DIR}/scripts/deploy/smoke_test.sh" \
  --expected-version "${TARGET_VERSION}" \
  --timeout-seconds "${SMOKE_TIMEOUT}" \
  --env-file "${ENV_FILE}" \
  --compose-file "${COMPOSE_FILE}"

CURRENT_BEFORE=""
if [[ -f "${STATE_DIR}/current_version" ]]; then
  CURRENT_BEFORE="$(tr -d '[:space:]' < "${STATE_DIR}/current_version")"
fi
printf '%s\n' "${TARGET_VERSION}" > "${STATE_DIR}/current_version"
printf '%s\trollback\tenv=%s\tversion=%s\tfrom=%s\tschema=%s\n' \
  "$(date -u +%Y%m%dT%H%M%SZ)" "${TARGET_ENV}" "${TARGET_VERSION}" "${CURRENT_BEFORE:-unknown}" "${CURRENT_REV:-unknown}" \
  >> "${STATE_DIR}/deploy_history.log"

echo "Rollback of ReconcileIQ (${TARGET_ENV}) to v${TARGET_VERSION} completed and verified."
