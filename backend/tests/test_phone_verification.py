"""Phone verification tests for ShortSage (2026-11-24) — LIGHT only.

Starts a fresh uvicorn on port 8151 with every data dir pointed at a
temp dir, Supabase blanked (register/login stop at the 501 "auth not
configured" step AFTER the device/phone gates — which is exactly what
these tests exercise), fakeredis for the rate limiter, and the MOCK
SMS provider only. No real SMS is ever sent; the mock outbox is read
straight from the temp store file (the OTP never appears in any API
response, so the test reads it the same way a test harness would).

Run:  backend/.venv/bin/python backend/tests/test_phone_verification.py
Exits 0 only when every check passes.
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
BASE = "http://127.0.0.1:8151"
ADMIN = {"X-Forwarded-For": "203.0.113.254"}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "TestAdmin!123"
STRONG_PASSWORD = "Str0ng!Pass9"
PHONE_A = "+919876543210"
PHONE_B = "+919876543211"
PHONE_C = "+919876543212"
PHONE_D = "+919876543213"


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


CHECKS = 0
FAILURES: list[str] = []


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


TMPDIR = ""


def phone_store() -> dict:
    with open(os.path.join(TMPDIR, "phone_verification.json"), encoding="utf-8") as f:
        return json.load(f)


def write_phone_store(store: dict) -> None:
    with open(os.path.join(TMPDIR, "phone_verification.json"), "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)


def last_mock_otp(phone: str, kind: str = "otp") -> str | None:
    try:
        outbox = phone_store().get("mock_outbox") or []
    except (OSError, json.JSONDecodeError):
        return None
    for entry in reversed(outbox):
        if entry.get("phone") == phone and entry.get("kind") == kind:
            return entry.get("otp")
    return None


def phone_hash(phone: str) -> str:
    return hashlib.sha256(phone.encode()).hexdigest()


_ip_counter = [100]


def next_ip() -> str:
    _ip_counter[0] += 1
    return f"203.0.113.{_ip_counter[0]}"


def main() -> int:
    global TMPDIR
    tmpdir = tempfile.mkdtemp(prefix="phone_verify_")
    TMPDIR = tmpdir
    env = dict(os.environ, ADMIN_TOKEN="test-token", PYTHONUNBUFFERED="1",
               REDIS_URL="fakeredis://",
               SUPABASE_URL="", SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="",
               SHORTSAGE_ADMIN_DATA_DIR=tmpdir,
               SHORTSAGE_ADMIN_CREDENTIALS_JSON=_admin_credential_json(),
               SHORTSAGE_ADMIN_AUDIT_DATA_DIR=tmpdir,
               SHORTSAGE_ANTICHEAT_DATA_DIR=tmpdir,
               SHORTSAGE_RATE_LIMITS_DATA_DIR=tmpdir,
               SHORTSAGE_FLAGS_DATA_DIR=tmpdir,
               SHORTSAGE_DEVICES_DATA_DIR=tmpdir,
               SHORTSAGE_PHONE_VERIFICATION_DATA_DIR=tmpdir,
               SHORTSAGE_AUTH_METHODS_DATA_DIR=tmpdir,
               SHORTSAGE_RECOVERY_PIN_DATA_DIR=tmpdir,
               SHORTSAGE_TERMS_DATA_DIR=tmpdir,
               SHORTSAGE_CONNECTIONS_DATA_DIR=os.path.join(tmpdir, "connections"),
               SHORTSAGE_VERSIONS_DATA_DIR=tmpdir,
               SHORTSAGE_REFERRALS_DATA_DIR=tmpdir)
    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", "8151", "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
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

        print("1. Flag defaults OFF")
        status, _, text = req("GET", "/api/flags")
        flags = body_json(text).get("flags", {})
        check("GET /api/flags -> 200", status == 200, f"got {status}")
        check("phone_verification defaults to False", flags.get("phone_verification") is False,
              str(flags.get("phone_verification")))

        print("2. Disabled state: send-otp -> 503, signup unchanged")
        status, _, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_A},
                              {"X-Forwarded-For": next_ip()})
        check("send-otp flag OFF -> 503", status == 503, f"got {status}: {text[:120]}")
        check("send-otp disabled message is plain", "turned off" in text.lower(), text[:120])
        status, _, text = req("POST", "/api/auth/register",
                              {"name": "Test", "email": "phone-off@test.com",
                               "password": STRONG_PASSWORD, "pin": "1234", "agreed_to_terms": True},
                              {"X-Device-Id": "phone-off-device-1", "X-Forwarded-For": next_ip()})
        check("register flag OFF without phone -> 501 auth-not-configured (unchanged)",
              status == 501, f"got {status}: {text[:120]}")
        check("register flag OFF error is not a phone error",
              "phone" not in text.lower(), text[:120])

        print("3. Admin settings: mock provider, secrets never returned")
        status, _, text = req("PATCH", "/api/admin/phone-verification/settings",
                              {"provider": "mock"}, ADMIN)
        check("PATCH settings provider=mock -> 200", status == 200, f"got {status}: {text[:120]}")
        cfg = body_json(text)
        check("mock provider reports configured=true", cfg.get("configured") is True, text[:200])
        status, _, text = req("GET", "/api/admin/phone-verification/settings", headers=ADMIN)
        check("GET settings -> 200", status == 200, f"got {status}")
        check("GET settings never returns credentials",
              "twilio_token" not in text and "msg91_auth_key" not in text, text[:300])
        check("GET settings shows provider mock",
              body_json(text).get("provider") == "mock", text[:200])
        status, _, _ = req("GET", "/api/admin/phone-verification/settings")
        check("GET settings without admin -> 401", status == 401, f"got {status}")

        print("4. Still disabled after configuring provider")
        status, _, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_A},
                              {"X-Forwarded-For": next_ip()})
        check("send-otp still 503 while flag OFF", status == 503, f"got {status}")

        print("5. Flag ON via existing PATCH /api/admin/flags")
        status, _, text = req("PATCH", "/api/admin/flags", {"flags": {"phone_verification": True}}, ADMIN)
        check("PATCH flags phone_verification=true -> 200", status == 200, f"got {status}: {text[:120]}")
        check("flag now on", body_json(text).get("flags", {}).get("phone_verification") is True,
              text[:200])
        status, _, text = req("PATCH", "/api/admin/flags", {"flags": {"phone_verification": True}},
                              {"X-Forwarded-For": next_ip()})
        check("PATCH flags without admin -> 401", status == 401, f"got {status}")

        print("6. Send/verify happy path (mock SMS, OTP never in response)")
        ip = next_ip()
        status, _, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_A},
                              {"X-Forwarded-For": ip})
        check("send-otp flag ON + mock -> 200", status == 200, f"got {status}: {text[:120]}")
        otp = last_mock_otp(PHONE_A)
        check("mock outbox recorded a 6-digit OTP", bool(otp) and len(otp) == 6 and otp.isdigit(),
              str(otp))
        check("OTP is NOT in the API response", otp is None or otp not in text, text[:200])
        status, _, text = req("POST", "/api/auth/phone/verify-otp",
                              {"phone": PHONE_A, "otp": "000000"},
                              {"X-Forwarded-For": ip})
        check("wrong OTP -> 422", status == 422, f"got {status}: {text[:120]}")
        check("wrong OTP message is generic", "invalid verification code" in text.lower(), text[:120])
        status, _, text = req("POST", "/api/auth/phone/verify-otp",
                              {"phone": PHONE_A, "otp": otp},
                              {"X-Forwarded-For": ip})
        check("correct OTP -> 200 verified=true", status == 200 and
              body_json(text).get("verified") is True, f"got {status}: {text[:120]}")
        status, _, text = req("POST", "/api/auth/phone/verify-otp",
                              {"phone": PHONE_A, "otp": otp},
                              {"X-Forwarded-For": ip})
        check("same OTP twice -> 422 (single-use)", status == 422, f"got {status}: {text[:120]}")
        status, _, text = req("POST", "/api/auth/phone/verify-otp",
                              {"phone": "+910000000000", "otp": "123456"},
                              {"X-Forwarded-For": ip})
        check("verify for a never-sent phone -> 422 generic (no existence leak)",
              status == 422 and "invalid or expired" in text.lower(), f"got {status}: {text[:120]}")

        print("7. Expired OTP")
        ip = next_ip()
        status, _, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_B},
                              {"X-Forwarded-For": ip})
        check("send-otp phone B -> 200", status == 200, f"got {status}")
        otp_b = last_mock_otp(PHONE_B)
        store = phone_store()
        store["otps"][phone_hash(PHONE_B)]["expires"] = int(time.time()) - 10
        write_phone_store(store)
        status, _, text = req("POST", "/api/auth/phone/verify-otp",
                              {"phone": PHONE_B, "otp": otp_b}, {"X-Forwarded-For": ip})
        check("expired OTP -> 422", status == 422, f"got {status}: {text[:120]}")
        check("expired OTP message says expired", "expired" in text.lower(), text[:120])

        print("8. Too many attempts invalidates the OTP")
        ip = next_ip()
        status, _, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_C},
                              {"X-Forwarded-For": ip})
        check("send-otp phone C -> 200", status == 200, f"got {status}")
        otp_c = last_mock_otp(PHONE_C)
        statuses = []
        for _ in range(5):
            s, _, t = req("POST", "/api/auth/phone/verify-otp",
                          {"phone": PHONE_C, "otp": "000000"}, {"X-Forwarded-For": ip})
            statuses.append((s, t))
        check("first 4 wrong guesses -> 422", all(s == 422 for s, _ in statuses[:4]),
              str([s for s, _ in statuses]))
        check("5th wrong guess says no longer valid",
              "no longer valid" in statuses[4][1].lower(), statuses[4][1][:120])
        status, _, text = req("POST", "/api/auth/phone/verify-otp",
                              {"phone": PHONE_C, "otp": otp_c}, {"X-Forwarded-For": ip})
        check("correct OTP after 5 wrong -> 422 (invalidated)", status == 422,
              f"got {status}: {text[:120]}")

        print("9. Rate limit: 3 sends/hour per phone AND per IP")
        ip = next_ip()
        statuses = [req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_D},
                        {"X-Forwarded-For": ip})[0] for _ in range(4)]
        check("first 3 sends -> 200", statuses[:3] == [200, 200, 200], str(statuses))
        check("4th send -> 429", statuses[3] == 429, str(statuses))
        status, headers, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_D},
                                    {"X-Forwarded-For": ip})
        check("rate-limited send has Retry-After", headers.get("retry-after", "").isdigit(),
              str(headers.get("retry-after")))

        print("10. Duplicate phone rejected; register gate")
        # Bind PHONE_A to another account directly in the store (the
        # binding is what register creates after a successful signup;
        # Supabase is blanked here so signup itself cannot create it).
        store = phone_store()
        store.setdefault("bindings", {})[phone_hash(PHONE_A)] = {
            "email": "other-account@test.com", "bound_at": int(time.time())}
        write_phone_store(store)
        status, _, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_A},
                              {"X-Forwarded-For": next_ip()})
        check("send-otp to a bound phone -> 422", status == 422, f"got {status}: {text[:120]}")
        status, _, text = req("POST", "/api/auth/register",
                              {"name": "Test", "email": "dup-phone@test.com",
                               "password": STRONG_PASSWORD, "pin": "1234", "agreed_to_terms": True,
                               "phone": PHONE_A},
                              {"X-Device-Id": "dup-phone-device-1", "X-Forwarded-For": next_ip()})
        check("register with another account's phone -> 422", status == 422,
              f"got {status}: {text[:120]}")
        status, _, text = req("POST", "/api/auth/register",
                              {"name": "Test", "email": "no-phone@test.com",
                               "password": STRONG_PASSWORD, "pin": "1234", "agreed_to_terms": True},
                              {"X-Device-Id": "no-phone-device-1", "X-Forwarded-For": next_ip()})
        check("register flag ON without phone -> 422", status == 422,
              f"got {status}: {text[:120]}")
        check("register flag ON without phone names phone verification",
              "phone verification" in text.lower(), text[:120])
        # Verified-but-unbound phone passes the gate: register then
        # reaches the (blanked) Supabase step -> 501, not a phone 422.
        ip = next_ip()
        phone_e = "+919876543214"
        req("POST", "/api/auth/phone/send-otp", {"phone": phone_e}, {"X-Forwarded-For": ip})
        otp_e = last_mock_otp(phone_e)
        req("POST", "/api/auth/phone/verify-otp", {"phone": phone_e, "otp": otp_e},
            {"X-Forwarded-For": ip})
        status, _, text = req("POST", "/api/auth/register",
                              {"name": "Test", "email": "verified-phone@test.com",
                               "password": STRONG_PASSWORD, "pin": "1234", "agreed_to_terms": True,
                               "phone": phone_e},
                              {"X-Device-Id": "verified-phone-device-1", "X-Forwarded-For": next_ip()})
        check("register with verified phone passes the gate (-> 501 auth step)",
              status == 501, f"got {status}: {text[:120]}")

        print("11. Admin test-send + encrypted credentials")
        status, _, text = req("POST", "/api/admin/phone-verification/test-send",
                              {"phone": PHONE_B}, ADMIN)
        check("test-send -> 200", status == 200, f"got {status}: {text[:120]}")
        check("test-send response has no code", "123456" not in text and
              (last_mock_otp(PHONE_B, kind="test") or "") not in text, text[:200])
        check("mock outbox recorded a test SMS",
              last_mock_otp(PHONE_B, kind="test") is not None)
        status, _, text = req("POST", "/api/admin/phone-verification/test-send",
                              {"phone": PHONE_B}, {"X-Forwarded-For": next_ip()})
        check("test-send without admin -> 401", status == 401, f"got {status}")
        status, _, text = req("PATCH", "/api/admin/phone-verification/settings",
                              {"provider": "twilio", "twilio_sid": "ACtest sid",
                               "twilio_token": "SECRET-twilio-token-xyz",
                               "twilio_from": "+15551234567"}, ADMIN)
        check("PATCH twilio creds -> 200", status == 200, f"got {status}: {text[:120]}")
        status, _, text = req("GET", "/api/admin/phone-verification/settings", headers=ADMIN)
        cfg = body_json(text)
        check("twilio now configured", cfg.get("configured") is True and
              cfg.get("provider") == "twilio", text[:300])
        check("GET settings masks the from-number",
              cfg.get("twilio_from_hint", "").startswith("*"), text[:300])
        with open(os.path.join(tmpdir, "phone_settings.json"), encoding="utf-8") as f:
            raw_settings = f.read()
        check("stored twilio token is encrypted (enc:v1:)",
              "enc:v1:" in raw_settings, raw_settings[:200])
        check("plaintext twilio token is NOT on disk",
              "SECRET-twilio-token-xyz" not in raw_settings, raw_settings[:200])

        print("12. Flag OFF again restores the old behaviour")
        status, _, text = req("PATCH", "/api/admin/flags",
                              {"flags": {"phone_verification": False}}, ADMIN)
        check("flag back OFF -> 200", status == 200, f"got {status}")
        status, _, text = req("POST", "/api/auth/phone/send-otp", {"phone": PHONE_B},
                              {"X-Forwarded-For": next_ip()})
        check("send-otp flag OFF again -> 503", status == 503, f"got {status}")

        print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
        if FAILURES:
            print("FAILURES:")
            for f in FAILURES:
                print(f"  - {f}")
            return 1
        print("ALL PHONE VERIFICATION CHECKS PASSED")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        out, _ = proc.communicate()
        if out:
            print("--- server log tail ---")
            print("\n".join(out.splitlines()[-15:]))


if __name__ == "__main__":
    sys.exit(main())
