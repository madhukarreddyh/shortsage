# Anti-cheat v2 — database migration

Staging copy only. Never run against the live project. Never deploy,
commit, or push from here.

## What this is

The new Supabase-backed security store for the anti-cheat redesign.
Points go to the **actor** (IP / device), never the target account.
A wrong password is a **progressive lock only** (3 fails → human
check, 5 → 15-min lock, next → 1 h, next → 24 h, never permanent),
never a ban. A permanent ban is **admin-only, with a required reason**.

## Files

| File | Purpose |
| --- | --- |
| `anticheat_v2_001.sql` | The migration. Paste into the dashboard SQL editor. |
| `migrate_anticheat_v2.py` | Prints the run steps, verifies the 8 tables via the REST API, records that nobody@test.com was unbanned (not migrated). |
| `README_anticheat_v2.md` | This file. |

## Step 1 — Run the SQL (dashboard SQL editor)

1. Open the Supabase dashboard for the **TEST project only**:
   - Project: `madhukarreddy1237@gmail.com's Project`
   - Ref: `rhldkaiklpxkhvslfrkf`
   - SQL editor: https://supabase.com/dashboard/project/rhldkaiklpxkhvslfrkf/sql/new
2. **Check the dashboard header shows ref `rhldkaiklpxkhvslfrkf`
   before pressing Run. Never run this against the live project
   (ShortSage, ref `mtuudpwyuwvcoxafjdqm`).**
3. Paste the **entire contents** of `anticheat_v2_001.sql` and press Run.
   It creates 8 tables + 7 indexes and enables RLS on all 8 tables.
   It is idempotent (`IF NOT EXISTS`), so re-running after a partial
   failure is safe. It migrates no data and deletes nothing.
   Direct Postgres from this VM does not work (port 5432 blocked),
   so the dashboard SQL editor is the only route.

What gets created (all in the `public` schema):

- `points_events` — points awarded against an actor (flag at 100 pts, actor block at 150 pts)
- `login_attempts` — every login attempt, success or failure
- `account_locks` — one row per email; progressive-lock state
- `device_blocks` — actor (IP/device) blocks, max 24 h
- `flags` — review flags (`open` by default)
- `suspensions` — pending-review suspensions, 24 h decision window
- `bans` — permanent bans, admin-only, reason required
- `security_audit_log` — append-only audit trail

Row Level Security is enabled on all 8 tables with **no permissive
policies** — anon gets nothing. The `service_role` key bypasses RLS,
so only the backend (service_role) reads/writes these tables.

## Step 2 — Verify

```bash
export SUPABASE_URL="https://rhldkaiklpxkhvslfrkf.supabase.co"
export SUPABASE_SERVICE_ROLE_KEY="<service_role key>"
python3 backend/migrations/migrate_anticheat_v2.py
```

The script prints the run steps, then checks all 8 tables exist via
the Supabase REST API and reports e.g. `RESULT: all 8 tables present`.
Keys come from the environment only — they are never hardcoded.
If the env vars are absent, the script prints what to set and exits
without failing (verification simply skipped).

## nobody@test.com — unbanned by user decision, NOT migrated

The old file store (`user_bans.json`) held exactly **one** ban:

- **Email:** nobody@test.com
- **Banned:** 2026-11-24, auto-ban after 3 temporary blocks
- **Reason recorded:** "auto-ban after 3 temporary blocks"
- **Its only events:** 19 failed ADMIN logins

Under the new rules this is **not** a violation and the ban would not
exist (failed logins = progressive lock only, never a ban). **The user
decided UNBAN on 2026-11-27.** It was already executed
(`POST /api/admin/users/nobody@test.com/unban`, audit-logged), and
`user_bans.json` is now empty (`{}`).

So there is **nothing to migrate: zero bans to move, nothing lost**.
This is not a pending decision. Neither the SQL nor the Python script
touches it — no INSERT into `public.bans`, no write to
`user_bans.json`, no delete. The HELD section in
`migrate_anticheat_v2.py` records the decision; it is not executable
code.
