#!/usr/bin/env bash
# Explicit operator-confirmed PostgreSQL backup restore script (Phase 8D).
# Never invoked automatically during deploy or rollback. Requires exact confirmation token.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

DEPLOY_DIR=""
BACKUP_FILE=""
CONFIRM_RESTORE=""
SKIP_STOP="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --deploy-dir)
      DEPLOY_DIR="${2:?Missing value for --deploy-dir}"
      shift 2
      ;;
    --backup-file)
      BACKUP_FILE="${2:?Missing value for --backup-file}"
      shift 2
      ;;
    --confirm-restore)
      CONFIRM_RESTORE="${2:?Missing value for --confirm-restore}"
      shift 2
      ;;
    --repo-dir)
      REPO_DIR="${2:?Missing value for --repo-dir}"
      shift 2
      ;;
    --skip-stop)
      SKIP_STOP="true"
      shift 1
      ;;
    *)
      echo "ERROR: Unknown option '$1'" >&2
      exit 1
      ;;
  esac
done

if [[ -z "${DEPLOY_DIR}" || -z "${BACKUP_FILE}" || -z "${CONFIRM_RESTORE}" ]]; then
  echo "ERROR: --deploy-dir, --backup-file, and --confirm-restore are required." >&2
  exit 1
fi

ENV_FILE="${DEPLOY_DIR}/.env"
COMPOSE_FILE="${REPO_DIR}/infrastructure/docker-compose.yml"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERROR: Missing .env file at ${ENV_FILE}" >&2
  exit 1
fi
if [[ ! -f "${BACKUP_FILE}" ]]; then
  echo "ERROR: Backup file not found at ${BACKUP_FILE}" >&2
  exit 1
fi

EXPECTED_TOKEN="$(
  python3 - "${ENV_FILE}" "${REPO_DIR}/scripts/deploy" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from validate_env import parse_env_file
env = parse_env_file(Path(sys.argv[1]))
db = env.get("POSTGRES_DB", "").strip()
if not db:
    raise SystemExit("POSTGRES_DB is unset in .env")
print(f"RESTORE-{db}")
PY
)"

if [[ "${CONFIRM_RESTORE}" != "${EXPECTED_TOKEN}" ]]; then
  echo "ERROR: Confirmation token mismatch. Pass --confirm-restore \"${EXPECTED_TOKEN}\" to proceed." >&2
  exit 1
fi

if [[ -f "${BACKUP_FILE}.sha256" ]]; then
  echo "==> Verifying backup SHA-256 checksum..."
  (cd "$(dirname "${BACKUP_FILE}")" && sha256sum -c "$(basename "${BACKUP_FILE}.sha256")")
fi

echo "==> Ensuring postgres container is healthy..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --wait postgres

echo "==> Verifying pg_restore archive contents..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" exec -T postgres \
  sh -c 'pg_restore --list' < "${BACKUP_FILE}" >/dev/null

if [[ "${SKIP_STOP}" != "true" ]]; then
  echo "==> Stopping api and celery-worker before restore..."
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" stop api celery-worker || true
fi

echo "==> Restoring PostgreSQL backup into target database..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" exec -T postgres \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner' < "${BACKUP_FILE}"

echo "Database restore from ${BACKUP_FILE} completed. Restart or roll back application services and run smoke_test.sh."
