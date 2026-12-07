# ReconcileIQ Backup & Restore Runbook (Docker Compose Volumes)

## 1. Persistent Data Scope

ReconcileIQ stores durable state across local Docker named volumes (`infrastructure/docker-compose.yml`):
- **`postgres_data` (System of Record):** Users, workspaces, memberships, statements, bank lines, ledger entries, matches, AI logs, and immutable `audit_events`.
- **`local_imports` (Raw CSV Archive):** Tenant-isolated CSV artifacts under `/var/lib/reconcileiq/imports/workspaces/<workspace_id>/...` shared by `api` and `celery-worker`.
- **`redis_data` (AOF Cache/Queue):** Celery queue state (`DB 15`), results (`DB 14`), rate-limit windows, and revoked JWT `jti` claims (`redis-server --appendonly yes`).

> Back up `postgres_data` and `local_imports` together so database `Statement` metadata stays synchronized with archived raw CSV files.

## 2. Backing Up PostgreSQL & Local CSV Storage

```bash
BACKUP_DIR="./backups/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"

# 1. Logical compressed PostgreSQL backup
docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T postgres \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$BACKUP_DIR/reconcileiq.dump"

# 2. Raw CSV archive backup from the shared `local_imports` volume
docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T api \
  tar -czf - -C /var/lib/reconcileiq/imports . > "$BACKUP_DIR/local_imports.tar.gz"
```

Store backups outside the repository (and outside Docker build contexts). Never commit `.dump` or `.csv` backups.

## 3. Restoring to a Clean Environment

1. Stop `api` and `celery-worker` while restoring so no concurrent writes occur:
   ```bash
   docker compose --env-file .env -f infrastructure/docker-compose.yml stop api celery-worker
   ```
2. Restore PostgreSQL into a fresh database (never blindly overwrite active production data without inspecting a copy first):
   ```bash
   cat "$BACKUP_DIR/reconcileiq.dump" | docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T postgres \
     sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists'
   ```
3. Restore raw CSV files into `/var/lib/reconcileiq/imports` and verify ownership (`10001:10001` `reconcileiq` user):
   ```bash
   cat "$BACKUP_DIR/local_imports.tar.gz" | docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T api \
     tar -xzf - -C /var/lib/reconcileiq/imports
   ```
4. Start `api` and `celery-worker`, verify `alembic current`, check `/api/v1/health/ready`, and verify CSV download integrity (`GET /api/v1/imports/{statement_id}/download`).
