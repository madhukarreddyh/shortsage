"""Plan-resolution rate-limit tests for ShortSage (stdlib only).

The bug (2026-11-26): the API rate limiter applied the Starter 60/min
limit keyed on IP to EVERYONE in the browser, because the browser sends
no plan header — so paid users never got their Creator 120/min, Studio
Pro 300/min or Business 1000/min limits. The fix (2026-11-27,
user-approved): the middleware resolves the plan SERVER-SIDE from the
verified identity (Authorization Bearer token -> Supabase user -> the
server-owned subscription). The X-Plan-Slug header is never read, and
X-User-Email never supplies the identity when Supabase is configured.

Proves, against a real Supabase login (the test user signs in for a
real Bearer token — no faked auth):
  (a) Bearer-only requests get Free 60 / Creator 120 / Studio Pro 300 /
      Business 1000 per minute, from the server-side plan alone;
  (b) a forged or missing plan header is ignored (limit still comes
      from the verified identity);
  (c) unauthenticated requests still get the IP-based Starter limit;
  (d) the limit follows the user's CURRENT plan (change it mid-test,
      the limit changes on the very next request — no reset);
  (e) the other limits are unchanged: general flood, login burst,
      admin 30/min, global burst 300/min/IP, upload 5/hour.

Own uvicorn on :8131 with temp data dirs (subscriptions, rate limits,
admin, email, auth-methods, ...) — nothing here touches the live
backend/data/ files or the live dev servers. Supabase is NOT blanked:
the Bearer path is exercised for real. Plans are set server-side with
app.subscriptions.set_plan() in-process (same temp store the server
reads) — never via a header.

Run:  backend/.venv/bin/python backend/tests/test_rate_limit_plan_resolution.py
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

BACKEND = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(BACKEND))

PORT = 8131
BASE = f"http://127.0.0.1:{PORT}"
TEST_USER = "test-user@shortsage.dev"
TEST_USER_PW_FILE = Path("/home/hatch/workspace/pwcheck/.test_user_pw")
ADMIN = {"X-Forwarded-For": "203.0.113.254"}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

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
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode()
    except Exception as e:  # noqa: BLE001 - connection errors fail the check
        return 0, {}, str(e)


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password."""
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
        with urllib.request.urlopen(r, timeout=60) as resp:
            cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def admin_reset() -> None:
    status, _, text = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    assert status == 200, f"admin reset failed: {status}: {text[:200]}"


def user_login() -> str:
    """Real Supabase login as the test user; returns the access token.
    The password is read at runtime from the live-check password file
    (never echoed, never stored anywhere else)."""
    password = TEST_USER_PW_FILE.read_text(encoding="utf-8").strip()
    status, _, text = req("POST", "/api/auth/login",
                          {"email": TEST_USER, "password": password},
                          headers={"X-Forwarded-For": "203.0.113.250"})
    assert status == 200, f"test-user login failed: {status}: {text[:200]}"
    token = body_json(text).get("access_token") or ""
    assert token, f"login returned no access_token: {text[:200]}"
    return token


def burst(n: int, headers: dict, path: str = "/api/recipes") -> list[int]:
    """Fire n GETs with the same headers; return the statuses.
    Probe endpoint is /api/recipes (public, no identity resolution):
    /api/plans would also resolve identity per request (cached since
    the 2026-11-27 token-cache fix, ~0.01 s on hits), but recipes
    keeps the burst a pure rate-limit probe."""
    return [req("GET", path, headers=headers)[0] for _ in range(n)]


def burst_rotating(n: int, base_headers: dict, ips: list[str],
                   path: str = "/api/recipes") -> list[int]:
    """Fire n GETs rotating X-Forwarded-For across ips, so no single IP
    trips the 300/min global burst bucket while the per-user bucket
    accumulates. Returns the statuses."""
    statuses = []
    for i in range(n):
        h = dict(base_headers)
        h["X-Forwarded-For"] = ips[i % len(ips)]
        statuses.append(req("GET", path, headers=h)[0])
    return statuses


# --- server-side plan control (same temp store the server reads) ------
_subs_mod = None


def set_plan_server_side(email: str, plan_slug: str) -> None:
    global _subs_mod
    if _subs_mod is None:
        from app import subscriptions as subs_mod
        _subs_mod = subs_mod
    _subs_mod.set_plan(email, plan_slug)


DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_BRANDKIT_DATA_DIR",
    "SHORTSAGE_CAPTIONS_DATA_DIR", "SHORTSAGE_CONNECTIONS_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RECOVERY_PIN_DATA_DIR", "SHORTSAGE_REFERRALS_DATA_DIR",
    "SHORTSAGE_SIGNED_URLS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_WORKSPACES_DATA_DIR",
    "SHORTSAGE_YOUTUBE_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
]


def main() -> int:
    # NOTE: Supabase is deliberately NOT blanked here — the Bearer
    # path is exercised for real against Supabase Auth.
    tmpdir = tempfile.mkdtemp(prefix="plan_resolution_")
    subs_dir = tempfile.mkdtemp(prefix="plan_resolution_subs_")
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1",
               SHORTSAGE_ADMIN_DATA_DIR=tmpdir,
               SHORTSAGE_ADMIN_CREDENTIALS_JSON=_admin_credential_json(),
               SHORTSAGE_EMAIL_DATA_DIR=tmpdir,
               SHORTSAGE_AUTH_METHODS_DATA_DIR=tmpdir,
               SHORTSAGE_SUBSCRIPTIONS_DATA_DIR=subs_dir,
               SHORTSAGE_RATE_LIMITS_DATA_DIR=tmpdir)
    for var in DATA_DIR_VARS:
        env.setdefault(var, tmpdir)
    env["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = subs_dir
    # Point the in-process subscriptions module at the same temp store
    # the server will read, so set_plan() below is server-side truth.
    os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = subs_dir
    from app import subscriptions as subs_mod
    subs_mod.DATA_DIR = Path(subs_dir)
    subs_mod.STORE_PATH = subs_mod.DATA_DIR / "subscriptions.json"
    subs_mod.AUDIT_PATH = subs_mod.DATA_DIR / "credits_audit.log"
    global _subs_mod
    _subs_mod = subs_mod

    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        for _ in range(60):
            try:
                status, _, _ = req("GET", "/api/health")
                if status == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        else:
            print("FAIL: server did not come up")
            return 1
        if not admin_login():
            print("FAIL: admin cookie login failed")
            return 1
        token = user_login()
        print("setup: real Bearer token obtained for test-user@shortsage.dev")
        bearer = {"Authorization": f"Bearer {token}"}
        return run(bearer)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def run(bearer: dict) -> int:
    # --- (a) Free 60/min via Bearer alone (no plan header at all) ---
    print("(a) Free user: Bearer only, 60/min")
    set_plan_server_side(TEST_USER, "starter")
    admin_reset()
    ip = "203.0.113.31"
    statuses = burst(60, {**bearer, "X-Forwarded-For": ip})
    check("Free/Bearer: first 60 recipes reads -> 200",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, headers, _ = req("GET", "/api/recipes", headers={**bearer, "X-Forwarded-For": ip})
    check("Free/Bearer: 61st -> 429", status == 429, f"got {status}")
    check("Free/Bearer: 429 carries X-RateLimit-Limit: 60",
          status == 429 and headers.get("x-ratelimit-limit") == "60",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")

    # --- (a) Creator 120/min via Bearer alone ---
    print("(a) Creator user: Bearer only, 120/min")
    set_plan_server_side(TEST_USER, "creator")
    admin_reset()
    statuses = burst_rotating(120, bearer, ["203.0.113.32", "203.0.113.33"])
    check("Creator/Bearer: first 120 recipes reads -> 200",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, headers, _ = req("GET", "/api/recipes",
                             headers={**bearer, "X-Forwarded-For": "203.0.113.32"})
    check("Creator/Bearer: 121st -> 429", status == 429, f"got {status}")
    check("Creator/Bearer: 429 carries X-RateLimit-Limit: 120",
          status == 429 and headers.get("x-ratelimit-limit") == "120",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")

    # --- (a) Studio Pro 300/min via Bearer alone ---
    print("(a) Studio Pro user: Bearer only, 300/min")
    set_plan_server_side(TEST_USER, "studio-pro")
    admin_reset()
    statuses = burst_rotating(300, bearer, ["203.0.113.34", "203.0.113.35"])
    check("Studio Pro/Bearer: first 300 recipes reads -> 200",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, headers, _ = req("GET", "/api/recipes",
                             headers={**bearer, "X-Forwarded-For": "203.0.113.34"})
    check("Studio Pro/Bearer: 301st -> 429", status == 429, f"got {status}")
    check("Studio Pro/Bearer: 429 carries X-RateLimit-Limit: 300",
          status == 429 and headers.get("x-ratelimit-limit") == "300",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")

    # --- (a) Business 1000/min via Bearer alone ---
    print("(a) Business user: Bearer only, 1000/min")
    set_plan_server_side(TEST_USER, "enterprise")
    admin_reset()
    ips = [f"203.0.113.{36 + i}" for i in range(5)]
    statuses = burst_rotating(1000, bearer, ips)
    check("Business/Bearer: first 1000 recipes reads -> 200",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, headers, _ = req("GET", "/api/recipes",
                             headers={**bearer, "X-Forwarded-For": ips[0]})
    check("Business/Bearer: 1001st -> 429", status == 429, f"got {status}")
    check("Business/Bearer: 429 carries X-RateLimit-Limit: 1000",
          status == 429 and headers.get("x-ratelimit-limit") == "1000",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")

    # --- (b) Forged / missing plan header is ignored ---
    print("(b) Forged plan header ignored (Bearer user is Starter)")
    set_plan_server_side(TEST_USER, "starter")
    admin_reset()
    forged = {**bearer, "X-Forwarded-For": "203.0.113.41",
              "X-Plan-Slug": "enterprise",
              "X-User-Email": "someone-else@example.com"}
    statuses = burst(60, forged)
    check("forged enterprise header + foreign email: first 60 -> 200",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, headers, _ = req("GET", "/api/recipes", headers=forged)
    check("forged enterprise header + foreign email: 61st -> 429",
          status == 429, f"got {status}")
    check("forged header: 429 carries X-RateLimit-Limit: 60 (not 1000)",
          status == 429 and headers.get("x-ratelimit-limit") == "60",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")

    # --- (c) Unauthenticated: IP-based Starter limit ---
    print("(c) Unauthenticated requests: IP bucket, Starter 60/min")
    admin_reset()
    anon_ip = "203.0.113.42"
    statuses = burst(60, {"X-Forwarded-For": anon_ip})
    check("anonymous: first 60 recipes reads -> 200",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, headers, _ = req("GET", "/api/recipes", headers={"X-Forwarded-For": anon_ip})
    check("anonymous: 61st -> 429", status == 429, f"got {status}")
    check("anonymous: 429 carries X-RateLimit-Limit: 60",
          status == 429 and headers.get("x-ratelimit-limit") == "60",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")
    # No Bearer, but a Creator user's email + enterprise plan header:
    # still anonymous Starter — headers alone buy nothing.
    anon_ip2 = "203.0.113.43"
    set_plan_server_side("creator-user@example.com", "creator")
    anon_forged = {"X-Forwarded-For": anon_ip2,
                   "X-User-Email": "creator-user@example.com",
                   "X-Plan-Slug": "enterprise"}
    statuses = burst(60, anon_forged)
    check("anonymous + Creator email + enterprise header: first 60 -> 200",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, _, _ = req("GET", "/api/recipes", headers=anon_forged)
    check("anonymous + Creator email + enterprise header: 61st -> 429",
          status == 429, f"got {status}")

    # --- (d) The limit follows the CURRENT plan (no reset) ---
    print("(d) Plan change mid-test updates the limit immediately")
    set_plan_server_side(TEST_USER, "creator")
    admin_reset()
    ips_d = ["203.0.113.44", "203.0.113.45"]
    statuses = burst_rotating(100, bearer, ips_d)
    check("plan-change: 100 Creator reads -> 200 (limit 120)",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    set_plan_server_side(TEST_USER, "studio-pro")  # no reset
    statuses = burst_rotating(200, bearer, ips_d)
    check("plan-change: after upgrade to Studio Pro, 200 more -> 200 (limit 300)",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, _, _ = req("GET", "/api/recipes",
                       headers={**bearer, "X-Forwarded-For": ips_d[0]})
    check("plan-change: 301st request (300 used) -> 429", status == 429, f"got {status}")
    set_plan_server_side(TEST_USER, "starter")  # downgrade, no reset
    status, headers, _ = req("GET", "/api/recipes",
                             headers={**bearer, "X-Forwarded-For": "203.0.113.46"})
    check("plan-change: after downgrade to Starter, next request -> 429 (300 used >= 60)",
          status == 429, f"got {status}")
    check("plan-change: downgrade 429 carries X-RateLimit-Limit: 60",
          status == 429 and headers.get("x-ratelimit-limit") == "60",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")

    # --- (e) Unchanged limits: login burst, admin, global burst, upload ---
    print("(e) Login burst unchanged (5 pass, 6th 429)")
    admin_reset()
    ip_login = "203.0.113.51"
    stamp = int(time.time())
    login_email = f"planres-login-{stamp}@example.com"
    login_statuses = []
    for _ in range(6):
        s, _, _ = req("POST", "/api/auth/login",
                      {"email": login_email, "password": "Wrong!234567890"},
                      headers={"X-Forwarded-For": ip_login})
        login_statuses.append(s)
    check("login burst: first 5 are not 429, 6th is 429",
          all(s != 429 for s in login_statuses[:5]) and login_statuses[5] == 429,
          f"statuses: {login_statuses}")

    print("(e) Admin 30/min unchanged")
    admin_reset()
    ip_admin = "203.0.113.52"
    admin_statuses = []
    for _ in range(31):
        s, _, _ = req("GET", "/api/admin/rate-limits",
                      headers={**ADMIN, "X-Forwarded-For": ip_admin})
        admin_statuses.append(s)
    check("admin: first 30 admin reads -> 200",
          all(s == 200 for s in admin_statuses[:30]),
          f"non-200: {[s for s in admin_statuses[:30] if s != 200][:3]}")
    check("admin: 31st admin read -> 429", admin_statuses[30] == 429,
          f"got {admin_statuses[30]}")

    print("(e) Global burst 300/min/IP unchanged")
    set_plan_server_side(TEST_USER, "enterprise")
    admin_reset()
    ip_burst = "203.0.113.53"
    statuses = burst(300, {**bearer, "X-Forwarded-For": ip_burst})
    check("global burst: Business user, 300 from one IP -> 200 (general limit 1000)",
          all(s == 200 for s in statuses),
          f"non-200: {[s for s in statuses if s != 200][:3]}")
    status, headers, _ = req("GET", "/api/recipes",
                             headers={**bearer, "X-Forwarded-For": ip_burst})
    check("global burst: 301st from the same IP -> 429", status == 429, f"got {status}")
    check("global burst: 429 carries X-RateLimit-Limit: 300",
          status == 429 and headers.get("x-ratelimit-limit") == "300",
          f"status={status} limit={headers.get('x-ratelimit-limit')}")

    print("(e) Upload 5/hour unchanged")
    admin_reset()
    ip_up = "203.0.113.54"
    up_statuses = []
    for _ in range(6):
        s, _, _ = req("POST", "/api/upload", body={},
                      headers={"X-Forwarded-For": ip_up})
        up_statuses.append(s)
    # The first 5 reach the handler (not rate-limited); only the 6th
    # must be the limiter's 429. Handler status is not asserted.
    check("upload: first 5 initiations are not 429",
          all(s != 429 for s in up_statuses[:5]), f"statuses: {up_statuses}")
    check("upload: 6th initiation -> 429", up_statuses[5] == 429,
          f"got {up_statuses[5]}")

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed.")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
