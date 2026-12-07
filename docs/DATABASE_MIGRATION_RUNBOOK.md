# ReconcileIQ Database Migration Runbook (Alembic + PostgreSQL 16)

## Migration Chain Verification

Current linear revision chain (`0` branches):
`<base> -> 0001_initial_schema -> 0002_signed_amounts_and_row_dedup -> 20261125_0003 -> 20261125_0004 -> 20261125_0005 -> 20261126_0006 -> 20261126_0007 (head)`

Verify locally inside `backend/` before running against any database:

```bash
alembic heads
alembic branches
alembic history --verbose
```

## Safe Migration Execution Rules (Docker Compose)

1. **Never** run `alembic upgrade head` concurrently from API replicas or Celery workers on startup. In `infrastructure/docker-compose.yml`, migrations execute strictly inside the one-off `migrate` service (`reconcileiq-migrate`) before `api` and `celery-worker` start.
2. Take a local PostgreSQL backup before applying new migrations to an existing volume:
   ```bash
   docker compose --env-file .env -f infrastructure/docker-compose.yml exec -T postgres \
     sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "pre_migrate_$(date -u +%Y%m%d%H%M%S).dump"
   ```
3. Run the dedicated migration container:
   ```bash
   docker compose --env-file .env -f infrastructure/docker-compose.yml run --rm migrate
   ```
4. Confirm `migrate` exits with code `0`, then start or restart `api` and `celery-worker`.
5. For least-privilege database operation, review and customize passwords in `infrastructure/postgres/roles_and_governance.sql` before applying it as your PostgreSQL migrator/superuser role.

## Financial Integrity Notes

- Never run destructive `alembic downgrade` against populated reconciliation data without a verified backup (`docs/BACKUP_RESTORE_RUNBOOK.md`).
- Keep `audit_events` immutable: `trg_audit_events_immutable` (migration `0001_initial_schema` / `20261126_0007`) blocks `UPDATE` and `DELETE` on `audit_events`.
