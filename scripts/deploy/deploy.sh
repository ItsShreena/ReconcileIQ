#!/usr/bin/env bash
# Zero-cost self-hosted deployment script for ReconcileIQ (Phase 8C).
# Loads verified release archive images, validates .env, creates a verified pg_dump backup,
# runs Alembic migrations via the dedicated one-off migrate service, deploys via Docker Compose,
# and executes post-deploy smoke tests.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

TARGET_ENV=""
VERSION=""
BUNDLE_DIR=""
DEPLOY_DIR=""
ENABLE_MONITORING="false"
SMOKE_TIMEOUT="90"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-env)
      TARGET_ENV="${2:?Missing value for --target-env}"
      shift 2
      ;;
    --version)
      VERSION="${2:?Missing value for --version}"
      shift 2
      ;;
    --bundle-dir)
      BUNDLE_DIR="${2:?Missing value for --bundle-dir}"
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
if [[ -z "${VERSION}" || -z "${BUNDLE_DIR}" || -z "${DEPLOY_DIR}" ]]; then
  echo "ERROR: --version, --bundle-dir, and --deploy-dir are required." >&2
  exit 1
fi

VERSION="${VERSION#v}"
ENV_FILE="${DEPLOY_DIR}/.env"
COMPOSE_FILE="${REPO_DIR}/infrastructure/docker-compose.yml"
STATE_DIR="${DEPLOY_DIR}/.deploy_state"
BACKUP_DIR="${DEPLOY_DIR}/backups"
RELEASE_ARCHIVE_DIR="${DEPLOY_DIR}/releases/${VERSION}"
IMAGE_ARCHIVE="${BUNDLE_DIR}/reconcileiq-images-${VERSION}.tar.gz"
MANIFEST_FILE="${BUNDLE_DIR}/release-manifest.json"
CHECKSUMS_FILE="${BUNDLE_DIR}/SHA256SUMS.txt"

if [[ ! -f "${COMPOSE_FILE}" ]]; then
  echo "ERROR: Missing Docker Compose file at ${COMPOSE_FILE}" >&2
  exit 1
fi
if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERROR: Missing target environment file at ${ENV_FILE}" >&2
  exit 1
fi
if [[ ! -f "${IMAGE_ARCHIVE}" || ! -f "${CHECKSUMS_FILE}" ]]; then
  echo "ERROR: Release bundle in ${BUNDLE_DIR} must contain reconcileiq-images-${VERSION}.tar.gz and SHA256SUMS.txt" >&2
  exit 1
fi

echo "==> 1. Validating target environment (${TARGET_ENV}) configuration..."
VALIDATE_ARGS=(
  --env-file "${ENV_FILE}"
  --target-env "${TARGET_ENV}"
  --image-tag "${VERSION}"
)
if [[ "${ENABLE_MONITORING}" == "true" ]]; then
  VALIDATE_ARGS+=(--require-monitoring)
fi
python3 "${REPO_DIR}/scripts/deploy/validate_env.py" "${VALIDATE_ARGS[@]}"

echo "==> 2. Verifying release bundle SHA-256 checksums..."
(cd "${BUNDLE_DIR}" && sha256sum -c SHA256SUMS.txt)

echo "==> 3. Loading verified Docker images for v${VERSION}..."
gzip -dc "${IMAGE_ARCHIVE}" | docker load
docker image inspect "reconcileiq-backend:${VERSION}" >/dev/null
docker image inspect "reconcileiq-frontend:${VERSION}" >/dev/null

mkdir -p "${STATE_DIR}" "${BACKUP_DIR}" "${RELEASE_ARCHIVE_DIR}"
cp -f "${IMAGE_ARCHIVE}" "${CHECKSUMS_FILE}" "${RELEASE_ARCHIVE_DIR}/"
if [[ -f "${MANIFEST_FILE}" ]]; then
  cp -f "${MANIFEST_FILE}" "${RELEASE_ARCHIVE_DIR}/"
fi

# Resolve Git SHA and Build Date cleanly from release-manifest.json if present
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

export RECONCILEIQ_IMAGE_TAG="${VERSION}"
export APP_VERSION="${VERSION}"
export GIT_SHA
export BUILD_DATE

PREVIOUS_VERSION=""
if [[ -f "${STATE_DIR}/current_version" ]]; then
  PREVIOUS_VERSION="$(tr -d '[:space:]' < "${STATE_DIR}/current_version")"
  if [[ -n "${PREVIOUS_VERSION}" && "${PREVIOUS_VERSION}" != "${VERSION}" ]]; then
    printf '%s\n' "${PREVIOUS_VERSION}" > "${STATE_DIR}/previous_version"
  fi
fi

COMPOSE_PROFILE_ARGS=()
if [[ "${ENABLE_MONITORING}" == "true" ]]; then
  COMPOSE_PROFILE_ARGS=(--profile monitoring)
fi

echo "==> 4. Ensuring PostgreSQL 16 and Redis 7 are running and healthy..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --wait postgres redis

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_FILE="${BACKUP_DIR}/pre_deploy_${TARGET_ENV}_${VERSION}_${TIMESTAMP}.dump"

echo "==> 5. Taking verified pre-migration PostgreSQL backup..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" exec -T postgres \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "${BACKUP_FILE}"
if [[ ! -s "${BACKUP_FILE}" ]]; then
  echo "ERROR: Pre-migration pg_dump created an empty backup file (${BACKUP_FILE}). Aborting." >&2
  exit 1
fi
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" exec -T postgres \
  sh -c 'pg_restore --list' < "${BACKUP_FILE}" >/dev/null
(cd "${BACKUP_DIR}" && sha256sum "$(basename "${BACKUP_FILE}")" > "$(basename "${BACKUP_FILE}").sha256")
printf '%s\n' "${BACKUP_FILE}" > "${STATE_DIR}/last_backup_path"
echo "Verified backup stored at ${BACKUP_FILE}"

echo "==> 6. Applying Alembic migrations via dedicated migrate service..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" run --rm migrate

echo "==> 7. Starting versioned services (api, celery-worker, frontend) with --no-build..."
SERVICES=(api celery-worker frontend)
if [[ "${ENABLE_MONITORING}" == "true" ]]; then
  SERVICES+=(prometheus grafana)
fi
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" "${COMPOSE_PROFILE_ARGS[@]}" \
  up -d --no-build --wait "${SERVICES[@]}"

echo "==> 8. Running post-deploy smoke tests..."
"${REPO_DIR}/scripts/deploy/smoke_test.sh" \
  --expected-version "${VERSION}" \
  --timeout-seconds "${SMOKE_TIMEOUT}" \
  --env-file "${ENV_FILE}" \
  --compose-file "${COMPOSE_FILE}"

printf '%s\n' "${VERSION}" > "${STATE_DIR}/current_version"
printf '%s\tdeploy\tenv=%s\tversion=%s\tprev=%s\tgit_sha=%s\tbackup=%s\n' \
  "${TIMESTAMP}" "${TARGET_ENV}" "${VERSION}" "${PREVIOUS_VERSION:-none}" "${GIT_SHA}" "${BACKUP_FILE}" \
  >> "${STATE_DIR}/deploy_history.log"

echo "Deployment of ReconcileIQ v${VERSION} to ${TARGET_ENV} succeeded."
