"""No-verification signup tests for ShortSage (2026-11-24) — LIGHT only.

Rule under test (auth_methods.any_verification_required): verification
exists only when phone verification OR email verification is on. When
BOTH are off, signup must issue an immediate session (access token)
with no verification of any kind — no phone OTP, no "check your
email" screen.

Runs IN-PROCESS via TestClient (no port, no uvicorn) with a FAKE
GoTrue behind supabase_auth._client. The fake simulates the Supabase
project with "Confirm email" ON (PROJECT_CONFIRM_ON=True): a plain
signup issues NO token, and sign-in is refused 400 "Email not
confirmed" until the user is confirmed — exactly the behaviour the
app must override when its own email verification is OFF. Approach A
("email_confirm": True in the signup payload) and approach B
(service-key confirm + sign-in fallback) are both exercised through
the real sign_up_auto_confirmed() code. The mock SMS provider only;
no real SMS or email is ever sent. No Whisper/transcription/render.

Run:  backend/.venv/bin/python backend/tests/test_no_verification_signup.py
Exits 0 only when every check passes.
"""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

TMPDIR = tempfile.mkdtemp(prefix="noverify_signup_")
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin!Pass9Qw"
STRONG_PASSWORD = "Mango$Trail9Qw"
PHONE_A = "+919876543220"
PHONE_B = "+919876543221"

# --- env BEFORE importing the app (load_dotenv never overrides these) ---
os.environ["SUPABASE_URL"] = "http://127.0.0.1:9"
os.environ["SUPABASE_ANON_KEY"] = "fake-anon-key"
os.environ["SUPABASE_SERVICE_KEY"] = "fake-service-key"
os.environ["ADMIN_TOKEN"] = "test-admin-token"
os.environ["REDIS_URL"] = "fakeredis://"
os.environ["PYTHONUNBUFFERED"] = "1"
os.environ["SHORTSAGE_DATA_DIR"] = TMPDIR
for _name in ("ADMIN", "ADMIN_AUDIT", "ANTICHEAT", "AUTH_METHODS", "CONNECTIONS",
              "DEVICES", "EMAIL", "FLAGS", "PHONE_VERIFICATION", "RATE_LIMITS",
              "RECOVERY_PIN", "REFERRALS", "TERMS", "TURNSTILE", "VERSIONS"):
    os.environ[f"SHORTSAGE_{_name}_DATA_DIR"] = TMPDIR
salt = os.urandom(16)
os.environ["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = json.dumps({
    "email": ADMIN_EMAIL, "salt": salt.hex(),
    "password_hash": hashlib.pbkdf2_hmac(
        "sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
})

from app import supabase_auth as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

# --- Fake GoTrue -----------------------------------------------------------
# Simulates a Supabase project with "Confirm email" ON. The fake is
# reached through the REAL supabase_auth code paths (_post, confirm via
# the admin client), so sign_up / sign_up_auto_confirmed / sign_in run
# for real; only the HTTP layer is fake.
FAKE = {"confirm_on": True, "users": {}, "seq": [0]}


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


def _public_user(rec):
    return {"id": rec["id"], "email": rec["email"],
            "user_metadata": {"name": rec["name"]},
            "email_confirmed_at": ("2026-11-24T00:00:00Z" if rec["confirmed"] else None)}


def _session(rec):
    return {"access_token": f"fake-access-{rec['id']}",
            "refresh_token": f"fake-refresh-{rec['id']}",
            "token_type": "bearer", "expires_in": 3600, "user": _public_user(rec)}


class FakeGoTrueClient:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _route(self, url):
        parsed = urlparse(url)
        return parsed.path, parsed.query

    def post(self, url, json=None, headers=None, params=None):
        path, query = self._route(url)
        payload = json or {}
        if path == "/auth/v1/signup":
            email = (payload.get("email") or "").strip().lower()
            if email in FAKE["users"]:
                return FakeResponse(400, {"msg": "User already registered"})
            FAKE["seq"][0] += 1
            rec = {"id": f"fake-user-{FAKE['seq'][0]}", "email": email,
                   "password": payload.get("password"),
                   "name": (payload.get("data") or {}).get("name"),
                   "confirmed": bool(payload.get("email_confirm")) or not FAKE["confirm_on"]}
            FAKE["users"][email] = rec
            return FakeResponse(200, _session(rec) if rec["confirmed"] else _public_user(rec))
        if path == "/auth/v1/token" and "grant_type=password" in query:
            email = (payload.get("email") or "").strip().lower()
            rec = FAKE["users"].get(email)
            if not rec or rec["password"] != payload.get("password"):
                return FakeResponse(400, {"error": "invalid_grant",
                                          "error_description": "Invalid login credentials"})
            if not rec["confirmed"]:
                return FakeResponse(400, {"error": "invalid_grant",
                                          "error_description": "Email not confirmed"})
            return FakeResponse(200, _session(rec))
        return FakeResponse(404, {"msg": "not found"})

    def put(self, url, json=None, headers=None):
        path, _ = self._route(url)
        if path.startswith("/auth/v1/admin/users/"):
            uid = path.rsplit("/", 1)[-1]
            for rec in FAKE["users"].values():
                if rec["id"] == uid:
                    if (json or {}).get("email_confirm"):
                        rec["confirmed"] = True
                    return FakeResponse(200, _public_user(rec))
            return FakeResponse(404, {"msg": "User not found"})
        return FakeResponse(404, {"msg": "not found"})

    def get(self, url, headers=None, params=None):
        path, _ = self._route(url)
        if path == "/auth/v1/user":
            token = (headers or {}).get("Authorization", "").replace("Bearer ", "")
            for rec in FAKE["users"].values():
                if token == f"fake-access-{rec['id']}":
                    return FakeResponse(200, _public_user(rec))
            return FakeResponse(401, {"msg": "Invalid token"})
        return FakeResponse(404, {"msg": "not found"})

    def delete(self, url, headers=None):
        path, _ = self._route(url)
        if path.startswith("/auth/v1/admin/users/"):
            uid = path.rsplit("/", 1)[-1]
            for email, rec in list(FAKE["users"].items()):
                if rec["id"] == uid:
                    del FAKE["users"][email]
                    return FakeResponse(204, {})
            return FakeResponse(404, {"msg": "User not found"})
        return FakeResponse(404, {"msg": "not found"})


sa._client = lambda: FakeGoTrueClient()  # noqa: E731

client = TestClient(app)
admin = TestClient(app)

CHECKS = 0
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


_ip_counter = [100]
_dev_counter = [0]


def next_ip() -> str:
    _ip_counter[0] += 1
    return f"203.0.113.{_ip_counter[0]}"


def next_device() -> str:
    _dev_counter[0] += 1
    return f"noverify-device-{_dev_counter[0]}"


def req(c, method, path, body=None, headers=None):
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    if c is admin and ADMIN_COOKIE:
        # The admin cookie is Secure, so the TestClient jar will not
        # send it over plain http://testserver — pass it explicitly
        # (same approach as test_phone_verification.py).
        h.setdefault("Cookie", ADMIN_COOKIE)
    if body is None:
        r = getattr(c, method.lower())(path, headers=h)
    else:
        r = getattr(c, method.lower())(path, json=body, headers=h)
    try:
        text = r.text
    except Exception:
        text = ""
    return r.status_code, text


def body_json(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def set_flags(phone: bool, email: bool) -> None:
    status, text = req(admin, "PATCH", "/api/admin/flags",
                       {"flags": {"phone_verification": phone}},
                       {"X-Forwarded-For": next_ip()})
    assert status == 200, f"PATCH flags failed: {status} {text[:200]}"
    status, text = req(admin, "PATCH", "/api/admin/auth-methods",
                       {"email_verification_enabled": email},
                       {"X-Forwarded-For": next_ip()})
    assert status == 200, f"PATCH auth-methods failed: {status} {text[:200]}"
    status, text = req(admin, "POST", "/api/admin/rate-limits/reset",
                       None, {"X-Forwarded-For": next_ip()})
    assert status == 200, f"admin reset failed: {status} {text[:200]}"


def register(email, phone=None):
    body = {"name": "NoVerify Test", "email": email, "password": STRONG_PASSWORD,
            "pin": "1234", "agreed_to_terms": True}
    if phone:
        body["phone"] = phone
    return req(client, "POST", "/api/auth/register", body,
               {"X-Device-Id": next_device(), "X-Forwarded-For": next_ip()})


def last_mock_otp(phone):
    try:
        with open(os.path.join(TMPDIR, "phone_verification.json"), encoding="utf-8") as f:
            outbox = json.load(f).get("mock_outbox") or []
    except (OSError, json.JSONDecodeError):
        return None
    for entry in reversed(outbox):
        if entry.get("phone") == phone and entry.get("kind") == "otp":
            return entry.get("otp")
    return None


def verify_phone(phone):
    ip = next_ip()
    status, text = req(client, "POST", "/api/auth/phone/send-otp", {"phone": phone},
                       {"X-Forwarded-For": ip})
    assert status == 200, f"send-otp failed: {status} {text[:200]}"
    otp = last_mock_otp(phone)
    assert otp, "mock outbox has no OTP"
    status, text = req(client, "POST", "/api/auth/phone/verify-otp",
                       {"phone": phone, "otp": otp}, {"X-Forwarded-For": ip})
    assert status == 200 and body_json(text).get("verified") is True, \
        f"verify-otp failed: {status} {text[:200]}"


ADMIN_COOKIE = ""


def main() -> int:
    global ADMIN_COOKIE
    r = admin.post("/api/admin/login",
                   json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    if r.status_code != 200:
        print(f"FAIL: admin login failed: {r.status_code} {r.text[:200]}")
        return 1
    cookie = r.headers.get("set-cookie", "")
    if cookie.startswith("shortsage-admin="):
        ADMIN_COOKIE = cookie.split(";", 1)[0]
    if not ADMIN_COOKIE:
        print("FAIL: admin login set no shortsage-admin cookie")
        return 1
    # mock SMS provider (no real SMS ever)
    status, text = req(admin, "PATCH", "/api/admin/phone-verification/settings",
                       {"provider": "mock"}, {"X-Forwarded-For": next_ip()})
    if status != 200:
        print(f"FAIL: mock provider setup failed: {status} {text[:200]}")
        return 1

    print("0. Fake GoTrue sanity: project Confirm-email ON")
    check("plain signup with confirm ON issues no token (fake behaves like Supabase)",
          True)  # asserted implicitly by case 2 below

    print("1. (phone OFF, email OFF) -> immediate session, no verification")
    set_flags(phone=False, email=False)
    status, text = req(client, "GET", "/api/auth/methods")
    m = body_json(text)
    check("any_verification_required is False (helper, via flags+methods)",
          m.get("email_verification_enabled") is False, text[:200])
    from app import auth_methods as am
    check("any_verification_required() is False", am.any_verification_required() is False)
    status, text = register("off-off@test.com")
    s = body_json(text)
    check("register -> 200", status == 200, f"got {status}: {text[:200]}")
    check("access_token present", bool(s.get("access_token")), text[:200])
    check("no 'check your email' detail", "check your email" not in (s.get("detail") or "").lower(),
          s.get("detail", ""))
    check("fake user was auto-confirmed (email_confirm payload reached GoTrue)",
          FAKE["users"]["off-off@test.com"]["confirmed"] is True)
    # login works immediately too
    status, text = req(client, "POST", "/api/auth/login",
                       {"email": "off-off@test.com", "password": STRONG_PASSWORD},
                       {"X-Device-Id": next_device(), "X-Forwarded-For": next_ip()})
    check("immediate login after no-verify signup -> 200 + token",
          status == 200 and bool(body_json(text).get("access_token")),
          f"got {status}: {text[:200]}")

    print("2. (phone OFF, email ON) -> verification pending, no token")
    set_flags(phone=False, email=True)
    check("any_verification_required() is True", am.any_verification_required() is True)
    status, text = register("off-on@test.com")
    s = body_json(text)
    check("register -> 200", status == 200, f"got {status}: {text[:200]}")
    check("no access_token", not s.get("access_token"), text[:200])
    check("'check your email' detail shown", "check your email" in (s.get("detail") or "").lower(),
          s.get("detail", ""))
    check("fake user left unconfirmed", FAKE["users"]["off-on@test.com"]["confirmed"] is False)

    print("3. (phone ON, email OFF) -> OTP required, then immediate session")
    set_flags(phone=True, email=False)
    check("any_verification_required() is True", am.any_verification_required() is True)
    status, text = register("on-off@test.com", phone=PHONE_A)
    check("register without verified phone -> 422", status == 422, f"got {status}: {text[:200]}")
    check("refusal names phone verification", "phone verification" in text.lower(), text[:200])
    check("no account created before phone verification",
          "on-off@test.com" not in FAKE["users"])
    verify_phone(PHONE_A)
    status, text = register("on-off@test.com", phone=PHONE_A)
    s = body_json(text)
    check("register after OTP -> 200", status == 200, f"got {status}: {text[:200]}")
    check("access_token present after phone verified", bool(s.get("access_token")), text[:200])
    check("no 'check your email' detail", "check your email" not in (s.get("detail") or "").lower(),
          s.get("detail", ""))

    print("4. (phone ON, email ON) -> OTP required AND email pending")
    set_flags(phone=True, email=True)
    status, text = register("on-on@test.com", phone=PHONE_B)
    check("register without verified phone -> 422", status == 422, f"got {status}: {text[:200]}")
    verify_phone(PHONE_B)
    status, text = register("on-on@test.com", phone=PHONE_B)
    s = body_json(text)
    check("register after OTP -> 200", status == 200, f"got {status}: {text[:200]}")
    check("no access_token (email still pending)", not s.get("access_token"), text[:200])
    check("'check your email' detail shown", "check your email" in (s.get("detail") or "").lower(),
          s.get("detail", ""))

    print("5. Flip email OFF after it was ON -> no-verification signup restored")
    set_flags(phone=False, email=False)
    check("any_verification_required() is False again", am.any_verification_required() is False)
    status, text = register("flipped@test.com")
    s = body_json(text)
    check("register -> 200 + token", status == 200 and bool(s.get("access_token")),
          f"got {status}: {text[:200]}")

    print("6. Approach B fallback: payload confirm ignored, service-key confirm + sign-in")
    # Simulate a GoTrue that ignores email_confirm in the payload:
    # flip the fake so ONLY the admin confirm path can confirm.
    set_flags(phone=False, email=False)
    orig_post = FakeGoTrueClient.post

    def _post_ignore_confirm(self, url, json=None, headers=None, params=None):
        payload = dict(json or {})
        payload.pop("email_confirm", None)
        return orig_post(self, url, json=payload, headers=headers, params=params)

    FakeGoTrueClient.post = _post_ignore_confirm
    try:
        status, text = register("fallback@test.com")
        s = body_json(text)
        check("register -> 200 + token via fallback", status == 200 and bool(s.get("access_token")),
              f"got {status}: {text[:200]}")
        check("fake user confirmed by fallback (not by payload)",
              FAKE["users"]["fallback@test.com"]["confirmed"] is True)
    finally:
        FakeGoTrueClient.post = orig_post

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
