-- ReconcileIQ PostgreSQL 16 Least-Privilege Roles & Governance Baseline
-- Executed by DBA / bootstrap operator using the master migrator account (`reconcileiq_migrator`).
-- NOTE: Do NOT execute DDL or drop/truncate data blindly. Review password placeholders before running.

-- 1. Create dedicated non-superuser runtime role for API and Celery worker containers
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reconcileiq_app') THEN
        CREATE ROLE reconcileiq_app WITH
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOREPLICATION
            CONNECTION LIMIT 100
            PASSWORD 'CHANGE_ME_STRONG_APP_ROLE_PASSWORD';
    END IF;
END
$$;

-- 2. Restrict default public schema creation privileges
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO reconcileiq_app;

-- 3. Grant runtime DML permissions on existing tables (DDL remains restricted to reconcileiq_migrator)
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO reconcileiq_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO reconcileiq_app;

-- 4. Enforce append-only audit trail immutability at BOTH role privilege & trigger layers
-- Even if a superuser/migrator bypasses app code, `trg_audit_events_immutable` blocks UPDATE/DELETE,
-- and the runtime role lacks UPDATE/DELETE privileges on `audit_events` outright.
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_events FROM reconcileiq_app;
GRANT SELECT, INSERT ON TABLE public.audit_events TO reconcileiq_app;

-- 5. Default privileges for future tables created by reconcileiq_migrator via Alembic
ALTER DEFAULT PRIVILEGES FOR ROLE reconcileiq_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO reconcileiq_app;

ALTER DEFAULT PRIVILEGES FOR ROLE reconcileiq_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO reconcileiq_app;

-- 6. Defensive statement timeout on the runtime role (prevents runaway reporting queries)
ALTER ROLE reconcileiq_app SET statement_timeout = '30s';
ALTER ROLE reconcileiq_app SET lock_timeout = '10s';
ALTER ROLE reconcileiq_app SET idle_in_transaction_session_timeout = '60s';
