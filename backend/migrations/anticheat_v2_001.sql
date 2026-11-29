-- ShortSage anti-cheat v2 — Supabase-backed security store
-- ============================================================
-- Migration: anticheat_v2_001
-- Target project (TEST ONLY): rhldkaiklpxkhvslfrkf
--   ("madhukarreddy1237@gmail.com's Project", ap-south-1 Mumbai)
--   The LIVE project (ShortSage, ref mtuudpwyuwvcoxafjdqm) is NEVER
--   touched by this migration.
--
-- HOW TO RUN: paste this entire file into the Supabase dashboard
-- SQL editor for the test project and press Run. Do NOT run it
-- against any other project. Do NOT run it via psql / direct
-- Postgres from this VM (port 5432 is blocked from here).
--
-- DESIGN NOTES (per the approved anti-cheat v2 spec):
-- * Points go to the ACTOR (IP / device), never the target account.
--   Every row therefore records the actor (IP, device id, account
--   email when verified), the reason, the evidence, the time, and
--   who/what created it ('auto' or an admin id/email).
-- * A wrong password is a progressive LOCK only — never a ban.
--   A permanent ban is admin-only, with a required reason.
-- * All 8 tables are created IF NOT EXISTS, so re-running this file
--   is safe (idempotent). Indexes are created IF NOT EXISTS too.
-- * Row Level Security is ENABLED on all 8 tables and NO permissive
--   policies are created: anon gets nothing. The service_role key
--   bypasses RLS, so only the backend (service_role) reads/writes
--   these tables. If a future client ever needs access, add an
--   explicit, narrow policy then — never a blanket one.
-- * This migration creates the tables ONLY. It migrates NO existing
--   data. The single pre-existing ban (nobody@test.com, auto-banned
--   2026-11-24) is deliberately NOT migrated: the user decided UNBAN
--   on 2026-11-27, it was already executed and audit-logged, and
--   user_bans.json is now empty ({}) — zero bans to move, nothing
--   lost (see migrate_anticheat_v2.py, HELD section).
-- * This file never writes to user_bans.json and never deletes
--   anything.

-- ------------------------------------------------------------------
-- 1. points_events — one row per points award against an actor.
--    Flag at 100 pts; actor block at 150 pts (up to 24 h).
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.points_events (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at       timestamptz NOT NULL DEFAULT now(),
    actor_ip         text,
    actor_device_id  text,
    account_email    text,
    rule             text NOT NULL,
    points           integer NOT NULL,
    evidence         text,
    source           text NOT NULL DEFAULT 'auto'
);

-- ------------------------------------------------------------------
-- 2. login_attempts — every login attempt, success or failure.
--    Drives the progressive lock: 3 fails -> human check,
--    5 fails -> 15-min lock, next -> 1 h, next -> 24 h, never
--    permanent, never a ban.
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.login_attempts (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at            timestamptz NOT NULL DEFAULT now(),
    email                 text NOT NULL,
    ip                    text,
    device_id             text,
    success               boolean NOT NULL,
    failure_reason        text,
    human_check_required  boolean NOT NULL DEFAULT false
);

-- ------------------------------------------------------------------
-- 3. account_locks — one row per email; the progressive-lock state.
--    lock_level: 0 = not locked, 1 = 15 min, 2 = 1 h, 3 = 24 h.
--    locks_in_24h / lock_window_start track escalation within a day.
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.account_locks (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at            timestamptz NOT NULL DEFAULT now(),
    email                 text NOT NULL UNIQUE,
    failures              integer NOT NULL DEFAULT 0,
    locked_until          timestamptz,
    lock_level            integer NOT NULL DEFAULT 0,
    locks_in_24h          integer NOT NULL DEFAULT 0,
    lock_window_start     timestamptz,
    human_check_required  boolean NOT NULL DEFAULT false,
    updated_at            timestamptz NOT NULL DEFAULT now()
);

-- ------------------------------------------------------------------
-- 4. device_blocks — actor (IP / device) blocks, max 24 h.
--    created_by 'auto' for points-driven blocks, admin id otherwise.
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.device_blocks (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at       timestamptz NOT NULL DEFAULT now(),
    actor_ip         text,
    actor_device_id  text,
    reason           text,
    blocked_until    timestamptz NOT NULL,
    created_by       text NOT NULL DEFAULT 'auto'
);

-- ------------------------------------------------------------------
-- 5. flags — review flags raised at 100 points (or by an admin).
--    status: 'open' | 'reviewed' | 'dismissed' (or similar); open
--    by default until an admin resolves it.
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.flags (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at       timestamptz NOT NULL DEFAULT now(),
    actor_ip         text,
    actor_device_id  text,
    account_email    text,
    rule             text,
    reason           text,
    evidence         text,
    status           text NOT NULL DEFAULT 'open',
    created_by       text NOT NULL DEFAULT 'auto',
    resolved_at      timestamptz,
    resolved_by      text
);

-- ------------------------------------------------------------------
-- 6. suspensions — pending-review suspensions; an admin must decide
--    within 24 h (review_due_at = created_at + 24 h at insert time
--    in application code; reminder_sent_at tracks the nudge).
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.suspensions (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at       timestamptz NOT NULL DEFAULT now(),
    email            text NOT NULL,
    reason           text NOT NULL,
    evidence         text,
    status           text NOT NULL DEFAULT 'pending_review',
    created_by       text NOT NULL DEFAULT 'auto',
    review_due_at    timestamptz NOT NULL,
    reminder_sent_at timestamptz,
    decided_at       timestamptz,
    decided_by       text
);

-- ------------------------------------------------------------------
-- 7. bans — permanent bans. Admin-only, reason required.
--    A ban is lifted by setting status = 'lifted' plus lifted_at /
--    lifted_by; the row is kept for audit (never deleted).
--    Unban clears everything in one audited action (application
--    code deletes/closes the related locks, blocks, flags and
--    suspensions and writes a security_audit_log row).
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.bans (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    email      text NOT NULL,
    reason     text NOT NULL,
    banned_by  text NOT NULL,
    status     text NOT NULL DEFAULT 'active',
    lifted_at  timestamptz,
    lifted_by  text
);

-- ------------------------------------------------------------------
-- 8. security_audit_log — append-only audit trail for every
--    security action (ban, unban, lock, block, flag, suspension,
--    key revoke, ...). Rows are never updated or deleted.
-- ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.security_audit_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    actor       text,
    action      text NOT NULL,
    target      text,
    detail      text,
    admin_email text
);

-- ------------------------------------------------------------------
-- Indexes
-- ------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_points_events_actor_ip
    ON public.points_events (actor_ip, created_at);
CREATE INDEX IF NOT EXISTS idx_points_events_actor_device_id
    ON public.points_events (actor_device_id, created_at);
CREATE INDEX IF NOT EXISTS idx_login_attempts_email
    ON public.login_attempts (email, created_at);
CREATE INDEX IF NOT EXISTS idx_device_blocks_blocked_until
    ON public.device_blocks (blocked_until);
CREATE INDEX IF NOT EXISTS idx_flags_status
    ON public.flags (status);
CREATE INDEX IF NOT EXISTS idx_suspensions_status
    ON public.suspensions (status);
CREATE INDEX IF NOT EXISTS idx_bans_email_status
    ON public.bans (email, status);

-- ------------------------------------------------------------------
-- Row Level Security — enabled on all 8 tables, NO policies.
-- The service_role key bypasses RLS, so only the backend (using the
-- service_role key) can read/write these tables. anon gets nothing.
-- Do NOT add a permissive policy here.
-- ------------------------------------------------------------------
ALTER TABLE public.points_events      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.login_attempts     ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.account_locks      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.device_blocks      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.flags              ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.suspensions        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bans               ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.security_audit_log ENABLE ROW LEVEL SECURITY;

-- ------------------------------------------------------------------
-- Table privileges — REQUIRED, added 2026-11-27 after the first run.
-- RLS bypass alone is NOT enough: service_role also needs table-level
-- grants, and tables created in the SQL editor are owned by postgres
-- with no grant to service_role by default. Without these, every
-- REST call fails with 42501 "permission denied for table <name>".
-- Only service_role gets access — anon / authenticated get nothing.
-- ------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON public.points_events      TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.login_attempts     TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.account_locks      TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.device_blocks      TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.flags              TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.suspensions        TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.bans               TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.security_audit_log TO service_role;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO service_role;

-- End of migration anticheat_v2_001.
-- Verify with: python3 backend/migrations/migrate_anticheat_v2.py
