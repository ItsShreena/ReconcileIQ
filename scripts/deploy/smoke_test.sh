#!/usr/bin/env bash
# Post-deploy / post-rollback verification smoke tests for ReconcileIQ (Phase 8C & 8D).
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:3000}"
EXPECTED_VERSION=""
TIMEOUT_SECONDS="${SMOKE_TIMEOUT_SECONDS:-90}"
ENV_FILE=""
COMPOSE_FILE="infrastructure/docker-compose.yml"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --base-url)
      BASE_URL="${2:?Missing value for --base-url}"
      shift 2
      ;;
    --expected-version)
      EXPECTED_VERSION="${2:?Missing value for --expected-version}"
      shift 2
      ;;
    --timeout-seconds)
      TIMEOUT_SECONDS="${2:?Missing value for --timeout-seconds}"
      shift 2
      ;;
    --env-file)
      ENV_FILE="${2:?Missing value for --env-file}"
      shift 2
      ;;
    --compose-file)
      COMPOSE_FILE="${2:?Missing value for --compose-file}"
      shift 2
      ;;
    *)
      echo "ERROR: Unknown option '$1'" >&2
      exit 1
      ;;
  esac
done

BASE_URL="${BASE_URL%/}"

echo "Waiting up to ${TIMEOUT_SECONDS}s for ReconcileIQ readiness at ${BASE_URL}..."
DEADLINE=$(( $(date +%s) + TIMEOUT_SECONDS ))
READY_JSON=""

while true; do
  HTTP_CODE="$(curl -sS -o /tmp/reconcileiq_ready.json -w '%{http_code}' "${BASE_URL}/api/v1/health/ready" || true)"
  if [[ "${HTTP_CODE}" == "200" ]]; then
    READY_JSON="$(cat /tmp/reconcileiq_ready.json)"
    break
  fi
  if [[ $(date +%s) -ge ${DEADLINE} ]]; then
    echo "ERROR: Timed out waiting for /api/v1/health/ready (last HTTP status: ${HTTP_CODE})" >&2
    rm -f /tmp/reconcileiq_ready.json
    exit 1
  fi
  sleep 3
done
rm -f /tmp/reconcileiq_ready.json

echo "1. Checking Nginx health endpoint (/healthz)..."
HEALTHZ_CODE="$(curl -sS -o /dev/null -w '%{http_code}' "${BASE_URL}/healthz")"
if [[ "${HEALTHZ_CODE}" != "200" ]]; then
  echo "ERROR: Expected 200 from /healthz, got ${HEALTHZ_CODE}" >&2
  exit 1
fi

echo "2. Checking frontend SPA index (/)..."
INDEX_CODE="$(curl -sS -o /dev/null -w '%{http_code}' "${BASE_URL}/")"
if [[ "${INDEX_CODE}" != "200" ]]; then
  echo "ERROR: Expected 200 from /, got ${INDEX_CODE}" >&2
  exit 1
fi

echo "3. Checking public /metrics isolation on Nginx (must return 404)..."
METRICS_CODE="$(curl -sS -o /dev/null -w '%{http_code}' "${BASE_URL}/metrics")"
if [[ "${METRICS_CODE}" != "404" ]]; then
  echo "ERROR: Security check failed — expected 404 on public /metrics, got ${METRICS_CODE}" >&2
  exit 1
fi

echo "4. Checking API liveness and health endpoints..."
LIVE_JSON="$(curl -fsS "${BASE_URL}/api/v1/health/live")"
HEALTH_JSON="$(curl -fsS "${BASE_URL}/api/v1/health")"
VERSION_JSON="$(curl -fsS "${BASE_URL}/api/v1/version")"

python3 - "${LIVE_JSON}" "${READY_JSON}" "${HEALTH_JSON}" "${VERSION_JSON}" "${EXPECTED_VERSION}" <<'PY'
import json
import sys

live = json.loads(sys.argv[1])
ready = json.loads(sys.argv[2])
health = json.loads(sys.argv[3])
ver = json.loads(sys.argv[4])
expected_version = sys.argv[5].strip()

assert live.get("status") == "alive", f"Unexpected live status: {live}"
assert ready.get("status") == "ready", f"Unexpected ready status: {ready}"
assert ready.get("config_valid") is True, f"Config invalid: {ready}"
assert health.get("status") == "ok", f"Unexpected health status: {health}"

reported_version = ver.get("version")
assert reported_version, f"Missing version in /api/v1/version: {ver}"
if expected_version:
    assert reported_version == expected_version, (
        f"Deployed API version mismatch: expected '{expected_version}', got '{reported_version}'"
    )
    assert health.get("version") == expected_version, (
        f"/api/v1/health version mismatch: expected '{expected_version}', got '{health.get('version')}'"
    )
print(
    json.dumps(
        {
            "smoke_test": "passed",
            "version": reported_version,
            "git_sha": ver.get("git_sha", "unknown"),
            "environment": ver.get("environment", "unknown"),
        }
    )
)
PY

echo "5. Checking unauthenticated auth fail-closed boundary (/api/v1/imports -> 401)..."
UNAUTH_CODE="$(curl -sS -o /dev/null -w '%{http_code}' "${BASE_URL}/api/v1/imports")"
if [[ "${UNAUTH_CODE}" != "401" ]]; then
  echo "ERROR: Expected 401 on unauthenticated /api/v1/imports, got ${UNAUTH_CODE}" >&2
  exit 1
fi

if [[ -n "${ENV_FILE}" && -f "${ENV_FILE}" && -f "${COMPOSE_FILE}" ]] && command -v docker >/dev/null 2>&1; then
  echo "6. Verifying Celery worker container ping..."
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" exec -T celery-worker \
    sh -c 'celery -A app.workers.celery_app inspect ping -d "celery@$HOSTNAME" --timeout=5 | grep -q pong'
fi

echo "All ReconcileIQ smoke checks passed."
