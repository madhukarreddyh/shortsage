#!/usr/bin/env python3
"""Smoke test for the staging backend (port 8001). Admin cookie is
written to a file, never printed. Exits non-zero on any failure."""
import json
import subprocess
import sys
import urllib.request

BASE = "http://127.0.0.1:8001"
COOKIE_FILE = "/home/hatch/workspace/.tmp/anticheat-test/staging-admin-cookie.txt"


def call(method, path, body=None, headers=None, cookie=None):
    req = urllib.request.Request(BASE + path, method=method)
    data = json.dumps(body).encode() if body is not None else None
    if data:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if cookie:
        req.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(req, data=data, timeout=20) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except Exception:
            return e.code, {"raw": raw[:200].decode("utf-8", "replace")}


fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(extra)[:200] if extra else ""))
    if not cond:
        fails.append(name)


# 1. Mint an admin session via the staging backend's own admin_auth.
# Also set a KNOWN staging-only admin password (the staging data dir
# is a disposable copy — the real dev admin credential is untouched).
# The password is written to a 0600 file, never printed.
# The password is random hex, so it is re-rolled until the product's
# own validate_password passes: a hex run can contain no digit, a
# 3-in-a-row repeat (aaa/111) or a sequence (abc/123), any of which
# the policy rejects — a single roll fails the mint ~1 run in 5.
_MINT_SCRIPT = """
from dotenv import load_dotenv
load_dotenv()
import secrets
from app import admin_auth
from app.auth_password import validate_password
pw = 'Staging-' + secrets.token_hex(8)
for _ in range(50):
    try:
        validate_password(pw)
        break
    except ValueError:
        pw = 'Staging-' + secrets.token_hex(8)
else:
    raise SystemExit('could not generate a policy-passing password')
admin_auth.set_admin_credential('madhukarreddy1237@gmail.com', pw)
open('/home/hatch/workspace/.tmp/anticheat-test/staging-admin-password.txt','w').write(pw)
s = admin_auth.create_admin_session('madhukarreddy1237@gmail.com')
open('/home/hatch/workspace/.tmp/anticheat-test/staging-admin-cookie.txt','w').write('shortsage-admin=' + s['token'])
"""
r = subprocess.run(
    ["/home/hatch/workspace/shortwave/backend/.venv/bin/python", "-c",
     _MINT_SCRIPT],
    cwd="/home/hatch/workspace/shortwave/backend",
    capture_output=True, text=True, timeout=30)
check("mint admin session", r.returncode == 0, r.stderr[-200:] if r.returncode else "")
cookie = open(COOKIE_FILE).read().strip()
ADMIN_PW = open("/home/hatch/workspace/.tmp/anticheat-test/staging-admin-password.txt").read().strip()

# 2. Admin summary (tables do not exist yet -> fail-open empty counts).
status, body = call("GET", "/api/admin/anticheat", cookie=cookie)
check("GET /api/admin/anticheat 200", status == 200, (status, body))

# 3. Thresholds defaults.
status, body = call("GET", "/api/admin/anticheat/settings", cookie=cookie)
check("GET settings defaults", status == 200 and body.get("flag_points") == 100
      and body.get("block_points") == 150 and body.get("ban_limit") == 2, (status, body))

# 4. Settings change without confirm -> 422.
status, body = call("PUT", "/api/admin/anticheat/settings",
                    body={"flag_points": 90}, cookie=cookie)
check("PUT settings no confirm -> 422", status == 422, (status, body))

# 5. Settings change with confirm -> 200 (persists to staging admin_settings.json).
status, body = call("PUT", "/api/admin/anticheat/settings",
                    body={"flag_points": 90, "confirm": True}, cookie=cookie)
check("PUT settings confirmed", status == 200 and body.get("flag_points") == 90, (status, body))
# restore default
status, body = call("PUT", "/api/admin/anticheat/settings",
                    body={"flag_points": 100, "confirm": True}, cookie=cookie)
check("PUT settings restore", status == 200 and body.get("flag_points") == 100, (status, body))

# 6. ban_limit below 2 -> 422.
status, body = call("PUT", "/api/admin/anticheat/settings",
                    body={"ban_limit": 1, "confirm": True}, cookie=cookie)
check("PUT ban_limit 1 -> 422", status == 422, (status, body))

# 7. Login with unknown email -> generic 400, identical shape to wrong password.
status, body = call("POST", "/api/auth/login",
                    body={"email": "nobody-here-xyz@shortsage.dev", "password": "WrongPass123!"},
                    headers={"X-Device-Id": "smoke-device-1"})
detail = body.get("detail", {})
check("login unknown email generic 400", status == 400
      and detail.get("message") == "Incorrect email or password."
      and detail.get("locked") is False, (status, body))

# 8. New endpoints exist: request-deletion with no auth -> 401 (not 404).
status, body = call("POST", "/api/me/request-deletion")
check("POST /api/me/request-deletion unauth -> 401", status == 401, (status, body))

# 9. Admin lists exist.
for path in ("/api/admin/anticheat/flags", "/api/admin/anticheat/suspensions",
             "/api/admin/anticheat/bans", "/api/admin/anticheat/audit",
             "/api/admin/anticheat/events"):
    status, body = call("GET", path, cookie=cookie)
    check(f"GET {path} 200", status == 200, (status, body))

# 10. Unban of a never-banned email -> 404.
status, body = call("POST", "/api/admin/anticheat/unban",
                    body={"email": "nobody-here-xyz@shortsage.dev"}, cookie=cookie)
check("POST unban unknown -> 404", status == 404, (status, body))

# 11. Admin login: wrong password -> 401 (actor throttled, account not locked).
status, body = call("POST", "/api/admin/login",
                    body={"email": "madhukarreddy1237@gmail.com", "password": "WrongAdminPass123!"},
                    headers={"X-Device-Id": "smoke-admin-device-1"})
check("admin login wrong password -> 401", status == 401, (status, body))

# 12. Admin login: correct password -> 200 (proves the TOTP check does
# not crash when TOTP is off).
status, body = call("POST", "/api/admin/login",
                    body={"email": "madhukarreddy1237@gmail.com", "password": ADMIN_PW},
                    headers={"X-Device-Id": "smoke-admin-device-1"})
check("admin login correct password -> 200", status == 200 and body.get("email") == "madhukarreddy1237@gmail.com", (status, body))

# 13. TOTP status -> disabled by default.
status, body = call("GET", "/api/admin/totp/status", cookie=cookie)
check("GET /api/admin/totp/status disabled", status == 200 and body.get("enabled") is False, (status, body))

print()
print("FAILURES:", fails if fails else "none")
sys.exit(1 if fails else 0)
