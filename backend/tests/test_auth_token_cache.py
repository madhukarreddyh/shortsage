"""Token-verification cache tests for ShortSage (stdlib only).

The problem (2026-11-27): every authenticated API request paid
0.9–1.5 s because supabase_auth.get_user(token) did a synchronous
HTTP round-trip to Supabase (GET /auth/v1/user) on EVERY call, with
no cache. The fix (user-approved 2026-11-27): a successful
verification is cached for 60 s in supabase_auth (SHA-256 of the
token -> public user), and every identity resolver
(main._identity_email, main._signed_in_email, api_v1._identity_email,
GET /api/user/me) plus the rate-limits middleware share that ONE
cache — the middleware's own private cache was removed so the TTL
has a single source of truth.

Proves, with a real Supabase login (no faked auth):
  in-process (exact Supabase call counts via a counting _client):
  (a) a cache hit makes NO second Supabase HTTP call;
  (b) an expired entry re-verifies (TTL honoured);
  (c) a different token does not collide;
  (d) a failed verification is NOT cached (next request re-verifies,
      still 401s);
  (e) _signed_in_email is cached and still returns None for a bad token;
  (f) the cache is bounded (fill past max, no crash, still correct);
      also: a caller mutating the returned user dict cannot corrupt
      the cached entry.
  live, against the suite's own uvicorn on :8132 (temp data dirs):
  (g) authenticated endpoints are fast on cache hits;
  (h) a ban issued while the token is cached 403s the very next
      request (the cache covers token->email ONLY, never the ban
      decision — _enforce_not_banned still runs every request);
  (i) a bad token still 401s immediately, twice in a row.
  live, against a second uvicorn on :8133 with Supabase keys blanked:
  (j) the local-dev X-User-Email fallback behaves exactly as before
      (200 with the header, 501 with a Bearer token).

Own uvicorn servers with temp data dirs — nothing here touches the
live backend/data/ files or the live dev servers. Supabase is NOT
blanked for the main server: the Bearer token is exercised for real.

Run:  backend/.venv/bin/python backend/tests/test_auth_token_cache.py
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

PORT = 8132
BASE = f"http://127.0.0.1:{PORT}"
FALLBACK_PORT = 8133
FALLBACK_BASE = f"http://127.0.0.1:{FALLBACK_PORT}"
TEST_USER = "test-user@shortsage.dev"
TEST_USER_PW_FILE = Path("/home/hatch/workspace/pwcheck/.test_user_pw")
ADMIN = {"X-Forwarded-For": "203.0.113.254"}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin1234!"

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def req(base: str, method: str, path: str, body: dict | None = None,
        headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(base + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:  # noqa: BLE001 - connection errors fail the check
        return 0, str(e)


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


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


def start_server(port: int, tmpdir: str, extra_env: dict | None = None):
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1",
               SHORTSAGE_ADMIN_DATA_DIR=tmpdir,
               SHORTSAGE_ADMIN_CREDENTIALS_JSON=_admin_credential_json(),
               SHORTSAGE_EMAIL_DATA_DIR=tmpdir,
               SHORTSAGE_AUTH_METHODS_DATA_DIR=tmpdir,
               SHORTSAGE_SUBSCRIPTIONS_DATA_DIR=tmpdir,
               SHORTSAGE_RATE_LIMITS_DATA_DIR=tmpdir)
    for var in DATA_DIR_VARS:
        env.setdefault(var, tmpdir)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(port), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(60):
        status, _ = req(base, "GET", "/api/health")
        if status == 200:
            return proc
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError(f"server on :{port} did not come up")


def admin_login(base: str) -> bool:
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(base + "/api/admin/login", data=data, method="POST",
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


def user_login() -> str:
    """Real Supabase login as the test user; returns the access token.
    The password is read at runtime from the live-check password file
    (never echoed, never stored anywhere else)."""
    password = TEST_USER_PW_FILE.read_text(encoding="utf-8").strip()
    status, text = req(BASE, "POST", "/api/auth/login",
                       {"email": TEST_USER, "password": password},
                       headers={"X-Forwarded-For": "203.0.113.250"})
    assert status == 200, f"test-user login failed: {status}: {text[:200]}"
    token = body_json(text).get("access_token") or ""
    assert token, "login returned no access_token"
    return token


def run_in_process(token1: str, token2: str) -> None:
    """Exact Supabase call counts: wrap supabase_auth._client so every
    real HTTP round-trip is counted, then exercise get_user_cached and
    main._signed_in_email in-process."""
    print("(a)–(f) in-process cache checks (counting real Supabase calls)")
    import app.supabase_auth as sa
    from app.main import _signed_in_email

    assert sa.configured(), "Supabase keys not configured in the test process"
    orig_client = sa._client
    calls = {"n": 0}

    def counting_client():
        calls["n"] += 1
        return orig_client()

    sa._client = counting_client
    try:
        sa.clear_token_cache()
        # (a) cache hit makes NO second Supabase call.
        u1 = sa.get_user_cached(token1)
        check("(a) first verification returns the test user",
              (u1.get("email") or "").lower() == TEST_USER, f"got {u1.get('email')}")
        check("(a) first verification cost exactly 1 Supabase call",
              calls["n"] == 1, f"calls={calls['n']}")
        u1b = sa.get_user_cached(token1)
        check("(a) cache hit returns the same user",
              (u1b.get("email") or "").lower() == TEST_USER, f"got {u1b.get('email')}")
        check("(a) cache hit made NO second Supabase call",
              calls["n"] == 1, f"calls={calls['n']}")

        # (c) a different token does not collide.
        check("(c) two logins gave distinct tokens", token1 != token2)
        u2 = sa.get_user_cached(token2)
        check("(c) second token verifies to the same user",
              (u2.get("email") or "").lower() == TEST_USER, f"got {u2.get('email')}")
        check("(c) second token cost exactly 1 more Supabase call",
              calls["n"] == 2, f"calls={calls['n']}")
        sa.get_user_cached(token1)
        check("(c) first token is still a cache hit after the second",
              calls["n"] == 2, f"calls={calls['n']}")

        # Caller-mutation guard: the cached entry cannot be corrupted.
        u1c = sa.get_user_cached(token1)
        u1c["email"] = "tampered@example.com"
        u1d = sa.get_user_cached(token1)
        check("(a) mutating a returned dict does not corrupt the cache",
              (u1d.get("email") or "").lower() == TEST_USER, f"got {u1d.get('email')}")
        check("(a) corruption check cost no Supabase call",
              calls["n"] == 2, f"calls={calls['n']}")

        # (b) expiry re-verifies: shorten the TTL in-process only.
        old_ttl = sa._TOKEN_CACHE_TTL_SECONDS
        sa._TOKEN_CACHE_TTL_SECONDS = 0.05
        try:
            sa.clear_token_cache()
            sa.get_user_cached(token1)
            check("(b) re-verification after clear costs 1 call",
                  calls["n"] == 3, f"calls={calls['n']}")
            time.sleep(0.12)
            sa.get_user_cached(token1)
            check("(b) expired entry re-verifies (TTL honoured)",
                  calls["n"] == 4, f"calls={calls['n']}")
            sa.get_user_cached(token1)
            check("(b) fresh entry after re-verify is a hit again",
                  calls["n"] == 4, f"calls={calls['n']}")
        finally:
            sa._TOKEN_CACHE_TTL_SECONDS = old_ttl
            sa.clear_token_cache()

        # (d) a failed verification is NOT cached.
        before = calls["n"]
        for attempt in range(2):
            try:
                sa.get_user_cached("definitely-not-a-real-token")
                check(f"(d) fake token attempt {attempt + 1} raises 401", False, "no error raised")
            except sa.SupabaseAuthError as e:
                check(f"(d) fake token attempt {attempt + 1} raises 401", e.status == 401,
                      f"status={e.status}")
        check("(d) failed verification re-verified (not cached)",
              calls["n"] == before + 2, f"calls={calls['n']}, before={before}")

        # (e) _signed_in_email is cached and still returns None for a bad token.
        sa.clear_token_cache()
        before = calls["n"]
        e1 = _signed_in_email(f"Bearer {token1}")
        check("(e) _signed_in_email returns the test user",
              (e1 or "").lower() == TEST_USER, f"got {e1}")
        check("(e) _signed_in_email first call verified once",
              calls["n"] == before + 1, f"calls={calls['n']}, before={before}")
        e1b = _signed_in_email(f"Bearer {token1}")
        check("(e) _signed_in_email second call is a cache hit",
              (e1b or "").lower() == TEST_USER and calls["n"] == before + 1,
              f"got {e1b}, calls={calls['n']}")
        e_bad = _signed_in_email("Bearer definitely-not-a-real-token")
        check("(e) _signed_in_email returns None for a bad token", e_bad is None, f"got {e_bad}")
        check("(e) bad token through _signed_in_email cost a call",
              calls["n"] == before + 2, f"calls={calls['n']}")
        e_bad2 = _signed_in_email("Bearer definitely-not-a-real-token")
        check("(e) bad token is NOT cached (re-verified, still None)",
              e_bad2 is None and calls["n"] == before + 3,
              f"got {e_bad2}, calls={calls['n']}")

        # (f) the cache is bounded: fill past max, no crash, still correct.
        old_max = sa._TOKEN_CACHE_MAX
        sa._TOKEN_CACHE_MAX = 5
        try:
            sa.clear_token_cache()
            import time as _time
            for i in range(5):
                sa._token_cache[f"{i:064x}"] = (
                    {"id": f"fake-{i}", "email": f"fake{i}@example.com"},
                    _time.time() + 60.0)
            check("(f) cache filled to the test max", len(sa._token_cache) == 5,
                  f"len={len(sa._token_cache)}")
            before = calls["n"]
            u = sa.get_user_cached(token1)
            check("(f) verification still works with a full cache",
                  (u.get("email") or "").lower() == TEST_USER, f"got {u.get('email')}")
            check("(f) full cache cleared on overflow, bounded after store",
                  len(sa._token_cache) <= 5, f"len={len(sa._token_cache)}")
            check("(f) full cache cost exactly 1 verification",
                  calls["n"] == before + 1, f"calls={calls['n']}, before={before}")
        finally:
            sa._TOKEN_CACHE_MAX = old_max
            sa.clear_token_cache()
    finally:
        sa._client = orig_client


def run_live(token: str) -> None:
    print("(g)–(i) live-server checks on :8132")
    bearer = {"Authorization": f"Bearer {token}"}
    # (g) authenticated endpoints are fast on cache hits.
    status, _ = req(BASE, "GET", "/api/me/storage", headers=bearer)
    check("(g) warm-up /api/me/storage -> 200", status == 200, f"got {status}")
    fast = []
    for _ in range(3):
        t0 = time.perf_counter()
        status, _ = req(BASE, "GET", "/api/me/storage", headers=bearer)
        fast.append((status, time.perf_counter() - t0))
    check("(g) cached /api/me/storage calls all 200",
          all(s == 200 for s, _ in fast), f"got {[s for s, _ in fast]}")
    check("(g) cached /api/me/storage calls all under 0.5 s",
          all(dt < 0.5 for _, dt in fast), f"times={[round(dt, 3) for _, dt in fast]}")
    t0 = time.perf_counter()
    status, _ = req(BASE, "GET", "/api/plans", headers=bearer)
    dt = time.perf_counter() - t0
    check("(g) cached /api/plans -> 200 under 0.5 s",
          status == 200 and dt < 0.5, f"status={status} time={dt:.3f}s")

    # (h) a ban issued while the token is cached 403s the next request.
    status, text = req(BASE, "POST", f"/api/admin/users/{TEST_USER}/ban",
                       {"reason": "token-cache test ban"}, headers=ADMIN)
    check("(h) admin ban endpoint -> 200", status == 200, f"got {status}: {text[:200]}")
    status, _ = req(BASE, "GET", "/api/me/storage", headers=bearer)
    check("(h) banned user 403s on the very next request (cache does not mask the ban)",
          status == 403, f"got {status}")
    status, text = req(BASE, "POST", f"/api/admin/users/{TEST_USER}/unban", headers=ADMIN)
    check("(h) admin unban endpoint -> 200", status == 200, f"got {status}: {text[:200]}")
    status, _ = req(BASE, "GET", "/api/me/storage", headers=bearer)
    check("(h) unbanned user is 200 again", status == 200, f"got {status}")

    # (i) a bad token still 401s immediately, twice in a row.
    bad = {"Authorization": "Bearer definitely-not-a-real-token"}
    s1, _ = req(BASE, "GET", "/api/me/storage", headers=bad)
    s2, _ = req(BASE, "GET", "/api/me/storage", headers=bad)
    check("(i) bad token 401s on the first request", s1 == 401, f"got {s1}")
    check("(i) bad token 401s again immediately (failures are not cached)", s2 == 401, f"got {s2}")


def run_fallback() -> None:
    print("(j) local-dev fallback checks on :8133 (Supabase keys blanked)")
    status, _ = req(FALLBACK_BASE, "GET", "/api/me/storage",
                    headers={"X-User-Email": TEST_USER})
    check("(j) X-User-Email fallback -> 200 with keys unconfigured",
          status == 200, f"got {status}")
    status, _ = req(FALLBACK_BASE, "GET", "/api/me/storage",
                    headers={"Authorization": "Bearer anything"})
    check("(j) Bearer token with keys unconfigured -> 501",
          status == 501, f"got {status}")
    status, _ = req(FALLBACK_BASE, "GET", "/api/me/storage")
    check("(j) no identity at all with keys unconfigured -> 401",
          status == 401, f"got {status}")


def main() -> int:
    # NOTE: Supabase is deliberately NOT blanked for the main server —
    # the Bearer token is exercised for real against Supabase Auth.
    tmpdir = tempfile.mkdtemp(prefix="auth_token_cache_")
    fallback_tmpdir = tempfile.mkdtemp(prefix="auth_token_cache_fallback_")
    # The in-process imports below read these env vars at import time.
    for var in DATA_DIR_VARS:
        os.environ.setdefault(var, tmpdir)

    proc = None
    fallback_proc = None
    try:
        proc = start_server(PORT, tmpdir)
        if not admin_login(BASE):
            print("FAIL: admin cookie login failed")
            return 1
        token1 = user_login()
        token2 = user_login()
        if token1 == token2:
            # Supabase JWTs carry a second-precision iat: two logins in
            # the same second can mint the identical token. Wait for the
            # next second so the collision test uses distinct tokens.
            time.sleep(1.2)
            token2 = user_login()
        print(f"setup: two distinct real Bearer tokens obtained "
              f"(same user, len {len(token1)}/{len(token2)})")
        run_in_process(token1, token2)
        run_live(token1)
        fallback_proc = start_server(
            FALLBACK_PORT, fallback_tmpdir,
            {"SUPABASE_URL": "", "SUPABASE_ANON_KEY": "", "SUPABASE_SERVICE_KEY": ""})
        run_fallback()
    finally:
        for p in (proc, fallback_proc):
            if p is not None:
                p.terminate()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p.kill()
    print(f"\nAuth token cache tests: {CHECKS - len(FAILURES)} passed, {len(FAILURES)} failed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
