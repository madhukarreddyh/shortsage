"""ShortSage Cloudflare Turnstile bot-protection tests.

Covers: the turnstile module (configured(), verify_token() fail-closed),
the public site-key endpoint, the admin save/status endpoints (the
secret is never leaked), and enforcement on login / register /
forgot-password — both unconfigured (no token needed, works as
today) and configured (missing/bad token -> 422, verified token
passes the gate).

SAFETY: the siteverify HTTP call is MOCKED — a tiny local HTTP server
answers {"success": true} for token "good-token" and {"success":
false} for anything else, and the backend is pointed at it with
TURNSTILE_SITEVERIFY_URL. This suite NEVER calls Cloudflare for
real. The live end-to-end check against Cloudflare's documented
test keys is a separate manual step (see the task report).

NOTE: the admin PATCH test writes backend/data/turnstile_site.json
and turnstile_secret.json (the real data dir, shared with the dev
backend). Existing files are backed up first and restored at the
end, so a real admin-saved key is never destroyed by this suite.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PORT = 8150
BASE = f"http://127.0.0.1:{PORT}"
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
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BACKEND_DIR, "data")
SITE_FILE = os.path.join(DATA_DIR, "turnstile_site.json")
SECRET_FILE = os.path.join(DATA_DIR, "turnstile_secret.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "turnstile_settings.json")
TURNSTILE_MSG = "Please complete the security check"

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def req(method, path, body=None, headers=None, fwd="203.0.113.50"):
    # Pre-auth rate limits are keyed per IP (login 5/5min, register
    # 3/10min, forgot-password 3/hour), so all auth calls share ONE
    # fixed test IP and the buckets are reset between phases (see
    # below). Admin calls pass fwd=None: no X-Forwarded-For, so the
    # IP is 127.0.0.1 — never rotate X-Forwarded-For on admin
    # calls (learned the hard way: per-IP rate limits then apply
    # to the wrong identity).
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    if fwd:
        r.add_header("X-Forwarded-For", fwd)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


# --- Fake Cloudflare siteverify -------------------------------------------
class FakeVerifyHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        fields = urllib.parse.parse_qs(raw)
        token = (fields.get("response") or [""])[0]
        ok = token == "good-token"
        payload = {"success": ok}
        if not ok:
            payload["error-codes"] = ["invalid-input-response"]
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start_fake_verify():
    srv = HTTPServer(("127.0.0.1", 0), FakeVerifyHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def start_server(fake_verify_url):
    admin_tmpdir = tempfile.mkdtemp(prefix="turnstile_admin_")
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    env["TURNSTILE_SITEVERIFY_URL"] = fake_verify_url
    env.pop("CLOUDFLARE_TURNSTILE_SITE_KEY", None)
    env.pop("CLOUDFLARE_TURNSTILE_SECRET_KEY", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=BACKEND_DIR,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        code, _ = req("GET", "/api/health")
        if code == 200:
            return proc
        time.sleep(1)
    raise RuntimeError("test server did not start")


def backup_files():
    saved = {}
    for path in (SITE_FILE, SECRET_FILE, SETTINGS_FILE):
        if os.path.exists(path):
            with open(path, "rb") as f:
                saved[path] = f.read()
    return saved


def restore_files(saved):
    for path in (SITE_FILE, SECRET_FILE, SETTINGS_FILE):
        try:
            if path in saved:
                with open(path, "wb") as f:
                    f.write(saved[path])
            elif os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def main():
    global passed, failed
    from app import turnstile as ts_mod

    saved_files = backup_files()
    # Move any real key files out of the way for the whole run so the
    # unconfigured checks are hermetic; restore_files() puts them back.
    for path in (SITE_FILE, SECRET_FILE, SETTINGS_FILE):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
    fake_srv, fake_port = start_fake_verify()
    fake_url = f"http://127.0.0.1:{fake_port}/turnstile/v0/siteverify"
    os.environ["TURNSTILE_SITEVERIFY_URL"] = fake_url

    print("== unit: module (fake siteverify) ==")
    os.environ.pop("CLOUDFLARE_TURNSTILE_SITE_KEY", None)
    os.environ.pop("CLOUDFLARE_TURNSTILE_SECRET_KEY", None)
    # No keys anywhere now (env clear, key files moved aside above).
    check("unit-configured-false-no-keys", ts_mod.configured() is False)
    check("unit-site-key-none", ts_mod.get_site_key() is None)
    check("unit-secret-none", ts_mod.get_secret_key() is None)
    os.environ["CLOUDFLARE_TURNSTILE_SITE_KEY"] = "env-site-key"
    os.environ["CLOUDFLARE_TURNSTILE_SECRET_KEY"] = "env-secret"
    check("unit-configured-true-env-keys", ts_mod.configured() is True)
    check("unit-verify-good", ts_mod.verify_token("good-token") is True)
    check("unit-verify-bad", ts_mod.verify_token("bad-token") is False)
    check("unit-verify-none", ts_mod.verify_token(None) is False)
    check("unit-verify-empty", ts_mod.verify_token("") is False)
    check("unit-verify-blank", ts_mod.verify_token("   ") is False)
    # Admin on/off switch (unit): default on, off pauses the check.
    check("unit-enabled-default-true", ts_mod.is_enabled() is True)
    ts_mod.set_enabled(False)
    check("unit-enabled-off", ts_mod.is_enabled() is False)
    check("unit-active-false-when-disabled", ts_mod.active() is False)
    ts_mod.set_enabled(True)
    check("unit-enabled-on", ts_mod.is_enabled() is True)
    check("unit-active-true-when-enabled", ts_mod.active() is True)
    os.environ.pop("CLOUDFLARE_TURNSTILE_SECRET_KEY", None)
    check("unit-verify-no-secret", ts_mod.verify_token("good-token") is False)
    check("unit-configured-false-no-secret", ts_mod.configured() is False)
    os.environ.pop("CLOUDFLARE_TURNSTILE_SITE_KEY", None)
    os.environ.pop("TURNSTILE_SITEVERIFY_URL", None)
    # Point the module at the fake server again for the API run (the
    # server subprocess gets its own env; this is only for unit
    # calls above, already done).
    os.environ["TURNSTILE_SITEVERIFY_URL"] = fake_url

    print("== api: fresh server on :8150 (unconfigured) ==")
    proc = start_server(fake_url)
    try:
        code, h = req("GET", "/api/health")
        check("api-health", code == 200, f"{code} {h}")
        check("admin-login-cookie", admin_login())

        code, body = req("GET", "/api/auth/turnstile/site-key")
        check("api-site-key-null-unconfigured", code == 200 and body.get("site_key") is None, f"{code} {body}")

        code, body = req("GET", "/api/admin/security/turnstile", fwd=None)
        check("api-admin-status-401-no-token", code in (401, 403), f"{code}")

        hdrs = ADMIN
        code, body = req("GET", "/api/admin/security/turnstile", headers=hdrs, fwd=None)
        check("api-admin-status-unconfigured", code == 200 and body.get("configured") is False
              and body.get("site_key_set") is False and body.get("secret_set") is False, f"{code} {body}")

        code, body = req("PATCH", "/api/admin/security/turnstile", {}, hdrs, fwd=None)
        check("api-admin-patch-empty-422", code == 422, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/security/turnstile", {"site_key": "x"}, {}, fwd=None)
        check("api-admin-patch-401-no-token", code in (401, 403), f"{code}")

        # Unconfigured: login/register/forgot work with NO token, as today.
        code, body = req("POST", "/api/auth/login", {"email": "test@shortsage.dev", "password": "Str0ng!Pass9x"})
        check("api-login-no-token-unconfigured-501", code == 501, f"{code} {body}")
        code, body = req("POST", "/api/auth/register", {
            "name": "Turn Test", "email": "turn@test.dev", "password": "Str0ng!Pass9x",
            "agreed_to_terms": True, "pin": "4826"})
        check("api-register-no-token-unconfigured-501", code == 501, f"{code} {body}")
        code, body = req("POST", "/api/auth/forgot-password", {"email": "test@shortsage.dev"})
        check("api-forgot-no-token-unconfigured-200", code == 200 and "pin" in (body.get("methods") or []), f"{code} {body}")

        # Reset the in-memory rate-limit buckets between phases: the
        # configured phase makes 3 login + 3 register + 3 forgot
        # calls from the same test IP, exactly at each rule's limit.
        code, body = req("POST", "/api/admin/rate-limits/reset", headers=hdrs, fwd=None)
        check("api-rate-reset", code == 200, f"{code} {body}")

        print("== api: configure via admin PATCH ==")
        code, body = req("PATCH", "/api/admin/security/turnstile",
                         {"site_key": "test-site-key", "secret_key": "test-secret"}, hdrs, fwd=None)
        check("api-admin-patch-save-200", code == 200 and body.get("configured") is True, f"{code} {body}")
        check("api-admin-patch-no-secret-leak", "test-secret" not in json.dumps(body), json.dumps(body))

        code, body = req("GET", "/api/auth/turnstile/site-key")
        check("api-site-key-returns-key", code == 200 and body.get("site_key") == "test-site-key", f"{code} {body}")

        code, body = req("GET", "/api/admin/security/turnstile", headers=hdrs, fwd=None)
        check("api-admin-status-configured", code == 200 and body.get("configured") is True
              and body.get("site_key_set") is True and body.get("secret_set") is True
              and body.get("enabled") is True, f"{code} {body}")
        check("api-admin-status-no-secret-leak", "test-secret" not in json.dumps(body), json.dumps(body))

        # The secret file must be 0600 (readable only by the owner).
        mode = oct(os.stat(SECRET_FILE).st_mode & 0o777)
        check("api-secret-file-0600", mode == "0o600", mode)

        print("== api: configured enforcement ==")
        code, body = req("POST", "/api/auth/login", {"email": "test@shortsage.dev", "password": "Str0ng!Pass9x"})
        check("api-login-missing-token-422", code == 422 and TURNSTILE_MSG in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", "/api/auth/login", {"email": "test@shortsage.dev", "password": "Str0ng!Pass9x", "turnstile_token": "bad-token"})
        check("api-login-bad-token-422", code == 422 and TURNSTILE_MSG in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", "/api/auth/login", {"email": "test@shortsage.dev", "password": "Str0ng!Pass9x", "turnstile_token": "good-token"})
        check("api-login-good-token-passes-gate-501", code == 501, f"{code} {body}")

        code, body = req("POST", "/api/auth/register", {
            "name": "Turn Test", "email": "turn@test.dev", "password": "Str0ng!Pass9x",
            "agreed_to_terms": True, "pin": "4826"})
        check("api-register-missing-token-422", code == 422 and TURNSTILE_MSG in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", "/api/auth/register", {
            "name": "Turn Test", "email": "turn@test.dev", "password": "Str0ng!Pass9x",
            "agreed_to_terms": True, "pin": "4826", "turnstile_token": "bad-token"})
        check("api-register-bad-token-422", code == 422 and TURNSTILE_MSG in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", "/api/auth/register", {
            "name": "Turn Test", "email": "turn@test.dev", "password": "Str0ng!Pass9x",
            "agreed_to_terms": True, "pin": "4826", "turnstile_token": "good-token"})
        check("api-register-good-token-passes-gate-501", code == 501, f"{code} {body}")

        code, body = req("POST", "/api/auth/forgot-password", {"email": "test@shortsage.dev"})
        check("api-forgot-missing-token-422", code == 422 and TURNSTILE_MSG in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", "/api/auth/forgot-password", {"email": "test@shortsage.dev", "turnstile_token": "bad-token"})
        check("api-forgot-bad-token-422", code == 422 and TURNSTILE_MSG in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("POST", "/api/auth/forgot-password", {"email": "test@shortsage.dev", "turnstile_token": "good-token"})
        check("api-forgot-good-token-200", code == 200 and "pin" in (body.get("methods") or []), f"{code} {body}")

        # Partial save: site key alone is accepted; check still needs both.
        code, body = req("PATCH", "/api/admin/security/turnstile", {"site_key": "test-site-key-2"}, hdrs, fwd=None)
        check("api-admin-patch-site-only-200", code == 200 and body.get("configured") is True, f"{code} {body}")
        code, body = req("GET", "/api/auth/turnstile/site-key")
        check("api-site-key-updated", code == 200 and body.get("site_key") == "test-site-key-2", f"{code} {body}")

        print("== api: admin on/off switch ==")
        # Fresh buckets: the configured phase already used 3 of the
        # 5 login attempts allowed per IP per 5 minutes.
        code, body = req("POST", "/api/admin/rate-limits/reset", headers=hdrs, fwd=None)
        check("api-toggle-rate-reset", code == 200, f"{code} {body}")
        code, body = req("GET", "/api/admin/security/turnstile", headers=hdrs, fwd=None)
        check("api-toggle-default-enabled", code == 200 and body.get("enabled") is True, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/security/turnstile", {"enabled": False}, hdrs, fwd=None)
        check("api-toggle-off-200", code == 200 and body.get("enabled") is False, f"{code} {body}")
        code, body = req("GET", "/api/auth/turnstile/site-key")
        check("api-toggle-off-site-key-null", code == 200 and body.get("site_key") is None, f"{code} {body}")
        code, body = req("POST", "/api/auth/login", {"email": "test@shortsage.dev", "password": "Str0ng!Pass9x"})
        check("api-toggle-off-login-no-token-501", code == 501, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/security/turnstile", {"enabled": True}, hdrs, fwd=None)
        check("api-toggle-on-200", code == 200 and body.get("enabled") is True, f"{code} {body}")
        code, body = req("GET", "/api/auth/turnstile/site-key")
        check("api-toggle-on-site-key-returns-key", code == 200 and body.get("site_key") == "test-site-key-2", f"{code} {body}")
        code, body = req("POST", "/api/auth/login", {"email": "test@shortsage.dev", "password": "Str0ng!Pass9x"})
        check("api-toggle-on-login-no-token-422", code == 422 and TURNSTILE_MSG in str(body.get("detail", "")), f"{code} {body}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        fake_srv.shutdown()
        fake_srv.server_close()
        restore_files(saved_files)
        os.environ.pop("TURNSTILE_SITEVERIFY_URL", None)

    print(f"\nTurnstile tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
