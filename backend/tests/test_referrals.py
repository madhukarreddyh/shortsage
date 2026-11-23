"""Refer-and-Earn tests (referral system audit fixes).

Own uvicorn on :8165 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches the
live backend/data/ files or the live dev servers).

Covers the rules as the user set them (max 10 referrals, referrer
+30/+30, referee +15/+15, reward only after the referee's email is
confirmed, no self-referral, no same-device referral, cap enforced
server-side) plus the audit fixes:
- a referral applied for an already-confirmed referee pays
  immediately (verification OFF, or referee already verified) instead
  of sitting pending_verification forever;
- POST /api/referrals/apply takes the referee from the signed-in
  identity only — a referee_email in the body is ignored;
- the same-device rule is enforced against the device owner BEFORE
  the referee's registration re-binds it (unit-level, via
  previous_device_owner), AND over HTTP after a re-bind from an
  unverified claim (M5: the released claim in the device audit
  is the previous owner);
- rewards pay exactly once (double verify / double reward is a no-op);
- referral bonuses flow into the real credit balance
  (GET /api/billing/credits shows bonus_minutes/bonus_clips);
- admin settings / disable-enable / upgrade bonus (paid once).

The register-endpoint path (referral_code in the signup body) cannot
run over HTTP here — Supabase is blanked, so /api/auth/register
answers 501. It is covered by the unit checks on apply_referral,
which is the function the register handler calls.

Run: python3 tests/test_referrals.py   (from backend/)
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8165
BASE = f"http://127.0.0.1:{PORT}"
# Admin auth is cookie-only (D1): this dict is populated by
# admin_login() after the server is up — the session cookie is sent
# as a Cookie header, never as X-Admin-Token (that header path is
# gone). The credential itself is created in-process before the
# server starts (set_admin_credential, same temp data dir).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"  FAIL {name} :: {detail[:400]}")


def req(method, path, body=None, email=None, headers=None, device_id=None):
    r = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
    if device_id:
        r.add_header("X-Device-Id", device_id)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def kill_stale_server(port):
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return
    for line in out.splitlines():
        if f":{port} " in line or f":{port}\t" in line:
            parts = line.split()
            pid = None
            for p in parts:
                if p.startswith("pid="):
                    pid = p.split("=", 1)[1].strip(",")
            if pid:
                subprocess.run(["kill", pid], capture_output=True, timeout=10)


def reset_limits():
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def admin_login():
    """Log in as the test admin and carry the session cookie in
    ADMIN (Cookie header). The token is never in the login body —
    it arrives only as Set-Cookie. Returns True on 200."""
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


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-referrals-"))
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = "test123"
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    os.environ.update({k: v for k, v in env.items() if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"})

    from app import admin_auth as aa  # noqa: E402
    from app import auth_methods as auth_methods_mod  # noqa: E402
    from app import devices as devices_mod  # noqa: E402
    from app import email as email_mod  # noqa: E402
    from app import referrals as referrals_mod  # noqa: E402

    # --- Unit checks (in-process, same tmp dir the server will use) ---
    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)

    code_a = referrals_mod.get_or_create_code("unit-referrer@test.com")
    code_a2 = referrals_mod.get_or_create_code("unit-referrer@test.com")
    code_b = referrals_mod.get_or_create_code("unit-other@test.com")
    check("unit-code-stable-and-unique",
          len(code_a) == 8 and code_a == code_a2 and code_a != code_b,
          f"{code_a} {code_a2} {code_b}")

    # Verification OFF: a code applied for a fresh referee pays at once.
    auth_methods_mod.update_methods(email_verification_enabled=False)
    try:
        rec = referrals_mod.apply_referral(code_a, "unit-referee-off@test.com")
        bal_r = referrals_mod.get_balance("unit-referrer@test.com")
        bal_f = referrals_mod.get_balance("unit-referee-off@test.com")
        check("unit-immediate-pay-when-verification-off",
              rec["status"] == "rewarded" and bal_r["credits"] == 30
              and bal_r["minutes"] == 30 and bal_f["credits"] == 15
              and bal_f["minutes"] == 15,
              f"{rec} {bal_r} {bal_f}")
        # Paying again is a no-op (exactly-once).
        again = referrals_mod.reward_on_verification("unit-referee-off@test.com")
        bal_r2 = referrals_mod.get_balance("unit-referrer@test.com")
        check("unit-reward-exactly-once",
              again is None and bal_r2["credits"] == 30 and bal_r2["minutes"] == 30,
              f"{again} {bal_r2}")
    finally:
        auth_methods_mod.update_methods(email_verification_enabled=True)

    # Same-device rule against the PRE-registration owner: the device
    # is re-bound to the referee during registration, so the current
    # owner alone would never fire. previous_device_owner closes it.
    try:
        referrals_mod.apply_referral(
            code_a, "unit-referee-device@test.com", "dev-unit-1",
            previous_device_owner="unit-referrer@test.com")
        check("unit-same-device-previous-owner", False, "apply should have raised")
    except ValueError as e:
        check("unit-same-device-previous-owner", "same device" in str(e), str(e))
    # …but a device owned by someone else is fine.
    rec = referrals_mod.apply_referral(code_a, "unit-referee-ok@test.com", "dev-unit-2",
                                       previous_device_owner="unit-other@test.com")
    check("unit-other-device-ok", rec["status"] == "pending_verification", str(rec))

    # Self-referral and unknown code are refused (unit-level).
    for name, fn in (
            ("unit-self-referral", lambda: referrals_mod.apply_referral(code_a, "unit-referrer@test.com")),
            ("unit-unknown-code", lambda: referrals_mod.apply_referral("NOPE1234", "unit-x@test.com"))):
        try:
            fn()
            check(name, False, "apply should have raised")
        except ValueError:
            check(name, True)

    # --- Start the server ----------------------------------------------
    kill_stale_server(PORT)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(60):
            code, _ = req("GET", "/api/health")
            if code == 200:
                up = True
                break
            time.sleep(0.5)
        check("server-up", up)
        if not up:
            raise RuntimeError("server did not come up")
        check("admin-login-cookie", admin_login())
        check("reset-limits", reset_limits())

        referrer = "http-referrer@test.com"
        referee = "http-referee@test.com"

        # Public info: live defaults, no sign-in needed.
        code, body = req("GET", "/api/referrals/public")
        check("public-info-defaults",
              code == 200 and body.get("referrer_reward_credits") == 30
              and body.get("referee_reward_credits") == 15
              and body.get("max_referrals_per_user") == 10, f"{code} {body}")

        # Identity is required everywhere a user is involved.
        code, _ = req("GET", "/api/referrals/me")
        check("me-no-identity-401", code == 401, f"got {code}")
        code, _ = req("POST", "/api/referrals/apply", {"code": "XXXX0000"})
        check("apply-no-identity-401", code == 401, f"got {code}")

        code, body = req("GET", "/api/referrals/me", email=referrer)
        ref_code = body.get("code", "")
        check("me-code", code == 200 and len(ref_code) == 8, f"{code} {body}")

        # Rule violations over HTTP.
        code, body = req("POST", "/api/referrals/apply", {"code": "NOPE1234"}, email=referee)
        check("apply-unknown-code-422", code == 422, f"{code} {body}")
        code, body = req("POST", "/api/referrals/apply", {"code": ref_code}, email=referrer)
        check("apply-self-422", code == 422 and "yourself" in str(body), f"{code} {body}")

        # A referee_email in the body is IGNORED — the record belongs
        # to the signed-in caller, never to the asserted address.
        code, body = req("POST", "/api/referrals/apply",
                         {"code": ref_code, "referee_email": "victim@test.com"}, email=referee)
        check("apply-body-email-ignored",
              code == 200 and body.get("record", {}).get("status") == "pending_verification"
              and "verified" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("GET", "/api/admin/referrals", headers=ADMIN)
        records = body.get("records", []) if code == 200 else []
        check("apply-no-victim-record",
              code == 200 and not any(r.get("referee_email") == "victim@test.com" for r in records),
              f"{code} {records}")

        # Same referee cannot use a second code.
        code, body = req("POST", "/api/referrals/apply", {"code": ref_code}, email=referee)
        check("apply-twice-422", code == 422 and "already used" in str(body), f"{code} {body}")

        # Verify the referee through the real endpoint: mint the token
        # server-side (same tmp dir), then GET /api/auth/verify-email.
        token = email_mod.create_verification_token(referee)
        code, body = req("GET", f"/api/auth/verify-email?token={token}")
        check("verify-pays-reward",
              code == 200 and "Referral reward" in str(body), f"{code} {body}")
        code, body = req("GET", "/api/referrals/me", email=referrer)
        check("referrer-earned-30",
              code == 200 and body.get("earned_credits") == 30
              and body.get("earned_minutes") == 30, f"{code} {body}")
        code, body = req("GET", "/api/billing/credits", email=referee)
        # Task 3 shape: the 15 referee minutes land as a spendable
        # referral bucket (topup_minutes), and credits.py offsets the
        # referrals-balance minutes by the bucketed amount so one
        # reward is never spendable twice — so bonus_minutes is 0 by
        # design, NOT 15. The bonus is visible as bonus_clips 15 +
        # topup_minutes 15, minutes_total 45 (30 plan + 15 bucket).
        check("referee-balance-has-bonus",
              code == 200 and body.get("bonus_minutes") == 0
              and body.get("bonus_clips") == 15
              and body.get("topup_minutes") == 15
              and body.get("minutes_total") == 45, f"{code} {body}")
        # The same token cannot pay twice.
        code, body = req("GET", f"/api/auth/verify-email?token={token}")
        check("verify-token-single-use", code == 400, f"{code} {body}")
        code, body = req("GET", "/api/referrals/me", email=referrer)
        check("reward-still-30-after-replay",
              code == 200 and body.get("earned_credits") == 30, f"{code} {body}")

        # Verification OFF (admin toggle): apply pays immediately.
        code, _ = req("PATCH", "/api/admin/auth-methods",
                      {"email_verification_enabled": False}, headers=ADMIN)
        check("toggle-verification-off", code == 200, f"got {code}")
        referee_off = "http-referee-off@test.com"
        code, body = req("POST", "/api/referrals/apply", {"code": ref_code}, email=referee_off)
        check("apply-pays-immediately-when-off",
              code == 200 and body.get("record", {}).get("status") == "rewarded"
              and "reward credited" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req("GET", "/api/referrals/me", email=referrer)
        check("referrer-earned-60-after-off-apply",
              code == 200 and body.get("earned_credits") == 60, f"{code} {body}")
        code, _ = req("PATCH", "/api/admin/auth-methods",
                      {"email_verification_enabled": True}, headers=ADMIN)
        check("toggle-verification-on", code == 200, f"got {code}")

        # Cap: admin sets max 1 for a fresh referrer; 2nd apply fails.
        code, _ = req("PATCH", "/api/admin/referrals",
                      {"max_referrals_per_user": 1}, headers=ADMIN)
        check("cap-set-1", code == 200, f"got {code}")
        code, body = req("GET", "/api/referrals/me", email="http-cap@test.com")
        cap_code = body.get("code", "")
        code, body = req("POST", "/api/referrals/apply", {"code": cap_code},
                         email="http-cap-ref1@test.com")
        check("cap-first-ok", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/referrals/apply", {"code": cap_code},
                         email="http-cap-ref2@test.com")
        check("cap-second-422", code == 422 and "limit" in str(body).lower(), f"{code} {body}")
        code, _ = req("PATCH", "/api/admin/referrals",
                      {"max_referrals_per_user": 10}, headers=ADMIN)
        check("cap-restored-10", code == 200, f"got {code}")

        # Same device over HTTP: bind the device to the referrer, then
        # a different referee on that device is refused.
        code, body = req("POST", "/api/devices/check", {"email": referrer},
                         device_id="dev-http-1")
        check("device-bind", code == 200 and body.get("allowed") is True, f"{code} {body}")
        code, body = req("POST", "/api/referrals/apply", {"code": ref_code},
                         email="http-referee-device@test.com", device_id="dev-http-1")
        check("apply-same-device-422", code == 422 and "same device" in str(body), f"{code} {body}")

        # Same device over HTTP after a RE-BIND (M5): the referrer's
        # device claim was never verified, so the referee's
        # /api/devices/check re-binds the device to the referee —
        # the current binding alone would never fire. The apply must
        # still be refused: the released claim is the previous owner.
        code, body = req("GET", "/api/referrals/me", email="m5-referrer@test.com")
        m5_code = body.get("code", "")
        check("m5-referrer-code", code == 200 and len(m5_code) == 8, f"{code} {body}")
        code, body = req("POST", "/api/devices/check", {"email": "m5-referrer@test.com"},
                         device_id="dev-m5-1")
        check("m5-referrer-binds-device", code == 200 and body.get("allowed") is True, f"{code} {body}")
        code, body = req("POST", "/api/devices/check", {"email": "m5-referee@test.com"},
                         device_id="dev-m5-1")
        check("m5-referee-rebinds-device", code == 200 and body.get("allowed") is True, f"{code} {body}")
        code, body = req("POST", "/api/referrals/apply", {"code": m5_code},
                         email="m5-referee@test.com", device_id="dev-m5-1")
        check("m5-rebind-apply-422", code == 422 and "same device" in str(body), f"{code} {body}")
        # Control: the same referee on a fresh device is fine.
        code, body = req("POST", "/api/referrals/apply", {"code": m5_code},
                         email="m5-referee@test.com", device_id="dev-m5-2")
        check("m5-other-device-200", code == 200, f"{code} {body}")

        # Disabled code cannot be used; re-enable restores it.
        code, body = req("POST", "/api/admin/referrals/disable", {"code": ref_code}, headers=ADMIN)
        check("disable-code", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/referrals/apply", {"code": ref_code},
                         email="http-referee-disabled@test.com")
        check("apply-disabled-422", code == 422 and "disabled" in str(body), f"{code} {body}")
        code, body = req("POST", "/api/admin/referrals/enable", {"code": ref_code}, headers=ADMIN)
        check("enable-code", code == 200, f"{code} {body}")
        code, body = req("POST", "/api/referrals/apply", {"code": ref_code},
                         email="http-referee-disabled@test.com")
        check("apply-after-enable-200", code == 200, f"{code} {body}")

        # Upgrade bonus: admin sets 50, pays once for the rewarded
        # referee, refuses the second time.
        code, _ = req("PATCH", "/api/admin/referrals",
                      {"upgrade_bonus_credits": 50}, headers=ADMIN)
        check("upgrade-bonus-set-50", code == 200, f"got {code}")
        code, body = req("POST", "/api/admin/referrals/upgrade-bonus",
                         {"referee_email": referee}, headers=ADMIN)
        check("upgrade-bonus-paid",
              code == 200 and "50" in str(body), f"{code} {body}")
        code, body = req("GET", "/api/referrals/me", email=referrer)
        check("referrer-earned-110-after-bonus",
              code == 200 and body.get("earned_credits") == 110, f"{code} {body}")
        code, body = req("POST", "/api/admin/referrals/upgrade-bonus",
                         {"referee_email": referee}, headers=ADMIN)
        check("upgrade-bonus-once-422", code == 422, f"{code} {body}")
        code, _ = req("PATCH", "/api/admin/referrals",
                      {"upgrade_bonus_credits": 0}, headers=ADMIN)
        check("upgrade-bonus-restored-0", code == 200, f"got {code}")

        # Admin overview: settings + records, admin-only.
        code, _ = req("GET", "/api/admin/referrals")
        check("admin-overview-no-token-401", code == 401, f"got {code}")
        code, body = req("GET", "/api/admin/referrals", headers=ADMIN)
        check("admin-overview-ok",
              code == 200 and body.get("settings", {}).get("max_referrals_per_user") == 10
              and len(body.get("records", [])) >= 5, f"{code} {len(body.get('records', []))}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("failures:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
