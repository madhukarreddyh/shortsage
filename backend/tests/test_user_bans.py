"""User-ban tests for ShortSage — rewritten 2026-11-28 for the ANTI-CHEAT
REDESIGN (user order 2026-11-27). Stdlib only — run with the backend venv.

Starts a fresh uvicorn on port 8176 with ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, so the
live backend/data/ files are never touched. Supabase keys come from the
TEST project env exported by the runner (never blanked in the server
env — an empty SUPABASE_* var would shadow it). Creates THREE real
test users via the Supabase Admin API (the exact pattern from
test_admin_users.py: admin_create_user / admin_list_all_users /
delete_user) and deletes them afterwards, verifying they are gone.

The REDESIGN rules this suite proves (old-system expectations were
removed, never re-added):
  (a) manual ban only — admin bans with a reason; the ban is
      ADMIN-ONLY, never automatic. Ban without/blank reason -> 422;
      ban of an unknown user -> 404; unban of a non-banned user -> 404.
  (b) a banned account is NEVER revealed to a stranger: login with
      the CORRECT password answers the same generic 400 as a wrong
      password ("Incorrect email or password."), with no ban wording,
      no reason and no support contact in either response.
  (c) a banned user's OLD token on protected routes -> 403 with the
      fixed message + support contact, never the reason; on
      allow-banned routes (export / deletion / invoices) -> 200.
  (d) unban clears everything: login + API work again, no ACTIVE ban
      row remains, admin users list shows the user active.
  (e) NO auto-ban: driving a user through repeated failed logins
      (the old "3 temp blocks" path) NEVER bans them — the account
      locks progressively (15 min after 5 fails), shows "blocked"
      (locked, not banned) in the admin list, gains no ban row and no
      "anticheat:auto-ban" audit entry; an admin unlock clears the
      lock and login works again, and the list shows "active" again.
      The `auto_ban_after_blocks` setting no longer exists:
      settings expose flag_points / block_points / block_hours /
      ban_limit (default 2, min 2, max 10, changes need confirm=true).
  (f) unauthenticated ban/unban/settings calls -> 401.
  (g) publish endpoints honour the ban — with a REAL token and a
      REAL rendered clip: unbanned publish/schedule pass the ban gate
      (501, no platform connected); banned publish/schedule/creator-
      info/clip-jobs/job-poll/job-list all -> 403 with the fixed ban
      message; after unban the gate opens again and the seeded job
      reads fine.
  Extra: every admin mutation lands in the temp admin_audit.log;
  live-data guard (live user_bans.json must not exist afterwards,
  live anticheat_settings.json untouched, live notifications.json
  unchanged in shape and valid JSON).

Run (TEST env):  export TEST_ENV_SUITES="test_user_bans" ... or
  set -a; source ~/workspace/.tmp/anticheat-test/supabase_test.env; set +a
  export SUPABASE_SERVICE_KEY="$SUPABASE_SERVICE_ROLE_KEY"
  backend/.venv/bin/python backend/tests/test_user_bans.py

HARNESS RULE: stop the :8001 TEST harness server before running
this suite, and restart it afterwards for the B-suites (run_batch.sh
enforces this: it kills :8001 before test_user_bans and restarts it
after). Both servers share the TEST jobs table, and :8001's queue
worker claims ANY queued job — it stole this suite's upload job on
2026-11-28 (claimed_by htch-runtime:10534) and again on 2026-11-29
(htch-runtime:22012, job done in <2s with zero work: the worker had
no progress record, so the handler returned early and the row was
closed 'done'). The product code now handles cross-instance jobs
(progress.hydrate_job_from_db on claim; get_job() reads the jobs
table when the cache is non-terminal), so a steal is no longer
fatal to progress — but the harness rule STAYS: the suite's uploaded
file lives only in its temp dir, and a foreign worker can never
validate it (relative storage key under a per-server root).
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

PORTS = (8176, 18176, 18177, 18178, 18179)
BASE = ["http://127.0.0.1:8176"]
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): populated by admin_login() once the
# server is up — the session cookie is sent as a Cookie header, never
# as X-Admin-Token (that header path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"
VIDEO = "/home/hatch/workspace/.tmp/test_en_applause.mp4"
GENERIC_LOGIN_ERROR = "Incorrect email or password."
LOCKED_MESSAGE = "Too many attempts. Try again later or reset your password."
BAN_MESSAGE = "Your account is banned."
SUPPORT_EMAIL = "shortsage.app@gmail.com"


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
# TEST-NET actor IP for the failed-login drive: keeps the drive's
# points off 127.0.0.1 so later sections' logins are never 429'd.
# Fresh per run (derived from TAG): actor points live 24h, so a fixed
# IP accumulates 50 points per run and trips the 150-point actor block
# on the 3rd run in a day — the drive would then answer with the actor
# block instead of the account lock.
DRIVE_IP = f"203.0.113.{200 + int(TAG[:2], 16) % 50}"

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
    "SHORTSAGE_PUBLISH_JOBS_DATA_DIR", "SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR",
    "SHORTSAGE_QUOTA_DATA_DIR",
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


def req(method: str, path: str, body: dict | None = None, headers: dict | None = None,
        xff: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    if xff:
        h["X-Forwarded-For"] = xff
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


def login(email: str, password: str, xff: str | None = None):
    """POST /api/auth/login after clearing the login rate-limit
    bucket, so one probe never trips the 5-attempt lock."""
    reset_rate_limits()
    return req("POST", "/api/auth/login", {"email": email, "password": password}, xff=xff)


def login_token(email: str):
    """A live access token for a user (login must succeed)."""
    status, text = login(email, PW)
    data = body_json(text)
    token = data.get("access_token")
    return status, token, data


def drive_failed_logins(email: str, count: int = 30) -> None:
    """Wrong-password logins from the dedicated TEST-NET actor IP.
    The generic 5-attempt limiter is reset every 5 tries; the
    anti-cheat progressive lock (15 min after 5 fails) is NOT reset
    by that endpoint, so after 5 recorded failures the account locks
    and further attempts answer 429 without scoring. 5 recorded
    failures = 50 actor points, far below the 150-point actor block."""
    for i in range(count):
        if i % 5 == 0:
            reset_rate_limits()
        req("POST", "/api/auth/login", {"email": email, "password": WRONG_PW},
            xff=DRIVE_IP)


def sb_rest(method: str, table: str, body: dict | None = None, params: str = ""):
    """Supabase REST against the TEST project (service_role key from
    the runner env). Used only to seed/clean the publish_jobs row for
    the (g) job-poll checks — TEST data only, random id per run.
    Transient transport errors are retried (3 attempts, backoff):
    the egress proxy intermittently drops a Supabase connection
    mid-response ("Remote end closed connection") AFTER the row
    landed, so a lost response must not fail the seed — the row is
    there and the downstream poll/list checks prove it. Real HTTP
    statuses (incl. 409) are never retried."""
    import http.client

    base = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    url = base + f"/rest/v1/{table}" + params
    data = json.dumps(body).encode() if body is not None else None
    last: tuple[int, str] = (0, json.dumps({"error": "no attempt made"}))
    for attempt in range(3):
        r = urllib.request.Request(url, data=data, method=method, headers={
            "apikey": key, "Authorization": f"Bearer {key}",
            "Content-Type": "application/json", "Prefer": "return=representation",
        })
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()
        except (urllib.error.URLError, http.client.HTTPException,
                ConnectionError, TimeoutError, OSError) as e:
            last = (0, json.dumps({"error": f"{type(e).__name__}: {e}"}))
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            return last
        except Exception as e:
            return 0, json.dumps({"error": str(e)})
    return last


def poll_job(auth: dict, job_id: str, timeout: int = 600) -> str:
    """Poll GET /api/jobs/{id}/progress until a terminal state."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        status, text = req("GET", f"/api/jobs/{job_id}/progress", headers=auth)
        st = body_json(text).get("status")
        if st in ("done", "completed", "failed", "waiting_for_pro", "cancelled"):
            return st
        time.sleep(5)
    return "timeout"


def build_real_clip(auth: dict):
    """Upload the test video, analyse (Lite), select the first
    highlight and render it. Returns (project_id, clip_id) for a
    finished clip, or (None, None) on any failure. Mirrors the live
    smoke flow (upload -> analyse -> select -> render -> 1 clip)."""
    boundary = "----userbans-" + os.urandom(8).hex()
    try:
        data = open(VIDEO, "rb").read()
    except OSError as exc:
        print(f"    (test video unreadable: {exc})")
        return None, None
    parts = [f"--{boundary}\r\nContent-Disposition: form-data; "
             f"name=\"name\"\r\n\r\nuser-bans probe\r\n".encode(),
             f"--{boundary}\r\nContent-Disposition: form-data; "
             f"name=\"file\"; filename=\"test_en_applause.mp4\"\r\n"
             f"Content-Type: video/mp4\r\n\r\n".encode() + data + b"\r\n",
             f"--{boundary}--\r\n".encode()]
    r = urllib.request.Request(
        BASE[0] + "/api/upload", data=b"".join(parts), method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 **{k: v for k, v in auth.items()}})
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            up = json.loads(resp.read().decode())
            up_status = resp.status
    except urllib.error.HTTPError as e:
        print(f"    (upload answered {e.code})")
        return None, None
    except Exception as e:
        print(f"    (upload failed: {e})")
        return None, None
    if up_status != 202:
        print(f"    (upload status {up_status}: {str(up)[:200]})")
        return None, None
    pid = up.get("project_id") or (up.get("project") or {}).get("id")
    job = (up.get("job") or {}).get("id")
    if not pid:
        print(f"    (upload gave no project id: {str(up)[:200]})")
        return None, None
    if job:
        st = poll_job(auth, job, 300)
        if st != "done":
            print(f"    (upload validation did not finish: last status {st})")
            return pid, None
    status, text = req("POST", f"/api/projects/{pid}/analyze",
                       {"transcription_quality": "standard"}, headers=auth)
    if status != 202:
        print(f"    (analyse answered {status}: {text[:200]})")
        return pid, None
    ajob = (body_json(text).get("job") or {}).get("id") or body_json(text).get("job_id")
    if not ajob:
        print("    (analyse returned no job id)")
        return pid, None
    st = poll_job(auth, ajob, 600)
    if st != "done":
        print(f"    (analyse did not finish: last status {st})")
        return pid, None
    status, text = req("GET", f"/api/projects/{pid}/analysis", headers=auth)
    hl = (body_json(text).get("highlights") or body_json(text).get("suggested") or [])
    if not hl:
        print("    (analyse produced no highlights)")
        return pid, None
    status, text = req("PATCH", f"/api/projects/{pid}/highlights",
                       {"selected": [hl[0]]}, headers=auth)
    if status != 200 or not body_json(text).get("selected"):
        print(f"    (highlight select answered {status}: {text[:200]})")
        return pid, None
    status, text = req("POST", f"/api/projects/{pid}/render", {}, headers=auth)
    if status != 202:
        print(f"    (render answered {status}: {text[:200]})")
        return pid, None
    rjob = (body_json(text).get("job") or {}).get("id") or body_json(text).get("job_id")
    if not rjob:
        print("    (render returned no job id)")
        return pid, None
    st = poll_job(auth, rjob, 600)
    if st != "done":
        print(f"    (render did not finish: last status {st})")
        return pid, None
    status, text = req("GET", f"/api/projects/{pid}/clips", headers=auth)
    clips = body_json(text).get("clips", [])
    done = [c for c in clips if c.get("status") == "done"]
    if len(done) != 1:
        print(f"    (expected exactly 1 finished clip, got {len(done)} of {len(clips)})")
        return pid, None
    return pid, done[0].get("id")


def main() -> int:
    from app import supabase_auth as sb

    if not sb.service_configured():
        print("FAIL: Supabase service key not configured (TEST env).")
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
    # Never let an empty SUPABASE_* var shadow the TEST env in the
    # server process (load_dotenv never overrides existing env vars).
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        if not env.get(var):
            env.pop(var, None)
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    pub_job_id = None
    clip_project_id = None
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
        # Redesign: ban is admin-only; a banned login NEVER reveals
        # the ban — correct and wrong passwords answer identically.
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
        # Redesign 2026-11-27: bans live in Supabase (the legacy
        # user_bans.json file is never written any more). Verify the
        # store through the admin bans list instead of the file.
        status, text = req("GET", "/api/admin/anticheat/bans", headers=ADMIN)
        bans = body_json(text).get("bans", []) if isinstance(body_json(text), dict) else []
        entry = next((b for b in bans if (b.get("email") or "") == EMAIL_A), {})
        check("ban store holds the entry (reason + banned_by + created_at)",
              entry.get("reason") == REASON_A and entry.get("banned_by") == ADMIN_EMAIL
              and bool(entry.get("created_at")), str(entry))

        status, text = req("GET", f"/api/admin/users?limit=100&search={TAG}", headers=ADMIN)
        by_email = {u.get("email"): u for u in body_json(text).get("users", [])}
        check("admin users list shows A as banned",
              by_email.get(EMAIL_A, {}).get("status") == "banned", str(by_email.get(EMAIL_A)))

        # Banned login: 400 generic — identical for the correct and
        # the wrong password, no ban wording, no reason, no support
        # contact anywhere in either response.
        status, text = login(EMAIL_A, PW)
        detail = body_json(text).get("detail", {})
        check("banned login (correct password) -> 400 generic",
              status == 400 and isinstance(detail, dict)
              and detail.get("message") == GENERIC_LOGIN_ERROR,
              f"{status} {text[:300]}")
        check("banned login reveals nothing (no ban/reason/contact)",
              "banned" not in text.lower() and REASON_A not in text
              and SUPPORT_EMAIL not in text, text[:300])
        status_w, text_w = login(EMAIL_A, WRONG_PW)
        detail_w = body_json(text_w).get("detail", {})
        check("banned login (wrong password) -> same 400 generic",
              status_w == 400 and isinstance(detail_w, dict)
              and detail_w.get("message") == GENERIC_LOGIN_ERROR,
              f"{status_w} {text_w[:300]}")
        check("banned login: correct vs wrong password identical",
              status == status_w and detail.get("message") == detail_w.get("message")
              and detail.get("human_check_required") == detail_w.get("human_check_required")
              and detail.get("locked") == detail_w.get("locked"),
              f"correct={status} {detail} wrong={status_w} {detail_w}")

        # Old token on protected routes -> 403 fixed message + support
        # contact, reason never leaked. On allow-banned routes -> 200.
        status, text = req("GET", "/api/billing/credits", headers=auth_a)
        detail = body_json(text).get("detail", "")
        check("banned user API call (credits) -> 403, redesign message",
              status == 403 and BAN_MESSAGE in detail
              and SUPPORT_EMAIL in detail and REASON_A not in detail,
              f"{status} {text[:300]}")
        status, text = req("GET", "/api/me/storage", headers=auth_a)
        detail = body_json(text).get("detail", "")
        check("banned user API call (storage) -> 403, redesign message",
              status == 403 and BAN_MESSAGE in detail
              and SUPPORT_EMAIL in detail and REASON_A not in detail,
              f"{status} {text[:300]}")
        status, text = req("POST", "/api/me/request-export", headers=auth_a)
        check("banned user can still request export -> 200", status == 200,
              f"{status} {text[:200]}")
        status, text = req("POST", "/api/me/request-deletion", headers=auth_a)
        check("banned user can still request deletion -> 200", status == 200,
              f"{status} {text[:200]}")
        status, text = req("GET", "/api/billing/me", headers=auth_a)
        check("banned user can still read invoices -> 200", status == 200,
              f"{status} {text[:200]}")

        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/unban", headers=ADMIN)
        check("unban -> 200", status == 200 and body_json(text).get("banned") is False,
              f"{status} {text[:200]}")
        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/unban", headers=ADMIN)
        check("unban of a non-banned user -> 404", status == 404, f"{status} {text[:200]}")
        status, text = req("GET", "/api/admin/anticheat/bans", headers=ADMIN)
        bans = body_json(text).get("bans", []) if isinstance(body_json(text), dict) else []
        # The bans list returns every row incl. lifted ones — after an
        # unban the row stays with status lifted; assert no ACTIVE ban.
        check("ban store holds no ACTIVE ban for A after unban",
              not any((b.get("email") or "") == EMAIL_A and (b.get("status") or "") == "active" for b in bans),
              str([b for b in bans if (b.get("email") or "") == EMAIL_A]))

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

        # --- (e) NO auto-ban (user B) ----------------------------------
        # The old system auto-banned after N temp blocks; the redesign
        # removed it. Repeated failed logins lock the account
        # progressively but NEVER ban it — and an admin unlock restores
        # it. The `auto_ban_after_blocks` setting no longer exists.
        print("== (e) no auto-ban (user B) ==")
        status, text = req("GET", "/api/admin/anticheat/settings", headers=ADMIN)
        settings = body_json(text)
        check("settings have no auto_ban_after_blocks key",
              status == 200 and "auto_ban_after_blocks" not in settings,
              f"{status} {text[:200]}")
        check("settings defaults: ban_limit 2, flag 100, block 150, 24h",
              settings.get("ban_limit") == 2 and settings.get("flag_points") == 100
              and settings.get("block_points") == 150 and settings.get("block_hours") == 24,
              f"{text[:200]}")
        status, text = req("GET", "/api/admin/anticheat", headers=ADMIN)
        summary = body_json(text)
        check("anticheat summary: ban_limit 2, min 2, max 10",
              status == 200 and (summary.get("thresholds") or {}).get("ban_limit") == 2
              and summary.get("min_ban_limit") == 2 and summary.get("max_ban_limit") == 10,
              f"{status} {text[:200]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"ban_limit": 1, "confirm": True}, headers=ADMIN)
        check("ban_limit 1 -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"ban_limit": 11, "confirm": True}, headers=ADMIN)
        check("ban_limit 11 -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"ban_limit": 3}, headers=ADMIN)
        check("ban_limit change without confirm -> 422", status == 422,
              f"{status} {text[:200]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"ban_limit": 3, "confirm": True}, headers=ADMIN)
        check("ban_limit 3 + confirm -> 200", status == 200
              and body_json(text).get("ban_limit") == 3, f"{status} {text[:200]}")
        status, text = req("GET", "/api/admin/anticheat/settings", headers=ADMIN)
        check("settings now read back ban_limit 3", status == 200
              and body_json(text).get("ban_limit") == 3, f"{status} {text[:200]}")
        status, text = req("PUT", "/api/admin/anticheat/settings",
                           {"ban_limit": 2, "confirm": True}, headers=ADMIN)
        check("ban_limit restored to 2 + confirm -> 200", status == 200
              and body_json(text).get("ban_limit") == 2, f"{status} {text[:200]}")

        # Drive B through the old auto-ban path: 30 wrong-password
        # logins (3 x 10, the old "3 temp blocks"). The account locks
        # after 5 fails — and that is ALL that happens. The lock shows
        # in the admin users list as "blocked" (locked, not banned —
        # see admin_users.py: a blocked account cannot log in right
        # now for a security reason that is not a ban).
        drive_failed_logins(EMAIL_B, 30)
        status, text = login(EMAIL_B, PW, xff=DRIVE_IP)
        # The locked login answers 429 with the LOCKED_MESSAGE as a
        # PLAIN STRING detail (main.py login(), not the dict shape
        # the generic credential failure uses).
        detail = body_json(text).get("detail")
        check("after 30 failed logins: correct login is 429 locked, never 403 banned",
              status == 429 and detail == LOCKED_MESSAGE,
              f"{status} {text[:300]}")
        check("locked response never mentions a ban",
              "banned" not in text.lower() and "has been banned" not in text,
              text[:300])
        status, text = req("GET", f"/api/admin/users?limit=100&search={TAG}", headers=ADMIN)
        by_email = {u.get("email"): u for u in body_json(text).get("users", [])}
        check("admin users list shows B BLOCKED (progressive lock), never banned",
              by_email.get(EMAIL_B, {}).get("status") == "blocked",
              f"list={status} B={by_email.get(EMAIL_B)}")
        status, text = req("GET", "/api/admin/anticheat/bans", headers=ADMIN)
        bans = body_json(text).get("bans", []) if isinstance(body_json(text), dict) else []
        check("no ban row exists for B at all",
              not any((b.get("email") or "") == EMAIL_B for b in bans),
              str([b for b in bans if (b.get("email") or "") == EMAIL_B]))
        check("no ban row by anticheat:auto-ban exists",
              not any((b.get("banned_by") or "") == "anticheat:auto-ban" for b in bans),
              str([b.get("banned_by") for b in bans][:10]))
        # Admin unlock clears the progressive lock; login works again.
        status, text = req("POST", "/api/admin/anticheat/unlock",
                           {"email": EMAIL_B}, headers=ADMIN)
        check("admin unlock B -> 200", status == 200, f"{status} {text[:200]}")
        status, token_b, _ = login_token(EMAIL_B)
        check("login B works again after unlock", status == 200 and bool(token_b),
              f"{status} token={'yes' if token_b else 'no'}")
        status, text = req("GET", f"/api/admin/users?limit=100&search={TAG}", headers=ADMIN)
        by_email = {u.get("email"): u for u in body_json(text).get("users", [])}
        check("admin users list shows B active again after unlock",
              by_email.get(EMAIL_B, {}).get("status") == "active",
              f"list={status} B={by_email.get(EMAIL_B)}")

        # --- (g) publish endpoints honour the ban (REAL clip) --------
        print("== (g) publish endpoints honour the ban ==")
        status, token_a3, _ = login_token(EMAIL_A)
        check("login A for publish checks -> 200", status == 200 and bool(token_a3),
              f"{status} token={'yes' if token_a3 else 'no'}")
        auth_a3 = {"Authorization": f"Bearer {token_a3}"} if token_a3 else {}
        clip_project_id, clip_id = build_real_clip(auth_a3)
        check("real clip built (upload + analyse + render)",
              bool(clip_project_id) and bool(clip_id),
              f"project={clip_project_id} clip={clip_id}")
        if clip_project_id and clip_id:
            # Seed one real publish job owned by A (TEST project,
            # publish_jobs table — the store the server reads live).
            pub_job_id = f"pub-bantest-{TAG}"
            s, t = sb_rest("POST", "publish_jobs", {
                "id": pub_job_id, "project_id": clip_project_id,
                "owner_email": EMAIL_A.lower(), "clip_id": clip_id,
                "platform": "youtube", "status": "queued",
                "payload": {"title": "ShortSage ban test"}})
            check("seeded publish job in TEST publish_jobs table",
                  # 409 = the id already exists: a retried POST after a
                  # lost response (the first attempt landed the row).
                  # The row is seeded either way; the poll/list checks
                  # below read it back.
                  s in (200, 201, 409), f"{s} {t[:200]}")
            # Unbanned baseline: the ban gate passes, so publish
            # reaches the connection check (501, no platform
            # connected) and the job endpoints read fine.
            status, text = req("POST", f"/api/clips/{clip_id}/publish",
                               {"platform": "youtube"}, headers=auth_a3)
            check("unbanned unified publish, real clip -> 501 no connection",
                  status == 501, f"{status} {text[:200]}")
            status, text = req("POST", f"/api/clips/{clip_id}/publish/youtube",
                               {}, headers=auth_a3)
            check("unbanned youtube publish, real clip -> 501 no connection",
                  status == 501, f"{status} {text[:200]}")
            status, text = req("POST", f"/api/clips/{clip_id}/schedule",
                               {"platform": "youtube",
                                "scheduled_for": "2030-01-01T00:00:00Z"},
                               headers=auth_a3)
            check("unbanned schedule, real clip -> 501 no connection",
                  status == 501, f"{status} {text[:200]}")
            status, text = req("GET", "/api/publish/tiktok/creator-info", headers=auth_a3)
            check("unbanned creator-info -> 501 no TikTok connected",
                  status == 501, f"{status} {text[:200]}")
            status, text = req("GET", f"/api/clips/{clip_id}/publish-jobs", headers=auth_a3)
            check("unbanned clip publish-jobs -> 200", status == 200,
                  f"{status} {text[:200]}")
            status, text = req("GET", f"/api/publish/jobs/{pub_job_id}", headers=auth_a3)
            check("unbanned job poll -> 200 own job", status == 200
                  and body_json(text).get("job", {}).get("id") == pub_job_id,
                  f"{status} {text[:300]}")
            status, text = req("GET", "/api/publish/jobs", headers=auth_a3)
            check("unbanned job list -> 200 includes the job", status == 200
                  and any(j.get("id") == pub_job_id for j in body_json(text).get("jobs", [])),
                  f"{status} {text[:300]}")
            # Ban A, then every publish entry point must 403 with the
            # fixed ban message (reason never leaked).
            status, text = req("POST", f"/api/admin/users/{EMAIL_A}/ban",
                               {"reason": REASON_A}, headers=ADMIN)
            check("ban A again -> 200", status == 200
                  and body_json(text).get("banned") is True, f"{status} {text[:200]}")
            time.sleep(2)  # let the ban-cache clear settle
            for label, method, path, body in (
                ("banned unified publish", "POST", f"/api/clips/{clip_id}/publish",
                 {"platform": "youtube"}),
                ("banned youtube publish", "POST", f"/api/clips/{clip_id}/publish/youtube", {}),
                ("banned schedule", "POST", f"/api/clips/{clip_id}/schedule",
                 {"platform": "youtube", "scheduled_for": "2030-01-01T00:00:00Z"}),
            ):
                status, text = req(method, path, body, headers=auth_a3)
                detail = body_json(text).get("detail", "")
                check(f"{label} -> 403 with ban message (no reason)",
                      status == 403 and BAN_MESSAGE in detail
                      and SUPPORT_EMAIL in detail and REASON_A not in detail,
                      f"{status} {text[:300]}")
            status, text = req("GET", "/api/publish/tiktok/creator-info", headers=auth_a3)
            detail = body_json(text).get("detail", "")
            check("banned creator-info -> 403 with ban message (no reason)",
                  status == 403 and BAN_MESSAGE in detail
                  and SUPPORT_EMAIL in detail and REASON_A not in detail,
                  f"{status} {text[:300]}")
            status, text = req("GET", f"/api/clips/{clip_id}/publish-jobs", headers=auth_a3)
            detail = body_json(text).get("detail", "")
            check("banned clip publish-jobs -> 403 with ban message",
                  status == 403 and BAN_MESSAGE in detail, f"{status} {text[:300]}")
            status, text = req("GET", f"/api/publish/jobs/{pub_job_id}", headers=auth_a3)
            detail = body_json(text).get("detail", "")
            check("banned job poll -> 403 with ban message",
                  status == 403 and BAN_MESSAGE in detail, f"{status} {text[:300]}")
            status, text = req("GET", "/api/publish/jobs", headers=auth_a3)
            detail = body_json(text).get("detail", "")
            check("banned job list -> 403 with ban message",
                  status == 403 and BAN_MESSAGE in detail, f"{status} {text[:300]}")
            # Unban A: the gate opens again and the seeded job reads fine.
            status, text = req("POST", f"/api/admin/users/{EMAIL_A}/unban", headers=ADMIN)
            check("unban A after publish checks -> 200", status == 200
                  and body_json(text).get("banned") is False, f"{status} {text[:200]}")
            status, text = req("POST", f"/api/clips/{clip_id}/publish",
                               {"platform": "youtube"}, headers=auth_a3)
            check("unbanned again unified publish -> 501 no connection",
                  status == 501, f"{status} {text[:200]}")
            status, text = req("GET", f"/api/publish/jobs/{pub_job_id}", headers=auth_a3)
            check("unbanned again job poll -> 200 own job", status == 200
                  and body_json(text).get("job", {}).get("id") == pub_job_id,
                  f"{status} {text[:300]}")
            status, text = req("GET", f"/api/publish/jobs", headers=auth_a3)
            check("unbanned again job list -> 200 includes the job", status == 200
                  and any(j.get("id") == pub_job_id for j in body_json(text).get("jobs", [])),
                  f"{status} {text[:300]}")

        # --- audit rows -------------------------------------------------
        print("== audit ==")
        audit_path = tmpdir / "admin_audit.log"
        audit_text = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        check("audit log has the manual ban row", '"user_banned"' in audit_text, audit_text[-500:])
        check("audit log has the manual unban row", '"user_unbanned"' in audit_text, audit_text[-500:])
        check("audit log has the ban_limit-change rows",
              '"anticheat_settings"' in audit_text, audit_text[-500:])
        check("audit log has the unlock row", '"anticheat_unlocked"' in audit_text,
              audit_text[-500:])
        check("audit log has no auto-ban row anywhere",
              "auto-ban" not in audit_text and "anticheat:auto-ban" not in audit_text,
              audit_text[-500:])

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
        # Clean up the seeded publish job row (TEST project only).
        if pub_job_id:
            try:
                sb_rest("DELETE", "publish_jobs",
                        params=f"?id=eq.{pub_job_id}")
            except Exception:
                pass
        # Delete the real test users, verifying they are gone.
        try:
            for uid in created_ids:
                sb.delete_user(uid)
            time.sleep(1)
            remaining_after = {u.get("email") for u in sb.admin_list_all_users() if u.get("email")}
            for email in (EMAIL_A, EMAIL_B, EMAIL_C):
                check(f"test user {email[:30]}... deleted",
                      email not in remaining_after, f"still present: {email in remaining_after}")
        except Exception as exc:
            check("test-user cleanup ran", False, str(exc))
        # Keep the test server's log when anything failed — the suite
        # deletes its tmpdir, and without the log a transient backend
        # error (e.g. a dropped Supabase connection) is invisible.
        # (Before rmtree: the log lives inside tmpdir.)
        if FAILURES:
            try:
                import shutil as _shutil
                kept = Path("/home/hatch/workspace/.tmp/fullregression2/logs/test_user_bans.server.log")
                kept.parent.mkdir(parents=True, exist_ok=True)
                _shutil.copyfile(server_log, kept)
                print(f"(test server log kept at {kept})")
            except Exception as exc:  # noqa: BLE001 - diagnostics only
                print(f"(could not keep test server log: {exc})")
        shutil.rmtree(tmpdir, ignore_errors=True)

    print(f"\nUser-ban tests: {CHECKS} checks, {len(FAILURES)} failed")
    if FAILURES:
        print("Failed:")
        for f in FAILURES:
            print(f"  - {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
