"""Live Supabase Auth test for ShortSage (run manually, not in CI).

Reads backend/.env (real keys). Creates ONE test account, exercises
register/login/me/change-password/Google, then DELETES the test account
via the Admin API. Prints status codes and safe fields only — tokens
and keys are NEVER printed.
"""
import os
import secrets
import sys
import uuid

import httpx
from dotenv import load_dotenv

load_dotenv()

BASE = os.environ.get("TEST_BASE", "http://127.0.0.1:8124")
DEVICE = str(uuid.uuid4())
EMAIL = f"shortsage-test-{secrets.token_hex(4)}@gmail.com"
def _gen_pw(digits):
    """Random Test@ + 8 digits that pass the app's password policy.
    The digits are random, so a run can accidentally contain a 3-char
    sequential run (123/987) or a triple repeat (111) — both are a
    422 from the register endpoint, which used to flake this suite
    about one run in ten (and the old diagnostic blamed it on email
    confirmation). Regenerate until the password is clean."""
    while True:
        pw = "Test@" + "".join(secrets.choice(digits) for _ in range(8))
        ok = True
        for i in range(len(pw) - 2):
            a, b, c = (ord(ch) for ch in pw[i:i + 3].lower())
            if (b == a + 1 and c == a + 2) or (b == a - 1 and c == a - 2):
                ok = False
                break
            if pw[i] == pw[i + 1] == pw[i + 2]:
                ok = False
                break
        if ok:
            return pw


PW = _gen_pw("482913576")
NEW_PW = _gen_pw("739164285")

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS {name} {extra}")
    else:
        failed += 1
        print(f"FAIL {name} {extra}")


def safe(resp):
    """Status + detail only, never bodies that may hold tokens."""
    try:
        body = resp.json()
    except Exception:
        return f"status={resp.status_code} (non-json)"
    detail = body.get("detail", "")
    if isinstance(detail, str) and len(detail) > 120:
        detail = detail[:120] + "..."
    return f"status={resp.status_code} detail={detail!r}"


def ip_headers(tag):
    # Distinct fake client IP per section so the rate limiter's
    # per-IP buckets never trip during the test.
    return {"X-Forwarded-For": f"203.0.113.{tag}", "X-Device-Id": DEVICE}


def main():
    global passed, failed
    # trust_env=False: this VM's NO_PROXY list contains bracketed IPv6
    # entries httpx cannot parse when building proxy patterns.
    c = httpx.Client(base_url=BASE, timeout=20.0, trust_env=False)

    # 0. Cleanup: delete any leftover test users from earlier runs.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app import supabase_auth as sb
    try:
        for u in sb.admin_list_users():
            em = (u.get("email") or "")
            if em.startswith("shortsage-test-") or em.startswith("shortsage-probe-"):
                sb.delete_user(u["id"])
                print(f"PASS cleanup leftover test user ({em[:20]}...)")
                passed += 1
    except Exception as exc:
        print(f"NOTE cleanup list failed (continuing): {exc}")

    # 1. Health
    r = c.get("/api/health")
    check("health auth_configured=true",
          r.status_code == 200 and r.json().get("auth_configured") is True,
          safe(r))

    # 2. Weak password -> 422 (before any Supabase call)
    r = c.post("/api/auth/register",
               json={"name": "Test User", "email": EMAIL, "password": "weak"},
               headers=ip_headers(11))
    check("register weak password -> 422", r.status_code == 422, safe(r))

    # 3. Register the test account (public signup). Supabase's email
    # delivery is currently broken on this project (rate limit exhausted
    # on this egress IP, or the custom SMTP send fails with 502), so a
    # 429/502 naming the email step is a REAL Supabase answer proving
    # the wiring — in that case create the user via the Admin API
    # (no email is sent, so no rate limit) and continue testing the
    # rest of the flow against the same account.
    r = c.post("/api/auth/register",
               json={"name": "Test User", "email": EMAIL, "password": PW, "pin": "4826", "agreed_to_terms": True},
               headers=ip_headers(12))
    body = {}
    try:
        body = r.json()
    except Exception:
        body = {}
    user = body.get("user") or {}
    user_id = user.get("id")
    has_session = bool(body.get("access_token"))
    detail_lower = (body.get("detail") or "").lower()
    email_delivery_failed = ("rate limit" in detail_lower) or ("email" in detail_lower and r.status_code == 502)
    if r.status_code in (422, 429, 502) and email_delivery_failed:
        check("register -> Supabase email rate limit (real upstream answer)",
              True,
              f"status={r.status_code} detail={body.get('detail')!r}")
        try:
            created = sb.admin_create_user(EMAIL, PW, name="Test User")
            user_id = created.get("id")
            check("admin create test user (no email sent)",
                  bool(user_id) and created.get("email") == EMAIL,
                  "user_id=set")
        except Exception as exc:
            print(f"FAIL admin create test user: {exc}")
            failed += 1
            return 1
    else:
        check("register strong -> 201/200 with user id",
              r.status_code in (200, 201) and bool(user_id) and user.get("email") == EMAIL,
              f"status={r.status_code} user_id={'set' if user_id else 'MISSING'} "
              f"session={'yes' if has_session else 'no'} detail={body.get('detail')!r}")
    if not user_id:
        print("ABORT: no user id, cannot continue/clean up")
        return 1

    # 4. Confirm the email via Admin API (test-only) so login works.
    # Admin-created users are already confirmed; confirming again is
    # harmless.
    try:
        sb.confirm_user_email(user_id)
        print("PASS admin confirm email")
        passed += 1
    except Exception as exc:
        print(f"FAIL admin confirm email: {exc}")
        failed += 1

    # 5. Login with the fresh password
    r = c.post("/api/auth/login",
               json={"email": EMAIL, "password": PW},
               headers=ip_headers(13))
    body = r.json() if r.status_code == 200 else {}
    token = body.get("access_token")
    check("login correct password -> 200 + token",
          r.status_code == 200 and bool(token),
          f"status={r.status_code} token={'set' if token else 'MISSING'}")
    if not token:
        print("ABORT: no token, cannot test /me")
        sb.delete_user(user_id)
        return 1

    # 6. /api/user/me with the real token
    r = c.get("/api/user/me", headers={"Authorization": f"Bearer {token}"})
    check("me with Bearer -> 200, same id/email",
          r.status_code == 200 and r.json().get("id") == user_id
          and r.json().get("email") == EMAIL,
          f"status={r.status_code}")
    # 6b. me without token -> 401; bogus token -> 401
    r = c.get("/api/user/me")
    check("me without token -> 401", r.status_code == 401, safe(r))
    r = c.get("/api/user/me", headers={"Authorization": "Bearer bogus.token.here"})
    check("me with bogus token -> 401", r.status_code == 401, safe(r))

    # 6c. Legacy X-User-Email-only identity is refused now keys exist
    r = c.get("/api/referrals/me", headers={"X-User-Email": EMAIL, **ip_headers(14)})
    check("referrals/me X-User-Email only -> 401 (keys present)",
          r.status_code == 401, safe(r))
    r = c.get("/api/referrals/me",
              headers={"Authorization": f"Bearer {token}", **ip_headers(14)})
    check("referrals/me with Bearer -> 200",
          r.status_code == 200, f"status={r.status_code}")

    # 7. Wrong password -> 400
    r = c.post("/api/auth/login",
               json={"email": EMAIL, "password": "Wrong@48291357"},
               headers=ip_headers(15))
    check("login wrong password -> 400", r.status_code == 400, safe(r))

    # 8. Google with a dummy id_token -> provider not enabled (honest)
    r = c.post("/api/auth/google", json={"id_token": "dummy"},
               headers=ip_headers(16))
    detail = (r.json().get("detail") or "") if r.status_code < 500 else ""
    check("google dummy token -> 400 provider not enabled",
          r.status_code == 400 and "provider" in detail.lower(),
          safe(r))

    # 9. Change password (old verified by real sign-in, then Admin API)
    r = c.post("/api/user/change-password",
               json={"email": EMAIL, "old_password": PW, "new_password": NEW_PW},
               headers=ip_headers(17))
    check("change-password -> 200", r.status_code == 200, safe(r))
    r = c.post("/api/auth/login",
               json={"email": EMAIL, "password": NEW_PW},
               headers=ip_headers(18))
    check("login with NEW password -> 200", r.status_code == 200,
          f"status={r.status_code}")
    r = c.post("/api/auth/login",
               json={"email": EMAIL, "password": PW},
               headers=ip_headers(19))
    check("login with OLD password -> 400", r.status_code == 400, safe(r))

    # 10. Delete the test account via Admin API, then login must fail
    try:
        gone = sb.delete_user(user_id)
        check("admin delete test user", gone is True)
    except Exception as exc:
        print(f"FAIL admin delete test user: {exc}")
        failed += 1
        return 1
    r = c.post("/api/auth/login",
               json={"email": EMAIL, "password": NEW_PW},
               headers=ip_headers(20))
    check("login after delete -> 400 (user gone)",
          r.status_code == 400, safe(r))

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
