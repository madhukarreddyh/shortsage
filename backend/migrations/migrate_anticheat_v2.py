#!/usr/bin/env python3
"""ShortSage anti-cheat v2 — migration runner / verifier.

What this script does
---------------------
1. Prints the exact steps to run ``anticheat_v2_001.sql`` in the
   Supabase dashboard SQL editor for the TEST project
   ``rhldkaiklpxkhvslfrkf`` (the old non-live project
   "madhukarreddy1237@gmail.com's Project", ap-south-1 Mumbai).
   It does NOT run the SQL itself and does NOT connect to Postgres
   directly — direct Postgres (port 5432) is blocked from this VM,
   and the parent runs the SQL in the dashboard SQL editor.
2. Verifies afterwards, via the Supabase REST API, that all 8
   tables exist. It reads ``SUPABASE_URL`` and
   ``SUPABASE_SERVICE_ROLE_KEY`` from the environment — keys are
   NEVER hardcoded here. If either variable is absent it prints
   what to set and exits 0 (no failure, no guessing).
3. Documents — but deliberately does NOT execute — the HELD
   migration of the one pre-existing ban (nobody@test.com).
   UPDATE 2026-11-27 ~13:45 IST: the user DECIDED — UNBAN. It was
   already executed via POST /api/admin/users/nobody@test.com/unban,
   audit-logged, and user_bans.json is now empty ({}). Do NOT migrate
   it as a ban. The HELD section below records this decision.

Safety guarantees
-----------------
* Never writes to ``user_bans.json``.
* Never deletes anything (no DELETE / DROP / TRUNCATE anywhere).
* Never touches the LIVE project (ShortSage, ref
  ``mtuudpwyuwvcoxafjdqm``). The test project ref above is the
  only project named here.
* Standard library only (urllib). No third-party dependencies.

Usage
-----
    # 1. Run the SQL in the dashboard (see printed steps), then:
    export SUPABASE_URL="https://rhldkaiklpxkhvslfrkf.supabase.co"
    export SUPABASE_SERVICE_ROLE_KEY="<service_role key>"
    python3 backend/migrations/migrate_anticheat_v2.py
"""

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request

TEST_PROJECT_REF = "rhldkaiklpxkhvslfrkf"
TEST_PROJECT_NAME = "madhukarreddy1237@gmail.com's Project"
LIVE_PROJECT_REF = "mtuudpwyuwvcoxafjdqm"  # NEVER touch this one.

SQL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "anticheat_v2_001.sql")

EXPECTED_TABLES = [
    "points_events",
    "login_attempts",
    "account_locks",
    "device_blocks",
    "flags",
    "suspensions",
    "bans",
    "security_audit_log",
]

# ----------------------------------------------------------------------
# HELD MIGRATION — DOCUMENTED ONLY, NEVER EXECUTED
# ----------------------------------------------------------------------
# The old file-based store (user_bans.json) held exactly ONE ban:
#   email:  nobody@test.com
#   banned: 2026-11-24 (auto-ban after 3 temporary blocks)
#   reason: "auto-ban after 3 temporary blocks"
#   events: its ONLY events are 19 failed ADMIN logins.
# Under the new anti-cheat v2 rules this is NOT a violation and the
# ban would not exist (wrong password = progressive lock only, never
# a ban; permanent ban = admin-only with a required reason).
# DECIDED 2026-11-27 ~13:45 IST: the user chose UNBAN. It was
# already executed via POST /api/admin/users/nobody@test.com/unban,
# audit-logged, and user_bans.json is now empty ({}).
# DO NOT MIGRATE IT AS A BAN. This script does NOTHING with it: no
# INSERT into public.bans, no write to user_bans.json, no delete.
# The SQL file likewise migrates no existing data — tables only.
HELD_BAN = {
    "email": "nobody@test.com",
    "banned_on": "2026-11-24",
    "reason": "auto-ban after 3 temporary blocks",
    "events": "19 failed ADMIN logins (only events on record)",
    "status": "DECIDED 2026-11-27 ~13:45 IST: UNBAN — already executed, "
              "user_bans.json empty. Do NOT migrate as a ban.",
}
# ----------------------------------------------------------------------


def print_steps() -> None:
    print("=" * 70)
    print("ShortSage anti-cheat v2 — migration anticheat_v2_001")
    print("=" * 70)
    print()
    print("STEP 1 — Open the Supabase dashboard SQL editor for the")
    print("         TEST project ONLY:")
    print(f"           Project: {TEST_PROJECT_NAME}")
    print(f"           Ref:     {TEST_PROJECT_REF}")
    print("           URL:     "
          f"https://supabase.com/dashboard/project/{TEST_PROJECT_REF}/sql/new")
    print()
    print("         *** NEVER run this against the LIVE project ***")
    print(f"         *** (ShortSage, ref {LIVE_PROJECT_REF}) ***")
    print("         Before pressing Run, confirm the dashboard header")
    print(f"         shows project ref {TEST_PROJECT_REF}.")
    print()
    print("STEP 2 — Open this file and paste its ENTIRE contents into")
    print("         the SQL editor:")
    print(f"           {SQL_FILE}")
    print("         (8 tables + 7 indexes + RLS enabled on all 8.")
    print("          No data is migrated; nothing is deleted.)")
    print()
    print("STEP 3 — Press Run in the SQL editor. It should report")
    print("         success. The script is idempotent (IF NOT EXISTS),")
    print("         so re-running it after a partial failure is safe.")
    print()
    print("STEP 4 — Verify the tables exist by running this script")
    print("         with the test project's service_role credentials:")
    print('           export SUPABASE_URL="https://'
          f'{TEST_PROJECT_REF}.supabase.co"')
    print('           export SUPABASE_SERVICE_ROLE_KEY="<service_role key>"')
    print("           python3 backend/migrations/migrate_anticheat_v2.py")
    print()
    print("STEP 5 — nobody@test.com: NOT migrated. The user decided")
    print("         UNBAN on 2026-11-27; it was already executed and")
    print("         audit-logged, and user_bans.json is now empty ({}).")
    print("         Zero bans to move, nothing lost. See below.")
    print()


def print_held_ban() -> None:
    print("-" * 70)
    print("nobody@test.com — unbanned by the user's decision, NOT migrated")
    print("-" * 70)
    print(f"  email:    {HELD_BAN['email']}")
    print(f"  banned:   {HELD_BAN['banned_on']}")
    print(f"  reason:   {HELD_BAN['reason']}")
    print(f"  events:   {HELD_BAN['events']}")
    print(f"  status:   {HELD_BAN['status']}")
    print()
    print("  The old file store (user_bans.json) is now empty ({}):")
    print("  zero bans to move, nothing lost. This script never reads")
    print("  user_bans.json at all, so an empty bans file changes")
    print("  nothing — there is simply nothing to move. Under the new")
    print("  rules this ban would never have existed (failed logins =")
    print("  progressive lock only, never a ban). It is therefore NOT")
    print("  inserted into public.bans, NOT written to user_bans.json,")
    print("  and NOT kept as a pending decision.")
    print("-" * 70)
    print()


def _check_table(url: str, key: str, table: str) -> tuple:
    """Check one table via REST. Returns (status, detail).

    status is one of "present", "missing", "auth-error", "unreachable".
    Transport glitches from the egress proxy (IncompleteRead on the
    chunked body, RemoteDisconnected, URLError, timeouts) are retried
    up to 3 times with backoff and NEVER raise a traceback — they
    come back as "unreachable" with a plain message. A 200 status
    whose body is truncated by the proxy still counts as present:
    urlopen only returns a response object after a 2xx status, and a
    missing table answers 404/PGRST205, never 200.
    """
    req = urllib.request.Request(
        f"{url.rstrip('/')}/rest/v1/{table}?select=id&limit=0",
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
        },
        method="GET",
    )
    last_exc = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                try:
                    resp.read()
                except http.client.IncompleteRead:
                    # 200 already received; the proxy truncated the
                    # (empty) body. The table exists.
                    pass
                return ("present", None)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return ("auth-error", exc.code)
            # 404 / PGRST205 = table (or schema) not found.
            return ("missing", exc.code)
        except (http.client.HTTPException, urllib.error.URLError,
                TimeoutError, ConnectionError) as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(2 * attempt)
                continue
            return ("unreachable", str(exc)[:160])
    return ("unreachable", str(last_exc)[:160] if last_exc else "unknown")


def verify_tables() -> int:
    """Check the 8 tables exist via the Supabase REST API.

    Returns 0 when all 8 exist, 1 when any are missing or the check
    could not run. Missing env vars are NOT a failure: print what
    to set and return 0 so a dashboard-only run is not marked red.
    No exception from this function ever escapes as a traceback.
    """
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()

    if not url or not key:
        print("Verification skipped: credentials not set in environment.")
        print("To verify, set both and re-run this script:")
        print(f'  export SUPABASE_URL="https://{TEST_PROJECT_REF}.supabase.co"')
        print('  export SUPABASE_SERVICE_ROLE_KEY="<service_role key>"')
        print("(No keys are hardcoded anywhere in this script.)")
        return 0

    if TEST_PROJECT_REF not in url:
        print(f"ERROR: SUPABASE_URL does not point at the test project "
              f"({TEST_PROJECT_REF}). Refusing to verify against "
              "another project.")
        return 1

    print("Verifying the 8 tables via the Supabase REST API ...")
    missing = []
    present = []
    unreachable = []
    for table in EXPECTED_TABLES:
        # A GET on the table endpoint with limit=0 returns 200
        # when the table exists and 404/PGRST205 when it does not,
        # without returning any rows.
        status, detail = _check_table(url, key, table)
        if status == "present":
            present.append(table)
            print(f"  OK      {table}")
        elif status == "missing":
            missing.append(table)
            print(f"  MISSING {table} (HTTP {detail})")
        elif status == "auth-error":
            print(f"  ERROR   {table}: HTTP {detail} — the "
                  "service_role key was rejected. Check "
                  "SUPABASE_SERVICE_ROLE_KEY and re-run. If the key "
                  "is right, the GRANTs in anticheat_v2_001.sql "
                  "were not run (HTTP 403 = permission denied, "
                  "not a missing table).")
            return 1
        else:
            unreachable.append(table)
            print(f"  ERROR   {table}: could not reach Supabase: {detail}")
            print("  (Network error — re-run after the dashboard step; "
                  "the tables may still be fine.)")
            return 1

    print()
    if missing:
        print(f"RESULT: {len(present)}/8 tables present. Missing: "
              f"{', '.join(missing)}")
        print("Re-run the SQL in the dashboard SQL editor, then "
              "re-run this script.")
        return 1

    print("RESULT: all 8 tables present. Migration verified.")
    return 0


def main() -> int:
    print_steps()
    print_held_ban()
    return verify_tables()


if __name__ == "__main__":
    sys.exit(main())
