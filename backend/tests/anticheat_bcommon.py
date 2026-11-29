#!/usr/bin/env python3
"""Shared helpers for the ShortSage anti-cheat B1-B7 test scripts.

Merged backend on :8001 ONLY (TEST project): http://127.0.0.1:8001. Never port 8000, never
the live Supabase project. Keys are read at runtime only and never
printed or written anywhere except the in-memory dict.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8001"
BASE2 = "http://127.0.0.1:8002"
TMP = "/home/hatch/workspace/.tmp/anticheat-test"
COOKIE_FILE = os.path.join(TMP, "staging-admin-cookie.txt")
PW_FILE = os.path.join(TMP, "staging-admin-password.txt")
ENV_FILE = os.path.join(TMP, "supabase_test.env")
ADMIN_EMAIL = "madhukarreddy1237@gmail.com"
TEST_TABLES = ["points_events", "login_attempts", "account_locks",
               "device_blocks", "flags", "suspensions", "bans",
               "security_audit_log"]

# Verdicts: PASS / FAIL / BLOCKED (BLOCKED = assertion depends on a
# Supabase row that cannot exist because the DDL has not run yet) /
# PENDING (needs the staging frontend on :3001, not yet serving).
# Fail-open behaviour is NEVER recorded as PASS.


def call(method, path, body=None, headers=None, cookie=None, base=BASE,
         timeout=30):
    req = urllib.request.Request(base + path, method=method)
    data = json.dumps(body).encode() if body is not None else None
    if data:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if cookie:
        req.add_header("Cookie", cookie)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, _json(raw), time.perf_counter() - t0
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, _json(raw), time.perf_counter() - t0
    except Exception as e:  # noqa: BLE001 - transport failure is data
        return 0, {"transport_error": f"{type(e).__name__}: {e}"}, time.perf_counter() - t0


def _json(raw: bytes):
    try:
        return json.loads(raw or b"{}")
    except Exception:  # noqa: BLE001
        return {"raw": raw[:300].decode("utf-8", "replace")}


def admin_cookie() -> str:
    return open(COOKIE_FILE).read().strip()


def admin_pw() -> str:
    return open(PW_FILE).read().strip()


def load_test_env() -> dict:
    env = {}
    for line in open(ENV_FILE, errors="ignore"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip("'\"")
    return env


_DDL_CACHE = None


def ddl_status():
    """Check all 8 tables exist in the TEST project via REST.
    Returns (all_exist: bool, evidence: str). Never prints keys."""
    global _DDL_CACHE
    if _DDL_CACHE is not None:
        return _DDL_CACHE
    env = load_test_env()
    url = env.get("SUPABASE_URL", "")
    key = env.get("SUPABASE_SERVICE_ROLE_KEY", "")
    results = {}
    for table in TEST_TABLES:
        req = urllib.request.Request(
            f"{url}/rest/v1/{table}?select=*&limit=1",
            headers={"apikey": key, "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                # Do NOT read the body: urllib chokes on chunked
                # error bodies through the egress proxy (IncompleteRead).
                results[table] = resp.status
        except urllib.error.HTTPError as e:
            results[table] = e.code  # body intentionally unread
        except Exception as e:  # noqa: BLE001
            results[table] = f"ERR {type(e).__name__}"
    # Retries for transient transport flakes (egress proxy
    # RemoteDisconnected): a flake is not evidence the table is
    # missing. Up to 3 attempts with backoff — B2 run 2 and B3 run 1
    # both showed BLOCKED on a single flaked probe even though every
    # table worked fine in the same run.
    for _retry in range(3):
        if not any(isinstance(c, str) and c.startswith("ERR")
                   for c in results.values()):
            break
        time.sleep(2 * (_retry + 1))
        for table, code in list(results.items()):
            if isinstance(code, str) and code.startswith("ERR"):
                req = urllib.request.Request(
                    f"{url}/rest/v1/{table}?select=*&limit=1",
                    headers={"apikey": key, "Authorization": f"Bearer {key}"})
                try:
                    with urllib.request.urlopen(req, timeout=20) as resp:
                        results[table] = resp.status
                except urllib.error.HTTPError as e:
                    results[table] = e.code
                except Exception as e:  # noqa: BLE001
                    results[table] = f"ERR {type(e).__name__}"
    missing = [t for t, c in results.items() if c != 200]
    all_exist = not missing
    if all_exist:
        evidence = "all 8 tables exist (REST 200)"
    else:
        evidence = ("DDL MISSING: " + ", ".join(
            f"{t}={results[t]}" for t in missing) +
            " (PGRST205 = table not in schema cache)")
    _DDL_CACHE = (all_exist, evidence)
    return _DDL_CACHE


def reset_rate_limits():
    """Clear the GENERIC in-memory rate-limit buckets (the designed
    ops/test hook POST /api/admin/rate-limits/reset). The login rule
    allows 5 attempts / 300s per identity and then 429s — that is
    the generic limiter, not the anti-cheat lock, and it would mask
    the anti-cheat responses in multi-attempt tests. Returns status."""
    s, b, _ = call("POST", "/api/admin/rate-limits/reset",
                   cookie=admin_cookie())
    return s


def _curl(args, timeout=40):
    import subprocess
    r = subprocess.run(["curl", "-s", "--max-time", str(timeout)] + args,
                       capture_output=True, text=True, timeout=timeout + 10)
    return r.stdout


def admin_api_create_user(email, password):
    """Create a user directly in the TEST Supabase project via the
    Admin API (service key, read at runtime only). Used ONLY when the
    app's register endpoint cannot create the user (GoTrue on the
    test project currently answers 'email rate limit exceeded' /
    'Email address ... is invalid' to /api/auth/register). Returns
    (ok: bool, detail: str)."""
    env = load_test_env()
    body = json.dumps({"email": email, "password": password,
                       "email_confirm": True,
                       "user_metadata": {"name": "Anticheat Test"}})
    out = _curl(["-w", "\nHTTP:%{http_code}", "-X", "POST",
                 "-H", f"apikey: {env['SUPABASE_SERVICE_ROLE_KEY']}",
                 "-H", f"Authorization: Bearer {env['SUPABASE_SERVICE_ROLE_KEY']}",
                 "-H", "Content-Type: application/json",
                 "-d", body,
                 f"{env['SUPABASE_URL']}/auth/v1/admin/users"])
    if "HTTP:200" in out or "HTTP:201" in out:
        return True, "created via Admin API"
    if "email_exists" in out:
        return True, "already exists (reused)"
    return False, out[:200]


def load_staging_dotenv():
    """Load the staging backend .env into this process (module-level
    tests only) so security_store is configured and talks to the real
    TEST Supabase REST endpoints instead of reporting 'not
    configured'. Must run BEFORE importing app.anticheat."""
    from dotenv import load_dotenv
    load_dotenv("/home/hatch/workspace/.tmp/anticheat-test/supabase_test.env",
                override=False)


def make_user(n, device=None, password=None, name="Anticheat Test", email=None):
    """Register anticheat-test-<n>@shortsage.dev (test project only),
    or the explicit email= when given (e.g. the real ShortSage inbox
    for lockout-mail tests).
    Prefers the app's register endpoint; falls back to the Supabase
    Admin API when GoTrue rate-limits / rejects the signup (see
    admin_api_create_user), then sets the recovery PIN via the app's
    own POST /api/user/pin so the PIN-reset path works exactly as
    for a registered user. Returns (status, body, email, password).
    The creation method is recorded on make_user.last_method."""
    email = email or f"anticheat-test-{n}@shortsage.dev"
    password = password or f"AcTest-2026-{n}-Strong!"
    headers = {}
    if device:
        headers["X-Device-Id"] = device
    status, body, _ = call("POST", "/api/auth/register", body={
        "name": name, "email": email, "password": password,
        "pin": "1234", "agreed_to_terms": True}, headers=headers)
    if status == 200:
        make_user.last_method = "register endpoint"
        return status, body, email, password
    ok, detail = admin_api_create_user(email, password)
    if not ok:
        make_user.last_method = f"FAILED both paths ({detail})"
        return status, {"register_error": body, "admin_api": detail}, email, password
    make_user.last_method = f"Admin API ({detail}) — register endpoint answered {status}: {str(body)[:120]}"
    # Reused account? Its PIN is already 1234 from an earlier run, but
    # its password may have been reset by that run (B1-3), so logging
    # in here with the DEFAULT password would FAIL twice and record
    # 2x10 failed-login points against this device (B1-4 measured 45
    # instead of 25 that way). Probe the PIN first: a 200 means the
    # PIN is already set, so skip the login loop entirely.
    pin_ok = False
    vs, _, _ = call("POST", "/api/auth/verify-pin",
                    body={"email": email, "pin": "1234"})
    if vs == 200:
        pin_ok = True
        make_user.last_method += "; PIN already set (reused account, probe)"
    else:
        # PIN (register would have set it) + first login binds the device.
        # The set-pin result is CHECKED: a silent failure here breaks the
        # PIN-reset tests downstream, so retry once with a fresh login.
        for _attempt in range(2):
            s, sess, _ = login(email, password, device=device)
            token = sess.get("access_token") if isinstance(sess, dict) else None
            if token:
                ps, _, _ = call("POST", "/api/user/pin", body={"new_pin": "1234"},
                                headers={"Authorization": f"Bearer {token}"})
                if ps == 200:
                    pin_ok = True
                    break
    make_user.last_method += f"; PIN set={'yes' if pin_ok else 'NO — verify-pin/reset tests will fail'}"
    return 200, {"detail": "created via Admin API fallback"}, email, password


make_user.last_method = "not called yet"


def login(email, password, device=None, ip=None, fingerprint=None):
    headers = {}
    if device:
        headers["X-Device-Id"] = device
    if ip:
        headers["X-Forwarded-For"] = ip
    body = {"email": email, "password": password}
    if fingerprint:
        body["device_fingerprint"] = fingerprint
    return call("POST", "/api/auth/login", body=body, headers=headers)


def admin_login(password=None, device=None, ip=None):
    headers = {}
    if device:
        headers["X-Device-Id"] = device
    if ip:
        headers["X-Forwarded-For"] = ip
    return call("POST", "/api/admin/login", body={
        "email": ADMIN_EMAIL,
        "password": password if password is not None else admin_pw()},
        headers=headers)


def admin_get(path, cookie=None):
    return call("GET", path, cookie=cookie or admin_cookie())


def admin_post(path, body=None, cookie=None):
    return call("POST", path, body=body, cookie=cookie or admin_cookie())


class Reporter:
    def __init__(self, title):
        self.title = title
        self.rows = []

    def check(self, name, verdict, evidence=""):
        assert verdict in ("PASS", "FAIL", "BLOCKED", "PENDING"), verdict
        self.rows.append((name, verdict, str(evidence)[:600]))
        print(f"[{verdict}] {name} | {str(evidence)[:300]}", flush=True)

    def finish(self):
        print()
        print(f"== {self.title} ==")
        for name, verdict, evidence in self.rows:
            print(f"  {verdict:7} {name}: {evidence}")
        fails = [r for r in self.rows if r[1] == "FAIL"]
        blocked = [r for r in self.rows if r[1] == "BLOCKED"]
        pending = [r for r in self.rows if r[1] == "PENDING"]
        passed = [r for r in self.rows if r[1] == "PASS"]
        print(f"PASS={len(passed)} FAIL={len(fails)} BLOCKED={len(blocked)} PENDING={len(pending)}")
        sys.exit(1 if fails else 0)
