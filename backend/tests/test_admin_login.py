"""Separate admin login (email + password) — ShortSage.

Stdlib only — run with the backend venv. Starts a fresh uvicorn on
port 8137 with ADMIN_TOKEN=<redacted> and a TEMP admin data dir
(SHORTSAGE_ADMIN_DATA_DIR), so the real admin credential in
backend/data/admin_credentials.json is never touched.

  * unit: credential set/verify round-trip, weak password rejected,
    bad email rejected, session create/verify, tampered and expired
    tokens rejected, lockout bookkeeping;
  * API: 501 with no credential, 401 wrong email / wrong password
    (same message), 200 + token on correct login, token works on
    /api/admin/me and /api/admin/plans, raw ADMIN_TOKEN still works
    (old path intact), garbage token 401, no token 401, 5 wrong
    attempts on one email -> 429 with Retry-After while a different
    email still logs in.

Run:  backend/.venv/bin/python backend/tests/test_admin_login.py
"""
import base64
import hashlib
import hmac as hmac_mod
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8137"
BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PASS = 0
FAIL = 0

ADMIN = "test123"
RUN = str(int(time.time()) % 100000)
EMAIL = f"admin-test-{RUN}@test.com"
PASSWORD = "Admin@7391"  # strong: 8+, capital/small/number/special, no sequence
WRONG = "Wrong@7391"


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL {name}: {extra}")


def req(method, path, body=None, headers=None):
    h = dict(headers or {})
    h.setdefault("X-User-Email", "test@shortsage.dev")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:  # noqa: BLE001 — connection failure is a fail
        return 0, str(e)


def jget(raw):
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


# ---------------------------------------------------------------- unit tests
print("== unit: admin_auth module ==")
tmpdir = tempfile.mkdtemp(prefix="shortsage-admin-test-")
os.environ["SHORTSAGE_ADMIN_DATA_DIR"] = tmpdir
os.environ["ADMIN_TOKEN"] = ADMIN  # session signing secret derives from it
from app import admin_auth as aa  # noqa: E402

check("not-configured-before-setup", aa.admin_configured() is False)
check("verify-false-before-setup", aa.verify_admin_password(EMAIL, PASSWORD) is False)

try:
    aa.set_admin_credential("not-an-email", PASSWORD)
    check("bad-email-rejected", False, "accepted a bad email")
except ValueError:
    check("bad-email-rejected", True)

try:
    aa.set_admin_credential(EMAIL, "weak")
    check("weak-password-rejected", False, "accepted a weak password")
except ValueError:
    check("weak-password-rejected", True)

rec = aa.set_admin_credential(EMAIL, PASSWORD)
check("setup-returns-email", rec.get("email") == EMAIL.lower())
stored = json.loads(Path(tmpdir, "admin_credentials.json").read_text())
check("stored-only-hash", set(stored.keys()) == {"email", "salt", "password_hash", "created_at"})
check("stored-no-plaintext", PASSWORD not in Path(tmpdir, "admin_credentials.json").read_text())
check("configured-after-setup", aa.admin_configured() is True)
check("verify-correct", aa.verify_admin_password(EMAIL, PASSWORD) is True)
check("verify-wrong-password", aa.verify_admin_password(EMAIL, WRONG) is False)
check("verify-wrong-email", aa.verify_admin_password("other@test.com", PASSWORD) is False)
check("verify-case-insensitive-email", aa.verify_admin_password(EMAIL.upper(), PASSWORD) is True)

session = aa.create_admin_session(EMAIL)
check("session-created", bool(session and session.get("token")))
check("session-ttl-24h", session.get("expires_in") == 24 * 3600 if session else False)
check("session-verifies", aa.verify_admin_session(session["token"]) == EMAIL.lower() if session else False)
check("session-tampered", aa.verify_admin_session(session["token"][:-2] + "xx") is None if session else False)
check("session-garbage", aa.verify_admin_session("not-a-token") is None)
check("session-none", aa.verify_admin_session(None) is None)

# Forged expired token (test knows ADMIN_TOKEN, so it can sign one).
secret = hashlib.sha256(f"shortsage-admin-session:{ADMIN}".encode()).digest()
payload = f"{EMAIL}.{int(time.time()) - 10}".encode()
sig = hmac_mod.new(secret, payload, hashlib.sha256).hexdigest()
expired = base64.urlsafe_b64encode(payload).decode().rstrip("=") + "." + sig
check("session-expired", aa.verify_admin_session(expired) is None)

# ---------------------------------------------------------------- API tests
print("== api: fresh server on :8137 ==")
env = dict(os.environ, ADMIN_TOKEN=ADMIN, SUPABASE_URL="", SUPABASE_ANON_KEY="",
           SUPABASE_SERVICE_KEY="", SHORTSAGE_ADMIN_DATA_DIR=tmpdir)
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8137"],
    cwd=str(BACKEND), env=env,
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
try:
    s = 0
    for _ in range(30):
        s, _ = req("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("server-up", s == 200, f"health status {s}")

    # This suite deliberately makes ~10 failed admin attempts in a few
    # seconds — the emergency auto-lockdown's admin-login-burst trigger
    # (10 fails / 60s) would lock the app down. Switch that trigger
    # OFF for the test (remembering the original), restore it at the end.
    s, raw = req("GET", "/api/admin/emergency", headers={"X-Admin-Token": ADMIN})
    orig_emergency = jget(raw)
    orig_auto = (orig_emergency.get("auto_lockdown") or {}).copy()
    s, raw = req("PATCH", "/api/admin/emergency",
                 body={"auto_lockdown": {**orig_auto, "admin_login_burst": False}},
                 headers={"X-Admin-Token": ADMIN})
    check("test-disables-burst-trigger", s == 200 and jget(raw).get("auto_lockdown", {}).get("admin_login_burst") is False, f"got {s} {raw[:120]}")

    def login(email, password):
        return req("POST", "/api/admin/login", body={"email": email, "password": password})

    s, raw = login(EMAIL, WRONG)
    check("api-wrong-password-401", s == 401, f"got {s} {raw[:120]}")
    check("api-wrong-password-generic", jget(raw).get("detail") == "Email or password is wrong.", raw[:120])
    s, raw = login("nobody@test.com", PASSWORD)
    check("api-wrong-email-401", s == 401, f"got {s} {raw[:120]}")
    check("api-wrong-email-same-message", jget(raw).get("detail") == "Email or password is wrong.", raw[:120])

    s, raw = login(EMAIL, PASSWORD)
    data = jget(raw)
    check("api-login-200", s == 200, f"got {s} {raw[:120]}")
    check("api-login-returns-token", bool(data.get("token")), raw[:120])
    check("api-login-returns-email", data.get("email") == EMAIL.lower(), raw[:120])
    check("api-login-ttl", data.get("expires_in") == 86400, raw[:120])
    check("api-login-no-password-echo", "password" not in raw.lower().replace("password is wrong", ""), raw[:200])
    token = data.get("token", "")

    s, raw = req("GET", "/api/admin/me", headers={"X-Admin-Token": token})
    check("api-me-session", s == 200 and jget(raw).get("email") == EMAIL.lower(), f"got {s} {raw[:120]}")
    check("api-me-via-session", jget(raw).get("via") == "session", raw[:120])
    s, raw = req("GET", "/api/admin/plans", headers={"X-Admin-Token": token})
    check("api-plans-session-token", s == 200, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/plans", headers={"X-Admin-Token": ADMIN})
    check("api-plans-raw-token-still-works", s == 200, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/me", headers={"X-Admin-Token": ADMIN})
    check("api-me-raw-token", s == 200 and jget(raw).get("via") == "token", f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/plans", headers={"X-Admin-Token": "garbage"})
    check("api-plans-garbage-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/plans")
    check("api-plans-no-token-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/me", headers={"X-Admin-Token": token[:-2] + "xx"})
    check("api-me-tampered-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/me", headers={"X-Admin-Token": expired})
    check("api-me-expired-401", s == 401, f"got {s} {raw[:120]}")

    # Lockout: 4 wrong attempts -> 401; the 5th wrong attempt locks the
    # email and returns 429; the lock holds while a different email still logs in.
    lock_email = f"lock-{RUN}@test.com"
    for i in range(4):
        s, raw = login(lock_email, WRONG)
        check(f"api-lockout-attempt-{i+1}-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = login(lock_email, WRONG)
    check("api-lockout-5th-429", s == 429, f"got {s} {raw[:120]}")
    check("api-lockout-5th-detail", "10 minutes" in jget(raw).get("detail", ""), raw[:120])
    s, raw = login(lock_email, WRONG)
    check("api-lockout-6th-429", s == 429, f"got {s} {raw[:120]}")
    check("api-lockout-6th-429-detail", "Too many wrong attempts" in jget(raw).get("detail", ""), raw[:120])
    s, raw = login(lock_email, PASSWORD)
    check("api-lockout-blocks-correct-password", s == 429, f"got {s} {raw[:120]}")
    s, raw = login(EMAIL, PASSWORD)
    check("api-lockout-other-email-still-works", s == 200, f"got {s} {raw[:120]}")

    # Restore the burst trigger and make sure the app is not left locked.
    s, raw = req("PATCH", "/api/admin/emergency",
                 body={"auto_lockdown": orig_auto}, headers={"X-Admin-Token": ADMIN})
    check("test-restores-burst-trigger", s == 200 and jget(raw).get("auto_lockdown", {}) == orig_auto, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/emergency", headers={"X-Admin-Token": ADMIN})
    if jget(raw).get("lockdown"):
        s, raw = req("POST", "/api/admin/emergency/unlock", body={}, headers={"X-Admin-Token": ADMIN})
        check("test-unlocks-if-tripped", s == 200 and jget(raw).get("lockdown") is False, f"got {s} {raw[:120]}")
    else:
        check("test-no-lockdown-left", True)
finally:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()

print(f"\nAdmin login tests: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
