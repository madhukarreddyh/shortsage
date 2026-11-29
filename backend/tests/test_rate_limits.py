"""Rate-limit tests for ShortSage (stdlib only — run with the backend venv).

Starts a fresh uvicorn on port 8123 with ADMIN_TOKEN=test123, then
exercises every rule past its limit and checks for HTTP 429 + a numeric
Retry-After header. Distinct X-Forwarded-For IPs isolate each section
(the limiter reads CF-Connecting-IP, then X-Forwarded-For, then the
socket address), and the admin reset endpoint clears the live buckets
between sections. The saved rate_limits.json is restored to its
defaults at the end — the test never leaves the config changed.

Run:  backend/.venv/bin/python backend/tests/test_rate_limits.py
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

ROOT = Path(__file__).resolve().parent.parent  # backend/
BASE = "http://127.0.0.1:8123"
# All admin calls carry the SAME X-Forwarded-For, so per-IP rate
# limits apply to one identity for the whole run.
# All admin calls carry the SAME X-Forwarded-For, so per-IP rate
# limits apply to one identity for the whole run. Admin auth is
# cookie-only (D1): ADMIN gains the session cookie from admin_login()
# once the server is up — never an X-Admin-Token header.
ADMIN = {"X-Forwarded-For": "203.0.113.254"}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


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

STRONG_PASSWORD = "ShortSage@7391"  # passes the strong policy (no 123 run)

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
    h.setdefault("X-User-Email", "test@shortsage.dev")
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            # Starlette lowercases header names on the wire; normalise
            # here so lookups are case-insensitive (fetch Headers.get
            # is case-insensitive too, so the frontend is unaffected).
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def admin_reset(ip: str = "203.0.113.254") -> None:
    status, _, _ = req("POST", "/api/admin/rate-limits/reset", headers={**ADMIN, "X-Forwarded-For": ip})
    assert status == 200, f"admin reset failed: {status}"








def main() -> int:
    # NOTE: Supabase is deliberately NOT blanked here — the login checks
    # expect bad credentials to reach real Supabase auth (400), not the
    # 501 "auth not configured" the blanked servers return.
    tmpdir = tempfile.mkdtemp(prefix="rate_limits_admin_")
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1",
               SHORTSAGE_ADMIN_DATA_DIR=tmpdir,
               SHORTSAGE_ADMIN_CREDENTIALS_JSON=_admin_credential_json(),
               # Hermetic email + auth-methods stores (2026-11-26):
               # without these the test server reads the LIVE
               # backend/data smtp_secret.json + SMTP settings and the
               # resend check's first 3 calls return 200 (a real SMTP
               # send attempt) instead of the expected 501.
               SHORTSAGE_EMAIL_DATA_DIR=tmpdir,
               SHORTSAGE_AUTH_METHODS_DATA_DIR=tmpdir)
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", "8123", "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        # Wait for the server (health is never rate-limited).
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


        # --- 1. Admin GET: 401 without token, 200 + defaults with it ---
        print("1. Admin rate-limits endpoint")
        admin_reset()
        status, _, _ = req("GET", "/api/admin/rate-limits")
        check("admin GET without token -> 401", status == 401, f"got {status}")
        status, _, text = req("GET", "/api/admin/rate-limits", headers=ADMIN)
        cfg = body_json(text).get("rules", {})
        check("admin GET with cookie -> 200", status == 200, f"got {status}")
        check("login limit is 5", cfg.get("login", {}).get("limit") == 5, str(cfg.get("login")))
        check("general per-plan creator is 120",
              cfg.get("general", {}).get("per_plan", {}).get("creator") == 120,
              str(cfg.get("general", {}).get("per_plan")))
        check("forgot-password limit is 3", cfg.get("forgot-password", {}).get("limit") == 3)

        # --- 2. Login: 5 attempts pass (real Supabase 400 "invalid
        # credentials"), 6th -> 429 + Retry-After ---
        # Auth is real Supabase now (was a 501 stub): a login for a
        # nonexistent user returns 400 from Supabase. The limiter still
        # counts every attempt, so the 6th is OUR 429, not Supabase's.
        print("2. Login 5/5min then lock")
        admin_reset()
        ip = "203.0.113.11"
        # Fresh identity per run: this section does 5 real failed
        # logins, each worth 10 anti-cheat points, and the points
        # persist in the LIVE anticheat state — a fixed email re-blocks
        # (score 100 -> 403 before Supabase is reached) after ~2 runs.
        # A timestamped email + device id keeps the section hermetic
        # without changing what it verifies (5 attempts -> 429 + lock
        # on the 6th).
        stamp = int(time.time())
        email = f"ratelimit-login-{stamp}@example.com"
        device = {"X-Device-Id": f"rl-login-device-{stamp}", "X-Forwarded-For": ip}
        statuses = [req("POST", "/api/auth/login", {"email": email, "password": STRONG_PASSWORD}, device)[0]
                    for _ in range(5)]
        check("first 5 logins reach real Supabase auth (400)", all(s == 400 for s in statuses), str(statuses))
        status, headers, text = req("POST", "/api/auth/login", {"email": email, "password": STRONG_PASSWORD}, device)
        check("6th login -> 429", status == 429, f"got {status}: {text[:120]}")
        check("6th login has numeric Retry-After",
              headers.get("retry-after", "").isdigit() and int(headers["retry-after"]) > 0,
              str(headers.get("retry-after")))
        check("6th login mentions lock", "locked" in text.lower(), text[:120])
        check("6th login has X-RateLimit-Remaining: 0",
              headers.get("x-ratelimit-remaining") == "0", str(headers.get("x-ratelimit-remaining")))

        # --- 3. Register: 3 per 10 min, 4th -> 429 ---
        # A weak password is used on purpose: it fails the local
        # strength validator with 422 BEFORE any Supabase call, so
        # this section is deterministic and never creates a real
        # Supabase user. The limiter is middleware — it counts the
        # request regardless of the handler's 422 — so the 4th
        # attempt is still OUR 429.
        print("3. Register 3/10min")
        admin_reset()
        ip = "203.0.113.12"
        statuses = []
        for i in range(4):
            s, _, _ = req("POST", "/api/auth/register",
                          {"name": "Test", "email": f"rl-reg-{i}@example.com", "password": "weak", "agreed_to_terms": True},
                          {"X-Device-Id": f"22222222-2222-4222-8222-22222222222{i}", "X-Forwarded-For": ip})
            statuses.append(s)
        check("first 3 registers fail local validation (422)", statuses[:3] == [422, 422, 422], str(statuses))
        check("4th register -> 429", statuses[3] == 429, str(statuses))

        # --- 4. Forgot password: 3/hour, 4th -> 429 ---
        print("4. Forgot password 3/hour")
        admin_reset()
        ip = "203.0.113.13"
        # Fresh email per run: the password-reset module ALSO enforces
        # 3/hour per email in a FILE-backed store
        # (backend/data/password_reset_codes.json) that survives server
        # restarts and is NOT cleared by the admin reset endpoint — a
        # fixed email would stay 429'd for an hour after the first run.
        email = f"rl-forgot-{int(time.time())}@example.com"
        statuses = [req("POST", "/api/auth/forgot-password", {"email": email}, {"X-Forwarded-For": ip})[0]
                    for _ in range(4)]
        # PIN recovery is ON by default, so the handler falls back to a
        # PIN-only 200 when the email send cannot go out (that fallback
        # is the designed behaviour — email failures must never block
        # PIN recovery). In a no-PIN env it would be 501/502. Either way
        # the request REACHED the handler (not rate-limited) — that is
        # what this section asserts: first 3 pass the limiter, 4th is 429.
        check("first 3 forgot-password reach handler (200 PIN fallback / 501 / 502)",
              all(s in (200, 501, 502) for s in statuses[:3]), str(statuses))
        status, headers, _ = req("POST", "/api/auth/forgot-password", {"email": email}, {"X-Forwarded-For": ip})
        check("4th forgot-password -> 429", status == 429, f"got {status}")
        check("4th forgot-password Retry-After is ~3600",
              headers.get("retry-after", "").isdigit() and 3500 <= int(headers["retry-after"]) <= 3600,
              str(headers.get("retry-after")))

        # --- 5. Verify reset code: 5 wrong, 6th -> 429 ---
        print("5. Verify reset code 5 attempts")
        admin_reset()
        ip = "203.0.113.14"
        email = "rl-verify@example.com"
        statuses = [req("POST", "/api/auth/verify-reset-code", {"email": email, "code": "000000"},
                        {"X-Forwarded-For": ip})[0] for _ in range(5)]
        check("first 5 wrong codes -> 400", all(s == 400 for s in statuses), str(statuses))
        status, headers, _ = req("POST", "/api/auth/verify-reset-code", {"email": email, "code": "000000"},
                                 {"X-Forwarded-For": ip})
        check("6th wrong code -> 429", status == 429, f"got {status}")
        check("6th wrong code has Retry-After", headers.get("retry-after", "").isdigit(),
              str(headers.get("retry-after")))

        # --- 6. Verify-email resend: 3/hour, 4th -> 429 ---
        print("6. Verify-email resend 3/hour")
        admin_reset()
        ip = "203.0.113.15"
        email = "rl-resend@example.com"
        statuses = [req("POST", "/api/auth/send-verification", {"email": email}, {"X-Forwarded-For": ip})[0]
                    for _ in range(4)]
        # Same as forgot-password above: 501 with no SMTP configured,
        # honest 502 when SMTP is configured but the send fails.
        check("first 3 resends reach handler (501 no-SMTP / 502 send failed)",
              all(s in (501, 502) for s in statuses[:3]), str(statuses))
        check("4th resend -> 429", statuses[3] == 429, str(statuses))

        # --- 7. Password strength: 30/min, 31st -> 429 ---
        print("7. Password strength 30/min")
        admin_reset()
        ip = "203.0.113.16"
        statuses = [req("POST", "/api/auth/password-strength", {"password": STRONG_PASSWORD},
                        {"X-Forwarded-For": ip})[0] for _ in range(31)]
        check("first 30 strength checks -> 200", all(s == 200 for s in statuses[:30]),
              str(statuses[:30]))
        check("31st strength check -> 429", statuses[30] == 429, str(statuses[30]))

        # --- 8. General API burst (Starter 60/min) ---
        print("8. General API burst, Starter 60/min")
        admin_reset()
        ip = "203.0.113.17"
        statuses = [req("GET", "/api/plans", headers={"X-Forwarded-For": ip})[0] for _ in range(61)]
        check("first 60 plans reads -> 200", all(s == 200 for s in statuses[:60]),
              f"non-200 in first 60: {[s for s in statuses[:60] if s != 200][:3]}")
        status, headers, _ = req("GET", "/api/plans", headers={"X-Forwarded-For": ip})
        check("61st plans read -> 429", status == 429, f"got {status}")
        check("429 carries X-RateLimit-Limit: 60", headers.get("x-ratelimit-limit") == "60",
              str(headers.get("x-ratelimit-limit")))

        # --- 9. Forged plan header is IGNORED (2026-11-27 fix) ---
        # The general rule's limit comes from the server-owned
        # subscription of the VERIFIED identity — never from the
        # X-Plan-Slug header. With no Bearer token there is no
        # verified identity, so even X-Plan-Slug: creator/enterprise
        # gets the anonymous Starter 60/min. (Per-plan limits via a
        # real Bearer token are proven in
        # test_rate_limit_plan_resolution.py.)
        print("9. Forged X-Plan-Slug header ignored")
        admin_reset()
        ip = "203.0.113.18"
        headers = {"X-Forwarded-For": ip, "X-Plan-Slug": "creator"}
        statuses = [req("GET", "/api/plans", headers=headers)[0] for _ in range(61)]
        check("forged creator header: first 60 plans reads -> 200",
              all(s == 200 for s in statuses[:60]),
              f"non-200 in first 60: {[s for s in statuses[:60] if s != 200][:3]}")
        status, headers_out, _ = req("GET", "/api/plans", headers=headers)
        check("forged creator header: 61st plans read -> 429", status == 429, f"got {status}")
        check("forged creator header: 429 carries X-RateLimit-Limit: 60",
              headers_out.get("x-ratelimit-limit") == "60", str(headers_out.get("x-ratelimit-limit")))
        ip2 = "203.0.113.181"
        headers2 = {"X-Forwarded-For": ip2, "X-Plan-Slug": "enterprise",
                    "X-User-Email": "someone-else@example.com"}
        statuses2 = [req("GET", "/api/plans", headers=headers2)[0] for _ in range(61)]
        check("forged enterprise header + foreign email: first 60 -> 200",
              all(s == 200 for s in statuses2[:60]),
              f"non-200 in first 60: {[s for s in statuses2[:60] if s != 200][:3]}")
        status2, _, _ = req("GET", "/api/plans", headers=headers2)
        check("forged enterprise header + foreign email: 61st -> 429",
              status2 == 429, f"got {status2}")

        # --- 10. Admin PATCH changes a limit and it takes effect ---
        print("10. Admin PATCH changes login limit to 2")
        admin_reset()
        status, _, text = req("PATCH", "/api/admin/rate-limits",
                              {"rules": {"login": {"limit": 2}}}, ADMIN)
        check("PATCH login limit -> 200", status == 200, f"got {status}: {text[:120]}")
        check("PATCH response shows limit 2",
              body_json(text).get("rules", {}).get("login", {}).get("limit") == 2, text[:200])
        ip = "203.0.113.19"
        # Timestamped email, like section 2: failed logins accrue
        # anti-cheat points in the LIVE anticheat state, and the
        # fixed address re-blocks (403) after ~2 runs.
        email = f"rl-patched-{int(time.time())}@example.com"
        device = {"X-Device-Id": "33333333-3333-4333-8333-333333333333", "X-Forwarded-For": ip}
        s1 = req("POST", "/api/auth/login", {"email": email, "password": STRONG_PASSWORD}, device)[0]
        s2 = req("POST", "/api/auth/login", {"email": email, "password": STRONG_PASSWORD}, device)[0]
        s3 = req("POST", "/api/auth/login", {"email": email, "password": STRONG_PASSWORD}, device)[0]
        check("with limit 2: first 2 logins pass (real Supabase 400)", (s1, s2) == (400, 400), f"{s1} {s2}")
        check("with limit 2: 3rd login -> 429", s3 == 429, f"got {s3}")
        status, _, _ = req("PATCH", "/api/admin/rate-limits", {"rules": {"login": {"limit": 5}}}, ADMIN)
        check("restore login limit to 5 -> 200", status == 200, f"got {status}")
        status, _, _ = req("PATCH", "/api/admin/rate-limits",
                           {"rules": {"no-such-rule": {"limit": 1}}}, ADMIN)
        check("PATCH unknown rule -> 422", status == 422, f"got {status}")
        status, _, _ = req("PATCH", "/api/admin/rate-limits",
                           {"rules": {"login": {"limit": 0}}}, ADMIN)
        check("PATCH limit 0 -> 422", status == 422, f"got {status}")
        status, _, _ = req("PATCH", "/api/admin/rate-limits",
                           {"rules": {"login": {"limit": 3}}})
        check("PATCH without token -> 401", status == 401, f"got {status}")
        status, _, _ = req("POST", "/api/admin/rate-limits/reset")
        check("reset without token -> 401", status == 401, f"got {status}")

        # --- 11. Disabled rule lets traffic through ---
        print("11. Disabled rule is not enforced")
        admin_reset()
        status, _, _ = req("PATCH", "/api/admin/rate-limits",
                           {"rules": {"register": {"enabled": False}}}, ADMIN)
        check("disable register rule -> 200", status == 200, f"got {status}")
        # Weak password again: 422 before any Supabase call, so the
        # disabled rule is proven without creating real users.
        ip = "203.0.113.20"
        statuses = []
        for i in range(4):
            s, _, _ = req("POST", "/api/auth/register",
                          {"name": "Test", "email": f"rl-dis-{i}@example.com", "password": "weak", "agreed_to_terms": True},
                          {"X-Device-Id": f"44444444-4444-4444-8444-44444444444{i}", "X-Forwarded-For": ip})
            statuses.append(s)
        check("4 registers pass with rule disabled (422, no limiter)", statuses == [422, 422, 422, 422], str(statuses))
        status, _, _ = req("PATCH", "/api/admin/rate-limits",
                           {"rules": {"register": {"enabled": True}}}, ADMIN)
        check("re-enable register rule -> 200", status == 200, f"got {status}")

        # --- 12. Health is never limited ---
        print("12. Health endpoint exempt")
        statuses = [req("GET", "/api/health")[0] for _ in range(70)]
        check("70 health checks all 200", all(s == 200 for s in statuses),
              f"non-200: {[s for s in statuses if s != 200][:3]}")

        # --- Restore + verify saved config is back to defaults ---
        admin_reset()
        status, _, text = req("GET", "/api/admin/rate-limits", headers=ADMIN)
        cfg = body_json(text).get("rules", {})
        check("saved login limit restored to 5", cfg.get("login", {}).get("limit") == 5,
              str(cfg.get("login")))
        check("saved register rule re-enabled", cfg.get("register", {}).get("enabled") is True,
              str(cfg.get("register")))
        check("saved general per-plan creator still 120",
              cfg.get("general", {}).get("per_plan", {}).get("creator") == 120)

        print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed.")
        if FAILURES:
            print("FAILURES:")
            for f in FAILURES:
                print(f"  - {f}")
            return 1
        print("ALL GREEN")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
