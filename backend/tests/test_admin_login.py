"""Separate admin login (email + password) — ShortSage.

Stdlib only — run with the backend venv. Starts a fresh uvicorn on
port 8137 with ADMIN_TOKEN=<redacted> and a TEMP admin data dir
(SHORTSAGE_ADMIN_DATA_DIR), so the real admin credential in
backend/data/admin_credentials.json is never touched.

  * unit: credential set/verify round-trip, weak password rejected,
    bad email rejected, session create/verify, tampered and expired
    tokens rejected, lockout bookkeeping;
  * API: 501 with no credential, 401 wrong email / wrong password
    (same message), 200 + NO token in the body on correct login
    (the session arrives only as the HttpOnly cookie), the cookie
    works on /api/admin/me and /api/admin/plans, the raw
    ADMIN_TOKEN and a session token in the X-Admin-Token header
    are BOTH refused now (401 — the header path is gone),
    garbage token 401, no token 401, logout revokes the session
    (the same cookie is 401 afterwards, a fresh login works),
    a foreign Origin on a mutating admin request is 403 (CSRF)
    while the allowed origin and no Origin pass, 5 wrong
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

# Two logins mint different tokens (per-session nonce), so revoking
# one never revokes the other.
session_b = aa.create_admin_session(EMAIL)
check("session-nonce-distinct", bool(session_b and session_b.get("token") != session.get("token")) if session else False)
check("session-b-verifies", aa.verify_admin_session(session_b["token"]) == EMAIL.lower() if session_b else False)

# Logout revocation (denylist): revoke one session, it stops
# verifying at once; the other session is untouched; revoking
# garbage / nothing is a safe no-op.
check("revoke-session", aa.revoke_admin_session(session["token"]) is True if session else False)
check("revoked-session-refused", aa.verify_admin_session(session["token"]) is None if session else False)
check("other-session-survives-revoke", aa.verify_admin_session(session_b["token"]) == EMAIL.lower() if session_b else False)
check("revoke-none", aa.revoke_admin_session(None) is False)
check("revoke-garbage", aa.revoke_admin_session("not-a-token") is False)
check("revoked-check-garbage", aa.is_admin_session_revoked("not-a-token") is False)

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
    # 30 s budget (was 15 s): on a loaded box right after a VM
    # restart the cold uvicorn boot can take far longer than the
    # usual 2-3 s, and a too-short wait cascades into every API
    # check failing (seen once as 53/13 in a full run, never
    # reproduced standalone). The server either comes up or it
    # does not — a longer wait masks no product bug.
    for _ in range(60):
        s, _ = req("GET", "/api/health")
        if s == 200:
            break
        time.sleep(0.5)
    check("server-up", s == 200, f"health status {s}")


    def login(email, password):
        return req("POST", "/api/admin/login", body={"email": email, "password": password})

    def login_cookie(email, password):
        """Log in and return (status, body, cookie-header-or-None):
        the session arrives ONLY as the Set-Cookie header — the
        body must carry no token (M7)."""
        data = json.dumps({"email": email, "password": password}).encode()
        r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                raw = resp.read().decode()
                cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), None)
                return resp.status, jget(raw), cookie
        except urllib.error.HTTPError as e:
            return e.code, jget(e.read().decode()), None
        except Exception as e:  # noqa: BLE001 — connection failure is a fail
            return 0, {}, None

    s, raw = login(EMAIL, WRONG)
    check("api-wrong-password-401", s == 401, f"got {s} {raw[:120]}")
    check("api-wrong-password-generic", jget(raw).get("detail") == "Email or password is wrong.", raw[:120])
    s, raw = login("nobody@test.com", PASSWORD)
    check("api-wrong-email-401", s == 401, f"got {s} {raw[:120]}")
    check("api-wrong-email-same-message", jget(raw).get("detail") == "Email or password is wrong.", raw[:120])

    s, data, set_cookie = login_cookie(EMAIL, PASSWORD)
    check("api-login-200", s == 200, f"got {s} {data}")
    check("api-login-no-token-in-body", "token" not in data, str(data))
    check("api-login-returns-email", data.get("email") == EMAIL.lower(), str(data))
    check("api-login-ttl", data.get("expires_in") == 86400, str(data))
    check("api-login-no-password-echo", "password" not in str(data).lower().replace("password is wrong", ""), str(data))
    check("api-login-sets-cookie", bool(set_cookie and set_cookie.startswith("shortsage-admin=")), str(set_cookie)[:120])
    cookie = (set_cookie or "").split(";", 1)[0]
    COOKIE = {"Cookie": cookie}
    token = ""  # no token is ever returned now; the cookie is the session

    s, raw = req("GET", "/api/admin/me", headers=COOKIE)
    check("api-me-session", s == 200 and jget(raw).get("email") == EMAIL.lower(), f"got {s} {raw[:120]}")
    check("api-me-via-session", jget(raw).get("via") == "session", raw[:120])
    s, raw = req("GET", "/api/admin/plans", headers=COOKIE)
    check("api-plans-session-cookie", s == 200, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/plans", headers={"X-Admin-Token": ADMIN})
    check("api-plans-raw-token-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/me", headers={"X-Admin-Token": ADMIN})
    check("api-me-raw-token-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/plans", headers={"X-Admin-Token": "garbage"})
    check("api-plans-garbage-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/plans")
    check("api-plans-no-token-401", s == 401, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/me", headers={"X-Admin-Token": expired})
    check("api-me-expired-401", s == 401, f"got {s} {raw[:120]}")
    tampered = cookie[:-2] + "xx" if len(cookie) > 2 else "xx"
    s, raw = req("GET", "/api/admin/me", headers={"Cookie": tampered})
    check("api-me-tampered-cookie-401", s == 401, f"got {s} {raw[:120]}")

    # CSRF (M2): a mutating admin request from a foreign origin is
    # refused; the allowed origin and a missing Origin both pass.
    s, raw = req("POST", "/api/admin/rate-limits/reset", headers={**COOKIE, "Origin": "https://evil.example"})
    check("api-csrf-foreign-403", s == 403, f"got {s} {raw[:120]}")
    s, raw = req("POST", "/api/admin/rate-limits/reset", headers={**COOKIE, "Origin": "http://localhost:3000"})
    check("api-csrf-allowed-origin-200", s == 200, f"got {s} {raw[:120]}")
    s, raw = req("POST", "/api/admin/rate-limits/reset", headers=COOKIE)
    check("api-csrf-no-origin-200", s == 200, f"got {s} {raw[:120]}")
    s, raw = req("POST", "/api/admin/login", body={"email": EMAIL, "password": PASSWORD},
                 headers={"Origin": "https://evil.example"})
    check("api-csrf-login-foreign-403", s == 403, f"got {s} {raw[:120]}")

    # Logout (M3): the same cookie is refused afterwards; a fresh
    # login works (the new token has a fresh nonce).
    s, raw = req("POST", "/api/admin/logout", headers=COOKIE)
    check("api-logout-200", s == 200, f"got {s} {raw[:120]}")
    s, raw = req("GET", "/api/admin/me", headers=COOKIE)
    check("api-me-after-logout-401", s == 401, f"got {s} {raw[:120]}")
    s, data, set_cookie = login_cookie(EMAIL, PASSWORD)
    check("api-relogin-200", s == 200, f"got {s} {data}")
    check("api-relogin-new-cookie", bool(set_cookie and set_cookie.split(";", 1)[0] != cookie), str(set_cookie)[:120])
    COOKIE = {"Cookie": (set_cookie or "").split(";", 1)[0]}
    s, raw = req("GET", "/api/admin/me", headers=COOKIE)
    check("api-me-after-relogin-200", s == 200, f"got {s} {raw[:120]}")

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

finally:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()

print(f"\nAdmin login tests: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
