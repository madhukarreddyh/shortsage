"""4-digit recovery PIN (MPIN) + verification-method toggles — ShortSage.

Stdlib only — run with the backend venv. Starts a fresh uvicorn on
port 8132 with ADMIN_TOKEN=<redacted>
  * unit: PIN format rules, set/verify round-trip, wrong-PIN lockout
    (5 wrong -> locked 10 min), reset-token issue/burn/expiry, clear;
  * API: GET /api/auth/methods (public flags), admin GET/PATCH
    (401 without token, toggles persist), register requires a PIN
    while PIN is on (422 without / bad PIN, before any Supabase call),
    forgot-password returns methods ["pin"] with no SMTP at all,
    501 with PIN off + SMTP unconfigured, 422 with both methods off,
    verify-pin (unknown email 400 generic, correct PIN -> reset
    token, reset-password burns the token, reuse -> 400), /api/user/pin
    (set first PIN, change needs the current PIN), admin pin-clear,
    send-verification with email OFF -> 200 "turned off".

Distinct X-Forwarded-For IPs isolate each section (the limiter reads
CF-Connecting-IP, then X-Forwarded-For, then the socket address).
Every mutation is reverted: toggles restored to ON/ON, test PINs
cleared. Run:  backend/.venv/bin/python backend/tests/test_pin.py
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8132"
BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PASS = 0
FAIL = 0

ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone).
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
    """Log in as the test admin; carry the session cookie in ADMIN."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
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

RUN = str(int(time.time()) % 100000)
EMAIL = f"pin-test-{RUN}@test.com"
PIN = "4826"
WRONG = "1357"
STRONG = "Strong@7391"  # passes the strong policy, no 3-in-a-row sequence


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


def req_no_id(method, path, body=None, headers=None):
    """Same as req() but with NO identity header — for the checks that
    must prove an anonymous caller is refused (the default req() always
    injects the test identity)."""
    h = dict(headers or {})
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
print("== unit: recovery_pin module ==")
from app import recovery_pin as rp  # noqa: E402

for bad in ("", "12", "12345", "12a4", "0000", "  "):
    try:
        rp.validate_pin(bad)
        check(f"pin-format-reject-{bad!r}", False, "accepted")
    except ValueError:
        check(f"pin-format-reject-{bad!r}", True)
check("pin-format-ok", rp.validate_pin("4826") == "4826")

rp.clear_pin(EMAIL)
check("pin-has-false", not rp.has_pin(EMAIL))
rp.set_pin(EMAIL, PIN)
check("pin-has-true", rp.has_pin(EMAIL))
ok, msg, token = rp.verify_pin(EMAIL, PIN)
check("pin-verify-ok", ok and bool(token), msg)
check("pin-burn-once", rp.burn_reset_token(EMAIL, token) is True)
check("pin-burn-reuse", rp.burn_reset_token(EMAIL, token) is False)

ok, msg, _ = rp.verify_pin("nobody-" + EMAIL, PIN)
check("pin-unknown-email-generic", (not ok) and "Incorrect PIN" in msg, msg)
ok, msg, _ = rp.verify_pin(EMAIL, WRONG)
check("pin-wrong-1", (not ok) and "4 attempt" in msg, msg)
for _ in range(3):
    rp.verify_pin(EMAIL, WRONG)
ok, msg, _ = rp.verify_pin(EMAIL, WRONG)
check("pin-locked-after-5", (not ok) and "locked" in msg.lower(), msg)
ok, msg, _ = rp.verify_pin(EMAIL, PIN)
check("pin-locked-blocks-correct", (not ok) and "locked" in msg.lower(), msg)
rp.clear_pin(EMAIL)
check("pin-clear", not rp.has_pin(EMAIL))

# Expired reset token burns as False.
rp.set_pin(EMAIL, PIN)
ok, _, token = rp.verify_pin(EMAIL, PIN)
data = rp._load()
data["reset_tokens"][rp._token_hash(token)]["expires"] = int(time.time()) - 1
rp._save(data)
check("pin-token-expired", rp.burn_reset_token(EMAIL, token) is False)
rp.clear_pin(EMAIL)

# ---------------------------------------------------------------- API tests
print("== api: fresh server on :8132 ==")
env = dict(os.environ, ADMIN_TOKEN="test123", SUPABASE_URL="", SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
admin_tmpdir = tempfile.mkdtemp(prefix="pin_admin_")
env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
start = {}
user_email = ""
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8132"],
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
    check("admin-login-cookie", admin_login())

    def admin_patch_methods(patch):
        return req("PATCH", "/api/admin/auth-methods",
                   body=patch, headers=ADMIN)

    # Remember the starting flags, then set a known state.
    s, raw = req("GET", "/api/auth/methods")
    start = jget(raw)
    check("methods-public-200", s == 200 and "pin_enabled" in start, raw[:200])
    s, raw = admin_patch_methods({"email_verification_enabled": True, "pin_enabled": True})
    check("methods-set-on-200", s == 200 and jget(raw).get("pin_enabled") is True, raw[:200])
    s, raw = req("GET", "/api/admin/auth-methods")
    check("methods-admin-no-token-401", s == 401, f"got {s}")
    s, raw = req("GET", "/api/admin/auth-methods", headers=ADMIN)
    check("methods-admin-200", s == 200 and jget(raw).get("email_verification_enabled") is True, raw[:200])

    # --- Google login switch: default ON, off blocks /api/auth/google ---
    s, raw = admin_patch_methods({"google_login_enabled": False})
    check("methods-google-off-200", s == 200 and jget(raw).get("google_login_enabled") is False, raw[:200])
    s, raw = req("POST", "/api/auth/google", body={"id_token": "dummy"},
                 headers={"X-Forwarded-For": "10.2.3.1"})
    check("google-off-422", s == 422 and "turned off" in raw, f"{s} {raw[:200]}")
    s, raw = admin_patch_methods({"google_login_enabled": True})
    check("methods-google-on-200", s == 200 and jget(raw).get("google_login_enabled") is True, raw[:200])
    s, raw = req("POST", "/api/auth/google", body={"id_token": "dummy"},
                 headers={"X-Forwarded-For": "10.2.3.2"})
    check("google-on-reaches-supabase-501", s == 501, f"{s} {raw[:200]}")

    # --- register requires a PIN while PIN is on (422 before Supabase) ---
    ip = "10.2.1.1"
    s, raw = req("POST", "/api/auth/register",
                 body={"name": "Pin Tester", "email": f"reg-nopin-{RUN}@test.com", "password": STRONG, "agreed_to_terms": True},
                 headers={"X-Forwarded-For": ip})
    check("register-no-pin-422", s == 422 and "PIN" in raw, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/register",
                 body={"name": "Pin Tester", "email": f"reg-badpin-{RUN}@test.com", "password": STRONG, "pin": "12", "agreed_to_terms": True},
                 headers={"X-Forwarded-For": "10.2.1.2"})
    check("register-bad-pin-422", s == 422 and "PIN" in raw, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/register",
                 body={"name": "Pin Tester", "email": f"reg-0000-{RUN}@test.com", "password": STRONG, "pin": "0000", "agreed_to_terms": True},
                 headers={"X-Forwarded-For": "10.2.1.3"})
    check("register-0000-422", s == 422 and "0000" in raw, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/register",
                 body={"name": "Pin Tester", "email": f"reg-weak-{RUN}@test.com", "password": "weak", "pin": PIN, "agreed_to_terms": True},
                 headers={"X-Forwarded-For": "10.2.1.4"})
    check("register-weak-password-first", s == 422 and "PIN" not in raw, f"{s} {raw[:200]}")

    # --- forgot-password: PIN on + no SMTP -> 200 methods ["pin"] ---
    s, raw = req("POST", "/api/auth/forgot-password", body={"email": EMAIL},
                 headers={"X-Forwarded-For": "10.2.2.1"})
    check("forgot-pin-200", s == 200 and jget(raw).get("methods") == ["pin"], f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/forgot-password", body={"email": f"unknown-{RUN}@test.com"},
                 headers={"X-Forwarded-For": "10.2.2.2"})
    check("forgot-unknown-same-200", s == 200 and jget(raw).get("methods") == ["pin"], f"{s} {raw[:200]}")

    # --- PIN off + SMTP unconfigured -> honest 501; both off -> 422 ---
    s, raw = admin_patch_methods({"pin_enabled": False})
    check("methods-pin-off-200", s == 200 and jget(raw).get("pin_enabled") is False, raw[:200])
    s, raw = req("POST", "/api/auth/forgot-password", body={"email": EMAIL},
                 headers={"X-Forwarded-For": "10.2.2.3"})
    # SMTP is "configured" in the real env (host/user/password present)
    # but the saved password is wrong, so sending fails: 501 when the
    # mail setup is absent, 502 when it is present but broken.
    check("forgot-pin-off-501-502", s in (501, 502), f"{s} {raw[:200]}")
    s, raw = admin_patch_methods({"email_verification_enabled": False})
    s, raw = req("POST", "/api/auth/forgot-password", body={"email": EMAIL},
                 headers={"X-Forwarded-For": "10.2.2.4"})
    check("forgot-both-off-422", s == 422, f"{s} {raw[:200]}")
    # send-verification with email OFF -> 200 "turned off", no 501.
    s, raw = req("POST", "/api/auth/send-verification", body={"email": EMAIL},
                 headers={"X-Forwarded-For": "10.2.2.5"})
    check("send-verification-off-200", s == 200 and "turned off" in raw, f"{s} {raw[:200]}")
    s, raw = admin_patch_methods({"email_verification_enabled": True, "pin_enabled": True})
    check("methods-restore-200", s == 200 and jget(raw).get("pin_enabled") is True, raw[:200])

    # --- verify-pin + reset-password with the PIN token ---
    s, raw = req("POST", "/api/auth/verify-pin", body={"email": EMAIL, "pin": WRONG},
                 headers={"X-Forwarded-For": "10.2.3.1"})
    check("verify-pin-unknown-400", s == 400 and "Incorrect PIN" in raw, f"{s} {raw[:200]}")
    rp.set_pin(EMAIL, PIN)  # same JSON store the server reads
    s, raw = req("POST", "/api/auth/verify-pin", body={"email": EMAIL, "pin": PIN},
                 headers={"X-Forwarded-For": "10.2.3.2"})
    token = jget(raw).get("reset_token", "")
    check("verify-pin-ok-200", s == 200 and bool(token), f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/reset-password",
                 body={"email": EMAIL, "pin_reset_token": token, "new_password": STRONG},
                 headers={"X-Forwarded-For": "10.2.3.3"})
    check("reset-via-pin-200", s == 200, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/reset-password",
                 body={"email": EMAIL, "pin_reset_token": token, "new_password": STRONG},
                 headers={"X-Forwarded-For": "10.2.3.4"})
    check("reset-pin-token-reuse-400", s == 400, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/reset-password",
                 body={"email": EMAIL, "new_password": STRONG},
                 headers={"X-Forwarded-For": "10.2.3.5"})
    check("reset-no-code-no-token-400", s == 400, f"{s} {raw[:200]}")

    # --- wrong PIN 5x locks it (distinct IPs so the middleware's
    #     per-IP bucket never fires first; the PIN's own lock is what
    #     the 5th attempt observes, and the middleware's per-EMAIL
    #     bucket — limit 5, lock 600 s — is what blocks the 6th:
    #     a correct PIN after 5 wrong ones never reaches the
    #     handler, it gets the middleware's 429 lock response) ---
    lock_email = f"lock-{RUN}@test.com"
    rp.set_pin(lock_email, PIN)
    for i in range(5):
        s, raw = req("POST", "/api/auth/verify-pin", body={"email": lock_email, "pin": WRONG},
                     headers={"X-Forwarded-For": f"10.2.4.{i + 1}"})
    check("verify-pin-locked-400", s == 400 and "locked" in raw.lower(), f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/verify-pin", body={"email": lock_email, "pin": PIN},
                 headers={"X-Forwarded-For": "10.2.4.9"})
    check("verify-pin-locked-blocks-correct-429", s == 429 and "too many attempts" in raw.lower(),
          f"{s} {raw[:200]}")
    rp.clear_pin(lock_email)

    # --- /api/user/pin: set first PIN, change needs the current PIN ---
    user_email = f"userpin-{RUN}@test.com"
    s, raw = req("POST", "/api/user/pin", body={"new_pin": PIN},
                 headers={"X-User-Email": user_email})
    check("user-pin-set-200", s == 200, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/user/pin", body={"new_pin": "1357"},
                 headers={"X-User-Email": user_email})
    check("user-pin-change-needs-current-422", s == 422, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/user/pin", body={"current_pin": WRONG, "new_pin": "1357"},
                 headers={"X-User-Email": user_email})
    check("user-pin-change-wrong-current-400", s == 400, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/user/pin", body={"current_pin": PIN, "new_pin": "1357"},
                 headers={"X-User-Email": user_email})
    check("user-pin-change-200", s == 200, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/verify-pin", body={"email": user_email, "pin": "1357"},
                 headers={"X-Forwarded-For": "10.2.5.1"})
    check("user-pin-changed-verifies", s == 200, f"{s} {raw[:200]}")
    s, raw = req_no_id("POST", "/api/user/pin", body={"new_pin": PIN})
    check("user-pin-no-identity-401", s == 401, f"{s} {raw[:200]}")

    # --- admin pin-clear ---
    s, raw = req("POST", "/api/admin/pin-clear", body={"email": user_email},
                 headers=ADMIN)
    check("admin-pin-clear-200", s == 200, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/auth/verify-pin", body={"email": user_email, "pin": "1357"},
                 headers={"X-Forwarded-For": "10.2.5.2"})
    check("admin-pin-cleared-400", s == 400 and "Incorrect PIN" in raw, f"{s} {raw[:200]}")
    s, raw = req("POST", "/api/admin/pin-clear", body={"email": user_email})
    check("admin-pin-clear-no-token-401", s == 401, f"{s} {raw[:200]}")
finally:
    server.terminate()
    try:
        server.wait(timeout=5)
    except subprocess.TimeoutExpired:
        server.kill()

# Restore the toggles the run started with, clear test PINs.
from app import auth_methods as am  # noqa: E402
if start:
    am.update_methods(start.get("email_verification_enabled"), start.get("pin_enabled"), start.get("google_login_enabled"))
rp.clear_pin(EMAIL)
rp.clear_pin(user_email)

print(f"\nPIN tests: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
