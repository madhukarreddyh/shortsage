# Durable system v1 — migration README (worker W1, Foundation)

## What this is

The first step of the durable-system build (user order 2026-11-27 ~19:26 IST):
move the state that today dies with a backend restart into Postgres, in the
**TEST** Supabase project only. Full inventory of what moves, what stays in
memory, and what stays file-backed: `docs/durable-inventory.md`.

## Files

| File | What it is |
|---|---|
| `backend/migrations/durable_v1_001.sql` | The DDL — run this in the dashboard SQL editor |
| `backend/migrations/verify_durable_v1.py` | Checks every table + RPC exists and is readable via REST |
| `backend/migrations/README_durable_v1.md` | This file |

## Target project — VERIFY FIRST

- **TEST project: "madhukarreddy1237@gmail.com's Project", ref `rhldkaiklpxkhvslfrkf`**
  — https://rhldkaiklpxkhvslfrkf.supabase.co
- **NEVER the live project ShortSage (ref `mtuudpwyuwvcoxafjdqm`).**

Before running anything, confirm the dashboard you are looking at shows the
TEST ref `rhldkaiklpxkhvslfrkf` in the project settings / URL. If it shows
`mtuudpwyuwvcoxafjdqm`, STOP — you are in the live project.

## How to run the SQL

W1 (Foundation) has **no browser**, so this step is done by the coordinator /
parent agent:

1. Open the Supabase Dashboard for the **TEST** project (`rhldkaiklpxkhvslfrkf`).
2. Left menu → **SQL Editor** → **New query**.
3. Paste the entire contents of `backend/migrations/durable_v1_001.sql`.
4. Press **Run**. It should succeed with no errors.
5. Re-run it once more to prove idempotency — it must succeed again with no
   errors (every object is `IF NOT EXISTS` / `OR REPLACE`).

No direct Postgres (port 5432 is blocked in this VM) — dashboard SQL editor
only. Nothing is committed, pushed, or deployed by this migration.

## What it creates

Tables (all in schema `public`, all with RLS enabled and **no** permissive
policies):

| Table | Purpose |
|---|---|
| `projects` | Project records (replaces in-memory `PROJECTS` dict) |
| `jobs` | Processing jobs + progress (replaces `queue.py` FIFO + `progress.py` `JOBS`/`jobs.json`) |
| `publish_jobs` | Scheduled/immediate publishes, one-at-a-time per platform (replaces `publish_jobs.json`) |
| `invoices` | One invoice per successful payment (new — no invoice store existed) |
| `backups` | Weekly-automatic-backup history + integrity record (new) |
| `usage_records` | Weekly minutes used/reserved per user, `UNIQUE(user_email, week_start)` |

Indexes: `jobs(status, created_at)`, `jobs(idempotency_key)`,
`publish_jobs(platform, status, scheduled_for)`,
`publish_jobs(idempotency_key)`, `invoices(user_email, created_at)`,
`usage_records(user_email, week_start)`.

RPC functions (called via `POST /rest/v1/rpc/<name>` with the service_role key):

| Function | Behaviour |
|---|---|
| `claim_job(p_worker, p_kinds DEFAULT NULL)` | Atomically claims the oldest `queued` job (FIFO, `SELECT … FOR UPDATE SKIP LOCKED`), sets `running` + heartbeat + `claimed_by`, `attempts+1`; returns the row or nothing |
| `heartbeat_job(p_job_id)` | `heartbeat_at = now()` for a running job |
| `complete_job(p_job_id, p_status, p_progress DEFAULT '{}')` | Sets status + progress + `updated_at` |
| `claim_publish_job(p_platform, p_worker)` | Claims the oldest due job for one platform (`queued`/`scheduled` and due); callers claim one at a time → concurrency 1 per platform |

It does **NOT** create ban tables — the anticheat worker's `bans` /
`suspensions` tables already exist in the TEST project and the ban-cache
worker reads those.

## The GRANT note — do not skip this section

The anticheat DDL (2026-11-27) created tables + RLS but **omitted the
GRANTs**, and every service_role REST call then 403'd until GRANTs were
added. This DDL includes, for every table and function:

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON <table> TO service_role;
GRANT EXECUTE ON FUNCTION <fn>(...) TO service_role;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO service_role;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO service_role;
```

RLS is enabled on every table with **no policies at all**, so only
`service_role` (server-side key, never in the browser) can reach these
tables. If a REST call returns `42501` / permission denied after running
the DDL, the GRANTs are the first thing to check.

## How to run the verify script

From the staging repo root (or anywhere — it takes no arguments):

```bash
python3 backend/migrations/verify_durable_v1.py
```

- Reads TEST keys at runtime from
  `~/workspace/.tmp/anticheat-test/supabase_test.env` (0600). Never prints
  or logs them. Refuses to run if that file points at any project other
  than the TEST ref `rhldkaiklpxkhvslfrkf`.
- Stdlib + `urllib` only. Retries transient proxy glitches
  (`IncompleteRead` / connection closed) up to 3 times.
- Per table/RPC it prints `PRESENT` / `MISSING` / `FAIL` / `ERROR`:
  - `MISSING` = `PGRST205` (table) / `PGRST202` (function) — DDL not run yet.
  - `FAIL` with permission denied (`42501`) is reported as a failure,
    never as present.
- Exit `0` only if everything is present and readable.
- **Before the DDL is run, the expected result is `BLOCKED-ON-DDL`**
  (exit 1) — that is the correct pre-migration state, not a bug.
