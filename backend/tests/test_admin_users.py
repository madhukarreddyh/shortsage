"""Admin users dashboard tests for ShortSage (stdlib only —
run with the backend venv).

Starts a fresh uvicorn on port 8172 with ADMIN_TOKEN=test123 and ALL
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, so the
live backend/data/ files are never touched. Supabase keys come from
backend/.env — unless TEST-project vars are exported in the
environment (regression runner), which win over .env
(load_dotenv override=False). Creates TWO real test users via the Supabase
Admin API (the exact pattern from test_supabase_auth_live.py:
admin_create_user / admin_list_all_users / delete_user) and deletes
them afterwards, verifying they are gone.

Covers:
  (a) endpoint returns the real users with all fields present and
      correctly typed (email, plan, plan_name, status,
      storage_used_bytes, storage_used, credits_balance, joined_at);
  (b) pagination works (limit/offset slices, total consistent across
      pages, pages disjoint);
  (c) search filters by email server-side;
  (d) stat counts are consistent with the user list (total = vip +
      free + banned + blocked; vip = exactly the paid-plan users;
      banned/blocked/free match the listed users' statuses — the TEST
      project is shared, so earlier suites' suspensions/locks are a
      baseline, not assumed zero);
  (e) every returned email exists in Supabase — no invented users;
  (f) unauthenticated request -> 401 (and a wrong token -> 401).
  Extra: a real temp suspension flips one user to "blocked", a real
  temp ban flips another to "banned" (stats follow); lifting both
  through the API flips them back to "active". (Redesign 2026-11-27:
  the dashboard reads status only from Supabase, so the old
  anticheat_state.json / user_bans.json file seeds no longer work.)
  A seeded temp subscriptions.json proves the plan join (one test
  user on Creator -> vip = 1, minutes_total 150).

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_admin_users.py
"""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=False)

PORTS = (8172, 18172, 18173, 18174, 18175)
BASE = ["http://127.0.0.1:8172"]
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): populated by admin_login() once the
# server is up — the session cookie is sent as a Cookie header, never
# as X-Admin-Token (that header path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password. The server
    writes it to SHORTSAGE_ADMIN_DATA_DIR on first start."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN.
    The token is never in the login body — it arrives only as
    Set-Cookie. Returns True on 200."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE[0] + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False

TAG = secrets.token_hex(4)
EMAIL_A = f"shortsage-test-users-{TAG}a@gmail.com"
EMAIL_B = f"shortsage-test-users-{TAG}b@gmail.com"
PW = "Test@" + "".join(secrets.choice("482913576") for _ in range(8))

# Every data-dir override the backend honours -> the temp dir, so no
# suite write can ever land in the live backend/data/.
_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_UPLOADS_DIR",
]

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def list_users_admin(limit: int = 100, offset: int = 0, search: str | None = None):
    path = f"/api/admin/users?limit={limit}&offset={offset}"
    if search:
        path += f"&search={urllib.request.quote(search)}"
    status, text = req("GET", path, headers=ADMIN)
    return status, body_json(text)


def main() -> int:
    from app import supabase_auth as sb

    if not sb.service_configured():
        print("FAIL: Supabase service key not configured (backend/.env).")
        return 1

    # Cleanup: delete any leftover test users from earlier runs.
    created_ids: list[str] = []
    try:
        for u in sb.admin_list_all_users():
            em = (u.get("email") or "")
            if em.startswith("shortsage-test-users-"):
                sb.delete_user(u["id"])
                print(f"(cleaned up leftover test user {em[:30]}...)")
    except Exception as exc:
        print(f"FAIL: could not list Supabase users for cleanup: {exc}")
        return 1

    live_notifications = ROOT / "data" / "notifications.json"

    tmpdir = Path(tempfile.mkdtemp(prefix="admin_users_"))

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")

    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # Never let an empty SUPABASE_* var shadow backend/.env in the
    # server process (load_dotenv never overrides existing env vars).
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        if not env.get(var):
            env.pop(var, None)
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        for port in PORTS:
            BASE[0] = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=ROOT, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True,
            )
            ok = False
            for _ in range(60):
                if proc.poll() is not None:
                    break  # died on bind (port busy) — try the next port
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200:
                        if not admin_login():
                            break  # not our server (or no credential) — try the next port
                        a_status, _ = list_users_admin(limit=1)
                        if a_status == 200:
                            ok = True
                            break
                except Exception:
                    pass
                time.sleep(0.5)
            if ok:
                print(f"(test server on :{port}, temp data dir {tmpdir})")
                break
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
            proc = None
        if proc is None:
            print("FAIL: could not start our own test server (all ports busy)")
            return 1

        # --- create the two test users via the Admin API -------------
        print("== setup: create test users ==")
        for email in (EMAIL_A, EMAIL_B):
            created = sb.admin_create_user(email, PW, name="Admin Users Test")
            created_ids.append(created["id"])
            check(f"created test user {email[:30]}...", bool(created.get("id")),
                  str(created)[:120])
        time.sleep(1)  # let Supabase settle before the list calls

        # --- (a) all fields present and correctly typed -------------
        print("== (a) fields ==")
        status, data = list_users_admin(limit=100)
        check("GET /api/admin/users 200", status == 200, f"{status} {str(data)[:200]}")
        users = data.get("users", [])
        by_email = {u.get("email"): u for u in users if isinstance(u, dict)}
        check("both test users listed", EMAIL_A in by_email and EMAIL_B in by_email,
              f"listed={[u.get('email') for u in users]}")
        required = {
            "email": str, "plan": str, "plan_name": str, "status": str,
            "storage_used_bytes": int, "storage_used": str,
            "credits_balance": dict, "joined_at": (str, type(None)),
        }
        fields_ok = True
        for email in (EMAIL_A, EMAIL_B):
            row = by_email.get(email, {})
            for field, typ in required.items():
                if field not in row or not isinstance(row[field], typ):
                    fields_ok = False
                    print(f"    bad field {email[:30]}... {field}: {row.get(field)!r}")
            bal = row.get("credits_balance") or {}
            if not isinstance(bal.get("minutes_remaining"), (int, float)) \
                    or not isinstance(bal.get("clips_remaining"), int):
                fields_ok = False
                print(f"    bad credits_balance for {email[:30]}...: {bal!r}")
            if row.get("status") not in ("active", "blocked", "banned"):
                fields_ok = False
        check("all six fields present + correctly typed for both test users", fields_ok)
        check("both test users are Free by default (no local record)",
              by_email.get(EMAIL_A, {}).get("plan") == "starter"
              and by_email.get(EMAIL_B, {}).get("plan") == "starter",
              str({e: by_email.get(e, {}).get("plan") for e in (EMAIL_A, EMAIL_B)}))
        check("joined_at is an ISO date for both test users",
              bool(by_email.get(EMAIL_A, {}).get("joined_at"))
              and bool(by_email.get(EMAIL_B, {}).get("joined_at")),
              str({e: by_email.get(e, {}).get("joined_at") for e in (EMAIL_A, EMAIL_B)}))
        check("storage is 0 bytes for users with no projects",
              by_email.get(EMAIL_A, {}).get("storage_used_bytes") == 0
              and by_email.get(EMAIL_B, {}).get("storage_used_bytes") == 0)
        check("Free credits balance is 30 min / 10 clips",
              by_email.get(EMAIL_A, {}).get("credits_balance", {}).get("minutes_remaining") == 30
              and by_email.get(EMAIL_A, {}).get("credits_balance", {}).get("clips_remaining") == 10,
              str(by_email.get(EMAIL_A, {}).get("credits_balance")))

        # --- (d) stats consistency (unseeded state) ------------------
        print("== (d) stats ==")
        stats = data.get("stats", {})
        total = data.get("total")
        check("stats.total equals the listed total", stats.get("total") == total,
              f"stats={stats} total={total}")
        check("total = vip + free + banned + blocked",
              stats.get("total") == stats.get("vip", -1) + stats.get("free", -1)
              + stats.get("banned", -1) + stats.get("blocked", -1), str(stats))
        paid_in_list = sum(1 for u in users if u.get("plan") in ("creator", "studio-pro", "enterprise"))
        check("vip = exactly the paid-plan users", stats.get("vip") == paid_in_list,
              f"vip={stats.get('vip')} paid_in_list={paid_in_list}")
        # The TEST project is shared: earlier suites (B-runs) leave
        # real suspensions/locks behind (anticheat-test-401 suspended,
        # anticheat-test-202 account-locked). Assert list-vs-stats
        # agreement instead of assuming a pristine project, and
        # capture the baseline for the flip checks below.
        base_banned = stats.get("banned", 0)
        base_blocked = stats.get("blocked", 0)
        check("banned matches the users listed as banned",
              stats.get("banned") == sum(1 for u in users if u.get("status") == "banned"),
              str(stats))
        check("blocked matches the users listed as blocked",
              stats.get("blocked") == sum(1 for u in users if u.get("status") == "blocked"),
              str(stats))
        check("free = active Free-plan users",
              stats.get("free") == sum(1 for u in users if u.get("plan") == "starter" and u.get("status") == "active"),
              str(stats))

        # --- (b) pagination ------------------------------------------
        print("== (b) pagination ==")
        status1, page1 = list_users_admin(limit=1, offset=0)
        status2, page2 = list_users_admin(limit=1, offset=1)
        status3, page3 = list_users_admin(limit=1, offset=2)
        check("pages return 200", status1 == 200 and status2 == 200 and status3 == 200,
              f"{status1} {status2} {status3}")
        e1 = [u.get("email") for u in page1.get("users", [])]
        e2 = [u.get("email") for u in page2.get("users", [])]
        e3 = [u.get("email") for u in page3.get("users", [])]
        check("limit=1 returns exactly one row per page",
              len(e1) == 1 and len(e2) == 1 and len(e3) == 1, f"{e1} {e2} {e3}")
        check("pages are disjoint", not (set(e1) & set(e2) or set(e1) & set(e3) or set(e2) & set(e3)),
              f"{e1} {e2} {e3}")
        check("total consistent across pages",
              page1.get("total") == page2.get("total") == page3.get("total") == total,
              f"{page1.get('total')} {page2.get('total')} {page3.get('total')} vs {total}")
        check("offset beyond the end returns an empty page",
              list_users_admin(limit=10, offset=total + 50)[1].get("users") == [],
              str(list_users_admin(limit=10, offset=total + 50)[1])[:120])

        # --- (c) search filters server-side --------------------------
        print("== (c) search ==")
        status, found = list_users_admin(limit=100, search=TAG)
        check("search by the shared tag returns exactly the 2 test users",
              status == 200 and found.get("total") == 2
              and {u.get("email") for u in found.get("users", [])} == {EMAIL_A, EMAIL_B},
              f"{status} total={found.get('total')} users={[u.get('email') for u in found.get('users', [])]}")
        status, found_one = list_users_admin(limit=100, search=EMAIL_A)
        check("search by full email returns exactly that user",
              status == 200 and found_one.get("total") == 1
              and found_one.get("users", [{}])[0].get("email") == EMAIL_A,
              f"{status} {str(found_one)[:200]}")
        status, found_none = list_users_admin(limit=100, search="no-such-user-xyz-123")
        check("search with no match returns total 0 + empty list",
              status == 200 and found_none.get("total") == 0 and found_none.get("users") == [],
              f"{status} {str(found_none)[:200]}")
        check("search is case-insensitive", list_users_admin(limit=100, search=TAG.upper())[1].get("total") == 2)

        # --- (e) no invented users -----------------------------------
        print("== (e) no invented users ==")
        live_emails = {u.get("email", "").strip().lower()
                       for u in sb.admin_list_all_users() if u.get("email")}
        check("every returned email exists in Supabase",
              all((u.get("email") or "").strip().lower() in live_emails for u in users),
              f"returned={[u.get('email') for u in users]} live={sorted(live_emails)}")

        # --- (f) unauthenticated -> 401 -------------------------------
        print("== (f) auth ==")
        status, _ = req("GET", "/api/admin/users")
        check("no token -> 401", status == 401, str(status))
        status, _ = req("GET", "/api/admin/users", headers={"X-Admin-Token": "wrong-token"})
        check("wrong token -> 401", status == 401, str(status))

        # --- plan join: seed a Creator subscription for EMAIL_B ------
        print("== plan join (seeded Creator subscription) ==")
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (tmpdir / "subscriptions.json").write_text(json.dumps({
            "users": {EMAIL_B: {
                "plan_slug": "creator", "status": "active", "billing": "monthly",
                "period_start": now_iso, "period_end": now_iso,
                "gateway": None, "gateway_ref": None, "updated_at": now_iso,
                "history": [],
            }},
        }, indent=2), encoding="utf-8")
        status, data2 = list_users_admin(limit=100, search=TAG)
        by_email2 = {u.get("email"): u for u in data2.get("users", [])}
        check("seeded Creator plan shows on the user row",
              by_email2.get(EMAIL_B, {}).get("plan") == "creator"
              and by_email2.get(EMAIL_B, {}).get("plan_name") == "Creator",
              str(by_email2.get(EMAIL_B)))
        check("Creator credits balance is 150 min / 50 clips",
              by_email2.get(EMAIL_B, {}).get("credits_balance", {}).get("minutes_remaining") == 150
              and by_email2.get(EMAIL_B, {}).get("credits_balance", {}).get("clips_remaining") == 50,
              str(by_email2.get(EMAIL_B, {}).get("credits_balance")))
        check("stats.vip becomes 1 after the Creator seed",
              data2.get("stats", {}).get("vip") == 1, str(data2.get("stats")))

        # --- status flips: real suspension + real ban ------------------
        # Redesign 2026-11-27: the dashboard reads status ONLY from
        # Supabase (bans / suspensions / login locks). The old suite
        # seeded anticheat_state.json / user_bans.json files, which the
        # redesigned code never reads — so the seeds must be real rows
        # made through the admin API (TEST project, this server).
        print("== status flips (temp suspension + temp ban) ==")
        s_susp, t_susp = req("POST", "/api/admin/anticheat/suspend",
                             {"email": EMAIL_A, "reason": "test suspension"},
                             headers=ADMIN)
        susp_id = body_json(t_susp).get("suspension", {}).get("id")
        check("suspend call records a suspension",
              s_susp == 200 and isinstance(susp_id, int),
              f"{s_susp} {t_susp[:200]}")
        s_ban, t_ban = req("POST", f"/api/admin/users/{EMAIL_B}/ban",
                           {"reason": "test ban"}, headers=ADMIN)
        check("ban call records a ban",
              s_ban == 200, f"{s_ban} {t_ban[:200]}")
        status, data3 = list_users_admin(limit=100, search=TAG)
        by_email3 = {u.get("email"): u for u in data3.get("users", [])}
        check("anticheat-blocked user reads status blocked",
              by_email3.get(EMAIL_A, {}).get("status") == "blocked",
              str(by_email3.get(EMAIL_A)))
        check("banned user reads status banned",
              by_email3.get(EMAIL_B, {}).get("status") == "banned",
              str(by_email3.get(EMAIL_B)))
        check("stats follow the flips (banned +1, blocked +1)",
              data3.get("stats", {}).get("banned") == base_banned + 1
              and data3.get("stats", {}).get("blocked") == base_blocked + 1, str(data3.get("stats")))
        check("stats identity still holds with flips",
              data3.get("stats", {}).get("total") == data3.get("stats", {}).get("vip", -1)
              + data3.get("stats", {}).get("free", -1)
              + data3.get("stats", {}).get("banned", -1)
              + data3.get("stats", {}).get("blocked", -1), str(data3.get("stats")))
        # Lift both through the API — both must read active again.
        s_uns, t_uns = req("POST", "/api/admin/anticheat/unsuspend",
                           {"suspension_id": susp_id, "decision": "lift"},
                           headers=ADMIN)
        check("unsuspend call lifts the suspension",
              s_uns == 200, f"{s_uns} {t_uns[:200]}")
        s_unb, t_unb = req("POST", f"/api/admin/users/{EMAIL_B}/unban",
                           headers=ADMIN)
        check("unban call lifts the ban",
              s_unb == 200, f"{s_unb} {t_unb[:200]}")
        status, data4 = list_users_admin(limit=100, search=TAG)
        by_email4 = {u.get("email"): u for u in data4.get("users", [])}
        check("removing the seeds flips both users back to active",
              by_email4.get(EMAIL_A, {}).get("status") == "active"
              and by_email4.get(EMAIL_B, {}).get("status") == "active",
              str({e: by_email4.get(e, {}).get("status") for e in (EMAIL_A, EMAIL_B)}))

        # --- live-data guard: no test rows in live notifications -----
        print("== live-data guard ==")
        live_after = live_notifications.read_text(encoding="utf-8") if live_notifications.exists() else None
        check("live notifications.json has no test-user rows",
              live_after is not None and TAG not in live_after
              and EMAIL_A not in live_after and EMAIL_B not in live_after)
        try:
            json.loads(live_after or "")
            valid_json = True
        except (json.JSONDecodeError, TypeError):
            valid_json = False
        check("live notifications.json is still valid JSON", valid_json)
        # (No hash-equality check: the live server itself may write a
        # notification mid-run. What matters is this suite wrote no
        # test rows into it — checked above.)
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            log_f.close()
        except Exception:
            pass
        shutil.rmtree(tmpdir, ignore_errors=True)
        # Delete the test users and verify they are gone.
        for uid in created_ids:
            try:
                sb.delete_user(uid)
            except Exception as exc:
                print(f"(cleanup warning: could not delete test user {uid}: {exc})")
        try:
            remaining = {u.get("email", "") for u in sb.admin_list_all_users()}
            check("test users deleted afterwards (gone from Supabase)",
                  EMAIL_A not in remaining and EMAIL_B not in remaining,
                  f"remaining test users: {[e for e in remaining if e.startswith('shortsage-test-users-')]}")
        except Exception as exc:
            check("test users deleted afterwards (gone from Supabase)", False, str(exc))

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
