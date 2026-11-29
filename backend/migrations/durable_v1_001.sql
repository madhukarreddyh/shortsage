-- =============================================================================
-- ShortSage DURABLE SYSTEM v1 — DDL
-- =============================================================================
-- TARGET PROJECT (TEST ONLY — verify before running):
--   "madhukarreddy1237@gmail.com's Project", ref rhldkaiklpxkhvslfrkf
--   Supabase URL: https://rhldkaiklpxkhvslfrkf.supabase.co
-- NEVER run this against the live project ShortSage (ref mtuudpwyuwvcoxafjdqm).
--
-- HOW TO RUN: paste the whole file into the Supabase Dashboard SQL Editor
-- for the TEST project above (Dashboard > SQL Editor > New query > Run).
-- See backend/migrations/README_durable_v1.md for the full steps.
--
-- IDEMPOTENT: every object uses IF NOT EXISTS / OR REPLACE / ON CONFLICT
-- handling, so re-running this file is safe.
--
-- SECURITY: RLS is ENABLED on every table and NO permissive policies are
-- created. Only the service_role key (server-side, never in the browser)
-- can read/write these tables, via the GRANTs below. There is deliberately
-- no policy for `authenticated` / `anon` / `public`.
--
-- GRANT NOTE (learned the hard way — anticheat DDL 2026-11-27): the
-- anticheat DDL created tables + RLS but omitted the GRANTs, and every
-- service_role REST call then 403'd until GRANTs were added. This file
-- grants SELECT/INSERT/UPDATE/DELETE on every table and EXECUTE on every
-- function TO service_role, plus ALTER DEFAULT PRIVILEGES so any future
-- table created in schema public by postgres is granted the same way.
-- Do NOT remove the GRANT section.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.projects (
    id TEXT PRIMARY KEY,
    owner_email TEXT NOT NULL,
    title TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    data JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    owner_email TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    progress JSONB NOT NULL DEFAULT '{}'::jsonb,
    attempts INTEGER NOT NULL DEFAULT 0,
    heartbeat_at TIMESTAMPTZ,
    claimed_by TEXT,
    idempotency_key TEXT UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.publish_jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    owner_email TEXT,
    clip_id TEXT,
    platform TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    scheduled_for TIMESTAMPTZ,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    idempotency_key TEXT UNIQUE,
    attempts INTEGER NOT NULL DEFAULT 0,
    heartbeat_at TIMESTAMPTZ,
    claimed_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.invoices (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    invoice_number TEXT UNIQUE NOT NULL,
    user_email TEXT NOT NULL,
    user_name TEXT,
    transaction_id TEXT,
    plan_slug TEXT,
    plan_name TEXT,
    billing_period TEXT,
    amount NUMERIC NOT NULL,
    currency TEXT NOT NULL,
    start_date DATE,
    expiry_date DATE,
    status TEXT NOT NULL DEFAULT 'paid',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.backups (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    location TEXT NOT NULL,
    size_bytes BIGINT,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'ok',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    verified_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS public.usage_records (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_email TEXT NOT NULL,
    week_start DATE NOT NULL,
    minutes_used NUMERIC NOT NULL DEFAULT 0,
    minutes_reserved NUMERIC NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_email, week_start)
);

-- ---------------------------------------------------------------------------
-- Indexes
-- ---------------------------------------------------------------------------

CREATE INDEX IF NOT EXISTS idx_jobs_status_created ON public.jobs (status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_idempotency_key ON public.jobs (idempotency_key);
CREATE INDEX IF NOT EXISTS idx_publish_jobs_platform_status_scheduled ON public.publish_jobs (platform, status, scheduled_for);
CREATE INDEX IF NOT EXISTS idx_publish_jobs_idempotency_key ON public.publish_jobs (idempotency_key);
CREATE INDEX IF NOT EXISTS idx_invoices_user_created ON public.invoices (user_email, created_at);
CREATE INDEX IF NOT EXISTS idx_usage_records_user_week ON public.usage_records (user_email, week_start);

-- ---------------------------------------------------------------------------
-- Row Level Security — ENABLED on every table, NO permissive policies.
-- Only service_role (via GRANTs below) reaches these tables.
-- ---------------------------------------------------------------------------

ALTER TABLE public.projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.publish_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.backups ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.usage_records ENABLE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------------------
-- GRANTs — service_role only. (See header note: omitting these 403s
-- every service_role REST call even though RLS is "enabled".)
-- ---------------------------------------------------------------------------

GRANT SELECT, INSERT, UPDATE, DELETE ON public.projects TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.jobs TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.publish_jobs TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.invoices TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.backups TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.usage_records TO service_role;

-- Future tables created in schema public by postgres get the same grant.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO service_role;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO service_role;

-- ---------------------------------------------------------------------------
-- RPC functions — called via REST POST /rest/v1/rpc/<name> with the
-- service_role key. Plain SQL/plpgsql; no SECURITY DEFINER needed because
-- the caller IS service_role and the tables grant to service_role.
-- ---------------------------------------------------------------------------

-- Atomically claim the oldest queued job (FIFO). Returns the claimed row,
-- or no rows when the queue is empty. SKIP LOCKED lets concurrent workers
-- each take a different job; attempts counts claims (incl. reclaims).
CREATE OR REPLACE FUNCTION public.claim_job(p_worker TEXT, p_kinds TEXT[] DEFAULT NULL)
RETURNS SETOF public.jobs
LANGUAGE plpgsql
AS $$
DECLARE
    v_row public.jobs;
BEGIN
    SELECT * INTO v_row
    FROM public.jobs
    WHERE status = 'queued'
      AND (p_kinds IS NULL OR kind = ANY (p_kinds))
    ORDER BY created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    UPDATE public.jobs
    SET status = 'running',
        heartbeat_at = now(),
        claimed_by = p_worker,
        attempts = attempts + 1,
        updated_at = now()
    WHERE id = v_row.id
    RETURNING * INTO v_row;

    RETURN NEXT v_row;
END;
$$;

-- Refresh the heartbeat of a running job (liveness proof for the worker).
CREATE OR REPLACE FUNCTION public.heartbeat_job(p_job_id TEXT)
RETURNS void
LANGUAGE sql
AS $$
    UPDATE public.jobs
    SET heartbeat_at = now(),
        updated_at = now()
    WHERE id = p_job_id
      AND status = 'running';
$$;

-- Finish a job: set its terminal (or intermediate) status + progress.
CREATE OR REPLACE FUNCTION public.complete_job(p_job_id TEXT, p_status TEXT, p_progress JSONB DEFAULT '{}'::jsonb)
RETURNS void
LANGUAGE sql
AS $$
    UPDATE public.jobs
    SET status = p_status,
        progress = p_progress,
        updated_at = now()
    WHERE id = p_job_id;
$$;

-- Atomically claim the oldest DUE publish job for one platform.
-- Due = status queued/scheduled AND (no schedule OR scheduled_for <= now()).
-- Callers claim one at a time, which enforces concurrency 1 per platform.
-- Returns the claimed row, or no rows when nothing is due.
CREATE OR REPLACE FUNCTION public.claim_publish_job(p_platform TEXT, p_worker TEXT)
RETURNS SETOF public.publish_jobs
LANGUAGE plpgsql
AS $$
DECLARE
    v_row public.publish_jobs;
BEGIN
    SELECT * INTO v_row
    FROM public.publish_jobs
    WHERE platform = p_platform
      AND status IN ('queued', 'scheduled')
      AND (scheduled_for IS NULL OR scheduled_for <= now())
    ORDER BY created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    UPDATE public.publish_jobs
    SET status = 'running',
        heartbeat_at = now(),
        claimed_by = p_worker,
        attempts = attempts + 1,
        updated_at = now()
    WHERE id = v_row.id
    RETURNING * INTO v_row;

    RETURN NEXT v_row;
END;
$$;

GRANT EXECUTE ON FUNCTION public.claim_job(TEXT, TEXT[]) TO service_role;
GRANT EXECUTE ON FUNCTION public.heartbeat_job(TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION public.complete_job(TEXT, TEXT, JSONB) TO service_role;
GRANT EXECUTE ON FUNCTION public.claim_publish_job(TEXT, TEXT) TO service_role;

-- =============================================================================
-- End of durable_v1_001.sql
-- Verify with: python3 backend/migrations/verify_durable_v1.py
-- (reads TEST keys from ~/workspace/.tmp/anticheat-test/supabase_test.env)
-- =============================================================================
