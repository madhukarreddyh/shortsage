#!/usr/bin/env python3
"""B7 (tests 23-25): regression suites + frontend screenshots/recording.

Test 23 runs the existing auth-related suites that support running
against staging (each spawns its own uvicorn on its own port with a
temp data dir; none touches port 8000 or the live project). Tests
24-25 need the merged frontend on :3000: if it is not serving the
new /handrika/anticheat page, they are reported PENDING-FRONTEND.
Staging backend :8001 only.
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anticheat_bcommon import (  # noqa: E402
    Reporter, call, ddl_status, login, make_user)

R = Reporter("B7 - regression + frontend")
ALL_EXIST, DDL_EV = ddl_status()
R.check("precondition: DDL state", "PASS" if ALL_EXIST else "BLOCKED", DDL_EV)

BACKEND_DIR = "/home/hatch/workspace/shortwave/backend"
VENV_PY = "/home/hatch/workspace/shortwave/backend/.venv/bin/python"

# --- B7-23: existing auth-related suites, one at a time --------------------
SUITES_23 = [
    # (file, what it covers, timeout seconds)
    ("test_no_verification_signup.py", "signup issues immediate session when verification off", 300),
    ("test_auth_gate.py", "sign-in gate: 401 without identity, 200 with", 600),
    ("test_device_fingerprint.py", "fingerprint is primary device id; unbind clears", 600),
    ("test_admin_login.py", "admin login incl. lockout behaviour", 600),
    ("test_auth_token_cache.py", "token verification cache", 600),
    ("test_admin_users.py", "admin users dashboard incl. ban status", 600),
    ("test_notifications.py", "admin/user notifications", 600),
    ("test_offers.py", "launch offers / months-free", 600),
]
for fname, what, timeout in SUITES_23:
    t0 = time.time()
    try:
        p = subprocess.run(
            [VENV_PY, os.path.join("tests", fname)],
            cwd=BACKEND_DIR, capture_output=True, text=True, timeout=timeout)
        tail = (p.stdout + p.stderr).strip().splitlines()[-6:]
        ok = p.returncode == 0
        R.check(f"B7-23 {fname} ({what})",
                "PASS" if ok else "FAIL",
                f"rc={p.returncode} in {time.time() - t0:.0f}s; tail: {' | '.join(tail)[:500]}")
    except subprocess.TimeoutExpired:
        R.check(f"B7-23 {fname} ({what})", "FAIL",
                f"timed out after {timeout}s")

# Light HTTP probes for areas with no quick suite here: a signed-in
# user can still reach projects / billing / referrals endpoints.
st, body, user, pw = make_user(701, device="b7-probe-device")
s, sess, _ = login(user, pw, device="b7-probe-device")
token = sess.get("access_token") if isinstance(sess, dict) else None
AUTH = {"Authorization": f"Bearer {token}"} if token else {}
probes = {}
for name, method, path in [
        ("projects list", "GET", "/api/projects"),
        ("billing subscription", "GET", "/api/billing/subscription"),
        ("billing credits", "GET", "/api/billing/credits"),
        ("referrals mine", "GET", "/api/referrals/me"),
        ("devices mine", "GET", "/api/devices/me")]:
    try:
        code, _, _ = call(method, path, headers=AUTH)
        probes[name] = code
    except Exception as e:  # noqa: BLE001
        probes[name] = f"ERR {e}"
print("B7-23 signed-in probes:", probes, flush=True)
ok_probes = all(isinstance(v, int) and v < 500 for v in probes.values())
R.check("B7-23 signed-in probes (projects/billing/credits/referrals/devices reachable)",
        "PASS" if ok_probes and token else "FAIL",
        f"user={user} token={'yes' if token else 'no'} probes={probes}. "
        f"Uploads/payments/publishing full suites (render/combine/payment suites) were NOT run: "
        f"they are multi-minute render/payment suites and are owned by the regression coordinator's "
        f"full run; this test covers the auth-adjacent surface + endpoint reachability only.")

# --- B7-24 / B7-25: frontend on :3001 --------------------------------------
s, _, _ = call("GET", "/handrika/anticheat", base="http://127.0.0.1:3000",
               timeout=10)
print(f"B7-24/25 frontend :3000 /handrika/anticheat -> {s}", flush=True)
if s == 0:
    detail = "nothing listening on 127.0.0.1:3000 (frontend worker still building/restarting it after the runtime restart)"
else:
    detail = f"frontend answered HTTP {s} on /handrika/anticheat"
R.check("B7-24 screenshots of /handrika/anticheat + login/locked/suspended/banned at 360/768/1280px, dark+light",
        "PENDING",
        f"PENDING-FRONTEND: {detail}. Screenshots need the merged frontend on :3000 serving the "
        f"new page; Playwright scripts live in ~/workspace/pwcheck/ (headless-shell chromium, --no-sandbox).")
R.check("B7-25 screen recording / step log: attack fails, owner logs in, admin bans, banned screen, admin unbans, login works",
        "PENDING",
        f"PENDING-FRONTEND: {detail}. The API-level steps are covered by B1/B5 (all BLOCKED-ON-DDL "
        f"for the ban/suspension states); the visual recording needs the frontend.")

R.finish()
