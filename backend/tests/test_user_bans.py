"""User-ban tests for ShortSage, Part 6 (stdlib only — run with the
backend venv).

Starts a fresh uvicorn on port 8176 with ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, so the
live backend/data/ files are never touched. Supabase keys come from
backend/.env (never blanked in the server env — an empty SUPABASE_*
var would shadow .env). Creates THREE real test users via the Supabase
Admin API (the exact pattern from test_admin_users.py:
admin_create_user / admin_list_all_users / delete_user) and deletes
them afterwards, verifying they are gone.

Covers:
  (a) ban with reason -> login returns 403 carrying the exact banned
      wording, the reason text and the support contact
      (shortsage.app@gmail.com);
      the admin users list shows the user as "banned";
  (b) a banned user calling a normal user API endpoint with a token
      minted before the ban -> 403 with the same reason;
  (c) unban -> login works again and API calls work;
  (d) ban without reason -> 422; ban of an unknown user -> 404;
      unban of a non-banned user -> 404;
  (e) auto-ban: a user driven through temporary blocks (10 failed
      logins = 1 block) auto-bans after the default 3 blocks with
      reason "Repeated violations of the rules (auto-ban after 3
      temporary blocks)"; then the threshold is changed to 2 via the
      admin setting and a fresh user auto-bans after 2 blocks instead
      (reason text carries the 2); invalid thresholds -> 422;
  (f) unauthenticated ban/unban/settings calls -> 401.
  Extra: every admin mutation lands in the temp admin_audit.log;
  live-data guard (live user_bans.json must not exist afterwards,
  live anticheat_settings.json untouched, live notifications.json
  unchanged in shape and valid JSON).

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_user_bans.py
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

load_dotenv(ROOT / ".env", override=True)

PORTS = (8176, 18176, 18177, 18178, 18179)
BASE = ["http://127.0.0.1:8176"]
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
EMAIL_A = f"shortsage-test-bans-{TAG}a@gmail.com"
EMAIL_B = f"shortsage-test-bans-{TAG}b@gmail.com"
EMAIL_C = f"shortsage-test-bans-{TAG}c@gmail.com"
GHOST = f"shortsage-test-bans-{TAG}-ghost@gmail.com"
PW = "Test@" + "".join(secrets.choice("482913576") for _ in range(8))
WRONG_PW = "Wrong@48291357"
REASON_A = "Test ban — repeated spam clips"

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
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:
        return 0, json.dumps({"error": str(e)})


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def reset_rate_limits() -> None:
    status, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    if status != 200:
        print(f"    (rate-limit reset answered {status} — continuing)")


def login(email: str, password: str):
    """POST /api/auth/login after clearing the login rate-limit
    bucket, so one probe never trips the 5-attempt lock."""
    reset_rate_limits()
    return req("POST", "/api/auth/login", {"email": email, "password": password})


def login_token(email: str):
    """A live access token for a user (login must succeed)."""
    status, text = login(email, PW)
    data = body_json(text)
    token = data.get("access_token")
    return status, token, data


def expire_temp_block(tmpdir: Path, email: str) -> bool:
    """Move a temp block's blocked_until into the past (the server
    reads anticheat state from disk on every check), so the next
    scoring round can start a fresh block."""
    state_path = tmpdir / "anticheat_state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    entry = (state.get("identities") or {}).get(f"email:{email}")
    if not entry:
        return False
    entry["blocked_until"] = int(time.time()) - 5
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return True


def drive_one_temp_block(email: str) -> None:
    """10 failed logins = 100 anti-cheat points = 1 fresh temp block.
    The login rate limit (5 attempts) is reset every 5 tries; once
    the block is live the server answers 403 before Supabase, so
    later tries in the batch are harmless no-ops."""
    for i in range(10):
        if i % 5 == 0:
            reset_rate_limits()
        req("POST", "/api/auth/login", {"email": email, "password": WRONG_PW})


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
            if em.startswith("shortsage-test-bans-"):
                sb.delete_user(u["id"])
                print(f"(cleaned up leftover test user {em[:30]}...)")
    except Exception as exc:
        print(f"FAIL: could not list Supabase users for cleanup: {exc}")
        return 1

    live_data = ROOT / "data"
    live_bans = live_data / "user_bans.json"
    live_ac_settings = live_data / "anticheat_settings.json"
    live_notifications = live_data / "notifications.json"
    bans_existed_before = live_bans.exists()
    ac_settings_existed_before = live_ac_settings.exists()

    tmpdir = Path(tempfile.mkdtemp(prefix="user_bans_"))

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
                        a_status, _ = req("GET", "/api/admin/users?limit=1", headers=ADMIN)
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

        # --- setup: create the three test users -----------------------
        print("== setup: create test users ==")
        for email in (EMAIL_A, EMAIL_B, EMAIL_C):
            created = sb.admin_create_user(email, PW, name="User Bans Test")
            created_ids.append(created["id"])
            check(f"created test user {email[:30]}...", bool(created.get("id")),
                  str(created)[:120])
        time.sleep(1)  # let Supabase settle before the login calls

        # --- (f) unauthenticated ban/unban/settings -> 401 ------------
        print("== (f) auth ==")
        status, _ = req("POST", f"/api/admin/users/{EMAIL_A}/ban", {"reason": "x"})
        check("ban with no token -> 401", status == 401, str(status))
        status, _ = req("POST", f"/api/admin/users/{EMAIL_A}/ban", {"reason": "x"},
                        headers={"X-Admin-Token": "wrong-token"})
        check("ban with wrong token -> 401", status == 401, str(status))
        status, _ = req("POST", f"/api/admin/users/{EMAIL_A}/unban")
        check("unban with no token -> 401", status == 401, str(status))
        status, _ = req("GET", "/api/admin/anticheat/settings")
        check("anticheat settings with no token -> 401", status == 401, str(status))

        # --- (a/b/c) manual ban flow for user A -----------------------
        print("== (a/b/c) manual ban/unban for user A ==")
        status, token_a, _ = login_token(EMAIL_A)
        check("login A before ban -> 200 + access token", status == 200 and bool(token_a),
              f"{status} token={'yes' if token_a else 'no'}")
        auth_a = {"Authorization": f"Bearer {token_a}"} if token_a else {}
        status, _ = req("GET", "/api/billing/credits", headers=auth_a)
        check("user API (credits) works before ban", status == 200, str(status))
        status, _ = req("GET", "/api/me/storage", headers=auth_a)
        check("user API (storage) works before ban", status == 200, str(status))

        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/ban", {}, headers=ADMIN)
        check("ban without reason -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/ban", {"reason": "   "}, headers=ADMIN)
        check("ban with blank reason -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("POST", f"/api/admin/users/{GHOST}/ban", {"reason": "x"}, headers=ADMIN)
        check("ban of unknown user -> 404", status == 404, f"{status} {text[:200]}")

        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/ban", {"reason": REASON_A}, headers=ADMIN)
        data = body_json(text)
        check("ban with reason -> 200", status == 200 and data.get("banned") is True,
              f"{status} {text[:200]}")
        check("ban response echoes the reason", data.get("reason") == REASON_A, str(data))
        bans_file = json.loads((tmpdir / "user_bans.json").read_text(encoding="utf-8"))
        entry = bans_file.get(EMAIL_A, {})
        check("ban store holds the entry (reason + banned_by + banned_at)",
              entry.get("reason") == REASON_A and entry.get("banned_by") == ADMIN_EMAIL
              and bool(entry.get("banned_at")), str(entry))

        status, text = req("GET", f"/api/admin/users?limit=100&search={TAG}", headers=ADMIN)
        by_email = {u.get("email"): u for u in body_json(text).get("users", [])}
        check("admin users list shows A as banned",
              by_email.get(EMAIL_A, {}).get("status") == "banned", str(by_email.get(EMAIL_A)))

        expected_sentence = (
            f"Your account has been banned. Reason: {REASON_A}. "
            "Contact customer support for more details."
        )
        status, text = login(EMAIL_A, PW)
        detail = body_json(text).get("detail", "")
        check("banned login -> 403", status == 403, f"{status} {text[:300]}")
        check("banned 403 carries the exact wording + reason",
              expected_sentence in detail, detail)
        check("banned 403 carries the support contact (shortsage.app@gmail.com)",
              "shortsage.app@gmail.com" in detail, detail)

        status, text = req("GET", "/api/billing/credits", headers=auth_a)
        detail = body_json(text).get("detail", "")
        check("banned user API call (credits) -> 403 with same reason",
              status == 403 and REASON_A in detail, f"{status} {text[:300]}")
        status, text = req("GET", "/api/me/storage", headers=auth_a)
        check("banned user API call (storage) -> 403",
              status == 403 and REASON_A in body_json(text).get("detail", ""),
              f"{status} {text[:300]}")

        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/unban", headers=ADMIN)
        check("unban -> 200", status == 200 and body_json(text).get("banned") is False,
              f"{status} {text[:200]}")
        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/unban", headers=ADMIN)
        check("unban of a non-banned user -> 404", status == 404, f"{status} {text[:200]}")
        bans_file = json.loads((tmpdir / "user_bans.json").read_text(encoding="utf-8"))
        check("ban store no longer holds A after unban", EMAIL_A not in bans_file, str(bans_file))

        status, token_a2, _ = login_token(EMAIL_A)
        check("login A works again after unban", status == 200 and bool(token_a2),
              f"{status} token={'yes' if token_a2 else 'no'}")
        auth_a2 = {"Authorization": f"Bearer {token_a2}"} if token_a2 else {}
        status, _ = req("GET", "/api/billing/credits", headers=auth_a2)
        check("user API works again after unban", status == 200, str(status))
        status, text = req("GET", f"/api/admin/users?limit=100&search={TAG}", headers=ADMIN)
        by_email = {u.get("email"): u for u in body_json(text).get("users", [])}
        check("admin users list shows A active again",
              by_email.get(EMAIL_A, {}).get("status") == "active", str(by_email.get(EMAIL_A)))

        # --- (e) auto-ban, default threshold 3 (user B) ---------------
        print("== (e) auto-ban, default threshold 3 (user B) ==")
        status, text = req("GET", "/api/admin/anticheat/settings", headers=ADMIN)
        check("settings default threshold is 3",
              status == 200 and body_json(text).get("auto_ban_after_blocks") == 3,
              f"{status} {text[:200]}")
        status, text = req("GET", "/api/admin/anticheat", headers=ADMIN)
        check("anticheat summary reports threshold 3",
              status == 200 and body_json(text).get("auto_ban_after_blocks") == 3,
              f"{status} {text[:200]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"auto_ban_after_blocks": 0}, headers=ADMIN)
        check("threshold 0 -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"auto_ban_after_blocks": 11}, headers=ADMIN)
        check("threshold 11 -> 422", status == 422, f"{status} {text[:200]}")

        for round_no in (1, 2, 3):
            drive_one_temp_block(EMAIL_B)
            status, text = login(EMAIL_B, PW)
            detail = body_json(text).get("detail", "")
            if round_no < 3:
                check(f"block {round_no}/3: correct login -> 403 temp-blocked, NOT banned",
                      status == 403 and "temporarily blocked" in detail.lower()
                      and "has been banned" not in detail, f"{status} {detail[:200]}")
                check(f"block {round_no}/3: block expired so the next round can score",
                      expire_temp_block(tmpdir, EMAIL_B))
            else:
                check("block 3/3: correct login -> 403 banned",
                      status == 403 and "has been banned" in detail, f"{status} {detail[:300]}")
                check("auto-ban reason names 3 temporary blocks",
                      "Repeated violations of the rules (auto-ban after 3 temporary blocks)" in detail,
                      detail)
                check("auto-ban 403 carries the support contact",
                      "shortsage.app@gmail.com" in detail, detail)
        status, text = req("GET", f"/api/admin/users?limit=100&search={TAG}", headers=ADMIN)
        by_email = {u.get("email"): u for u in body_json(text).get("users", [])}
        check("admin users list shows auto-banned B as banned",
              by_email.get(EMAIL_B, {}).get("status") == "banned", str(by_email.get(EMAIL_B)))
        bans_file = json.loads((tmpdir / "user_bans.json").read_text(encoding="utf-8"))
        check("auto-ban entry is by anticheat:auto-ban",
              bans_file.get(EMAIL_B, {}).get("banned_by") == "anticheat:auto-ban",
              str(bans_file.get(EMAIL_B)))

        # --- (e) threshold change to 2 takes effect (user C) ----------
        print("== (e) threshold 2 takes effect (user C) ==")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"auto_ban_after_blocks": 2}, headers=ADMIN)
        check("set threshold 2 -> 200", status == 200
              and body_json(text).get("auto_ban_after_blocks") == 2, f"{status} {text[:200]}")
        status, text = req("GET", "/api/admin/anticheat/settings", headers=ADMIN)
        check("settings now read back 2", status == 200
              and body_json(text).get("auto_ban_after_blocks") == 2, f"{status} {text[:200]}")
        for round_no in (1, 2):
            drive_one_temp_block(EMAIL_C)
            status, text = login(EMAIL_C, PW)
            detail = body_json(text).get("detail", "")
            if round_no == 1:
                check("threshold 2, block 1/2: temp-blocked, NOT banned",
                      status == 403 and "temporarily blocked" in detail.lower()
                      and "has been banned" not in detail, f"{status} {detail[:200]}")
                check("threshold 2, block 1/2: block expired for round 2",
                      expire_temp_block(tmpdir, EMAIL_C))
            else:
                check("threshold 2, block 2/2: auto-banned",
                      status == 403 and "has been banned" in detail, f"{status} {detail[:300]}")
                check("threshold-2 auto-ban reason names 2 temporary blocks",
                      "Repeated violations of the rules (auto-ban after 2 temporary blocks)" in detail,
                      detail)
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"auto_ban_after_blocks": 3}, headers=ADMIN)
        check("threshold restored to 3", status == 200
              and body_json(text).get("auto_ban_after_blocks") == 3, f"{status} {text[:200]}")

        # --- audit rows -------------------------------------------------
        print("== audit ==")
        audit_path = tmpdir / "admin_audit.log"
        audit_text = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        check("audit log has the manual ban row", '"user_banned"' in audit_text, audit_text[-500:])
        check("audit log has the manual unban row", '"user_unbanned"' in audit_text, audit_text[-500:])
        check("audit log has the threshold-change rows",
              '"anticheat_auto_ban_threshold"' in audit_text, audit_text[-500:])

        # --- live-data guard -------------------------------------------
        print("== live-data guard ==")
        check("live user_bans.json was not created",
              live_bans.exists() == bans_existed_before,
              f"exists={live_bans.exists()} before={bans_existed_before}")
        check("live anticheat_settings.json untouched",
              live_ac_settings.exists() == ac_settings_existed_before,
              f"exists={live_ac_settings.exists()} before={ac_settings_existed_before}")
        live_after = live_notifications.read_text(encoding="utf-8") if live_notifications.exists() else None
        check("live notifications.json has no test-user rows",
              live_after is not None and TAG not in live_after
              and EMAIL_A not in live_after and EMAIL_B not in live_after
              and EMAIL_C not in live_after)
        try:
            json.loads(live_after or "")
            valid_json = True
        except (json.JSONDecodeError, TypeError):
            valid_json = False
        check("live notifications.json is still valid JSON", valid_json)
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
        # Delete the real test users, verifying they are gone.
        try:
            remaining = {u.get("email") for u in sb.admin_list_all_users() if u.get("email")}
            for uid in created_ids:
                sb.delete_user(uid)
            time.sleep(1)
            remaining_after = {u.get("email") for u in sb.admin_list_all_users() if u.get("email")}
            for email in (EMAIL_A, EMAIL_B, EMAIL_C):
                check(f"test user {email[:30]}... deleted",
                      email not in remaining_after, f"still present: {email in remaining_after}")
        except Exception as exc:
            check("test-user cleanup ran", False, str(exc))
        shutil.rmtree(tmpdir, ignore_errors=True)

    print(f"\nUser-ban tests: {CHECKS} checks, {len(FAILURES)} failed")
    if FAILURES:
        print("Failed:")
        for f in FAILURES:
            print(f"  - {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
