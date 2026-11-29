"""Audit-completeness tests (Phase 7A workstream 2).

Own uvicorn on :8161 (ADMIN_TOKEN=test123, Supabase blanked, every
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches the
live backend/data/ files or the live dev servers).

Covers: every previously-unaudited admin mutation now writes an audit
record (admin_audit.log, or its domain log); the already-audited
money/plan paths still do; referral credit payouts (which bypass
credits.py) are audited; GET /api/admin/audit is admin-only, newest
first, source-filterable, capped at 200; and no secret value ever
appears in any audit entry.

Rate limits: the "admin" rule is 30/min per IP, and every audit GET
counts against it — so each section ends with one reset + one audit
snapshot fetch, and all of that section's audit assertions read from
that snapshot (see reset_limits / refresh_audit).

Run: python3 tests/test_audit_completeness.py   (from backend/)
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

PORT = 8161
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone). The credential itself is seeded
# in-process below (set_admin_credential) into the same tmp dir the
# server reads, so no bootstrap JSON is needed here.


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN."""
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
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin@7391"  # strong: 8+, capital/small/number/special

passed = 0
failed = 0
failures = []
_audit_cache: list = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"  FAIL {name} :: {detail[:400]}")


def req(method, path, body=None, headers=None, base=BASE):
    r = urllib.request.Request(base + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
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
        if f":{port}" not in line or "pid=" not in line:
            continue
        try:
            pid = int(line.split("pid=")[1].split(",")[0])
            os.kill(pid, 15)
        except Exception:
            pass
    time.sleep(1)


def reset_limits():
    """Clear the rate-limit buckets (the admin rule is 30/min/IP).
    Returns True when the reset itself went through."""
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def refresh_audit(source=None):
    """One audit fetch; later audit_has() calls read this snapshot."""
    global _audit_cache
    path = "/api/admin/audit?limit=200"
    if source:
        path += f"&source={source}"
    code, body = req("GET", path, headers=ADMIN)
    _audit_cache = body.get("events", []) if code == 200 else []
    return _audit_cache


def audit_has(event, source=None):
    return any(e.get("event") == event and (source is None or e.get("source") == source)
               for e in _audit_cache)


def audit_snapshot():
    """Reset buckets, then fetch one fresh audit snapshot."""
    reset_limits()
    return refresh_audit()


def seed_device_block(device_id="audit-test-device"):
    """Seed one ACTIVE device_blocks row in the TEST Supabase project
    (the server's anticheat store), so the unblock endpoint below has
    a real block to lift. Returns True when the row exists. Uses the
    TEST-project service key from the process env — never the live
    project. Any stale row for the same device is deleted first."""
    import datetime
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_SERVICE_KEY", "")
    if not url or not key:
        return False
    headers = {"apikey": key, "Authorization": f"Bearer {key}",
               "Content-Type": "application/json",
               "Prefer": "return=minimal"}
    try:
        d = urllib.request.Request(
            f"{url}/rest/v1/device_blocks?actor_device_id=eq.{device_id}",
            method="DELETE", headers=headers)
        urllib.request.urlopen(d, timeout=20).read()
        until = (datetime.datetime.now(datetime.timezone.utc)
                 + datetime.timedelta(hours=1)).isoformat()
        body = json.dumps({"actor_device_id": device_id,
                           "blocked_until": until,
                           "reason": "audit test seed",
                           "created_by": "audit-test"}).encode()
        r = urllib.request.Request(f"{url}/rest/v1/device_blocks",
                                   data=body, method="POST", headers=headers)
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status in (200, 201, 204)
    except Exception:
        return False


def main():
    global passed, failed
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-audit-test-"))
    print(f"== tmp data dir: {tmp} ==")

    # --- Seed stores the server will read (all inside tmp) -------------
    (tmp / "devices.json").write_text(json.dumps({
        "bindings": {"dev-seed-1": {"user_email": "deviceuser@test.com", "created_at": 1}},
        "unbind_requests": [], "verified_emails": [], "audit": []}))

    def seed_referrals(records, codes=None, users=None, bonus=50):
        (tmp / "referrals.json").write_text(json.dumps({
            "settings": {"max_referrals_per_user": 10, "referrer_reward_minutes": 30,
                         "referrer_reward_credits": 30, "referee_reward_minutes": 15,
                         "referee_reward_credits": 15, "reward_on": "signup_verified",
                         "upgrade_bonus_credits": bonus},
            "codes": codes or {}, "users": users or {},
            "records": records, "balances": {}}))

    seed_referrals(
        [{"id": "audit-rec-1", "code": "AUDIT01", "referrer_email": "referrer@test.com",
          "referee_email": "referee@test.com", "status": "rewarded",
          "upgrade_bonus_paid": False, "created_at": 1, "rewarded_at": 1}],
        codes={"AUDIT01": "referrer@test.com"},
        users={"referrer@test.com": {"code": "AUDIT01", "disabled": False, "created_at": 1}})

    # --- Admin credential (in-process, same tmp dir the server uses) ---
    os.environ["SHORTSAGE_ADMIN_DATA_DIR"] = str(tmp)
    os.environ["SHORTSAGE_ADMIN_AUDIT_DATA_DIR"] = str(tmp)
    os.environ["SHORTSAGE_REFERRALS_DATA_DIR"] = str(tmp)
    # Task 3: reward_on_verification also writes minute buckets —
    # isolate those in tmp too, or they land in live
    # backend/data/minute_buckets.json.
    os.environ["SHORTSAGE_TOPUPS_DATA_DIR"] = str(tmp)
    from app import admin_auth as aa  # noqa: E402
    from app import referrals as referrals_mod  # noqa: E402
    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    check("admin-credential-setup", aa.admin_configured() is True)

    # --- Referral reward payout (verification path) is audited ---------
    # reward_on_verification pays credits from referrals' own store,
    # bypassing credits.py — before the fix it left no audit trail.
    seed_referrals(
        [{"id": "audit-rec-2", "code": "AUDIT02", "referrer_email": "referrer2@test.com",
          "referee_email": "referee2@test.com", "status": "pending_verification",
          "upgrade_bonus_paid": False, "created_at": 1, "rewarded_at": None}])
    reward = referrals_mod.reward_on_verification("referee2@test.com")
    check("referral-reward-paid", reward is not None and reward["referrer_email"] == "referrer2@test.com")
    audit_lines = (tmp / "admin_audit.log").read_text() if (tmp / "admin_audit.log").exists() else ""
    check("referral-reward-audited", '"referral_reward_paid"' in audit_lines, audit_lines[-300:])
    seed_referrals(
        [{"id": "audit-rec-1", "code": "AUDIT01", "referrer_email": "referrer@test.com",
          "referee_email": "referee@test.com", "status": "rewarded",
          "upgrade_bonus_paid": False, "created_at": 1, "rewarded_at": 1}],
        codes={"AUDIT01": "referrer@test.com"},
        users={"referrer@test.com": {"code": "AUDIT01", "disabled": False, "created_at": 1}})

    # --- Start the server ----------------------------------------------
    kill_stale_server(PORT)
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = "test123"
    # Redesign 2026-11-27: the anticheat store lives in Supabase, so
    # the unblock check below needs a configured store. The old suite
    # blanked these three vars (local-only mode) — that made
    # unblock_actor fail open and answer 404 for every identity.
    # The runner exports the TEST project values for this suite; the
    # server never touches the LIVE project.
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        if not env.get(var):
            env.pop(var, None)
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                # WEEKLY-ONLY: the admin top-up grant and the per-user
                # limit overrides live in usage_limits.py, whose store
                # defaults to the live backend/data/ — point it at tmp
                # too, or those two calls would write live files.
                "NOTIFICATIONS", "ANTICHEAT", "TOPUPS", "USAGE_LIMITS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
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

        # --- Audit read endpoint: auth + shape -------------------------
        code, _ = req("GET", "/api/admin/audit")
        check("audit-read-no-token-401", code == 401, f"got {code}")
        code, _ = req("GET", "/api/admin/audit", headers={"X-Admin-Token": "wrong"})
        check("audit-read-bad-token-401", code == 401, f"got {code}")
        code, body = req("GET", "/api/admin/audit", headers=ADMIN)
        check("audit-read-ok", code == 200 and isinstance(body.get("events"), list), f"{code} {body}")

        # --- Admin login: success is audited, failure already was ------
        code, body = req("POST", "/api/admin/login",
                         {"email": ADMIN_EMAIL, "password": "WrongPass1!"})
        check("admin-login-wrong-401", code == 401, f"got {code} {body}")
        code, body = req("POST", "/api/admin/login",
                         {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
        check("admin-login-ok", code == 200 and body.get("email") == ADMIN_EMAIL
              and isinstance(body.get("expires_in"), int), f"{code} {body}")
        # M7: the token is no longer returned in the body — the session
        # cookie is already in ADMIN from admin_login() above.
        code, _ = req("GET", "/api/admin/audit", headers=ADMIN)
        check("audit-read-session-cookie-ok", code == 200, f"got {code}")
        audit_snapshot()
        check("admin-login-audited", audit_has("admin_login_success", "admin"))

        # --- Already-audited money/plan paths (regression) ------------
        # WEEKLY-ONLY (2026-11-23): the monthly credits grant/adjust
        # are disabled by design — both are a 422 telling the admin to
        # grant Extra minutes instead. The weekly-only equivalents
        # that DO write audit rows are grant-minutes (event
        # "topup_minutes_granted", source "admin"), the admin top-up
        # grant (event "user_topup_granted", source "admin") and the
        # per-user limit overrides (event
        # "user_limit_overrides_set", source "admin") — those are
        # what this section now verifies as audited.
        code, body = req("POST", "/api/admin/credits/grant",
                      {"email": "user1@test.com", "minutes": 30, "clips": 2, "reason": "audit test"},
                      headers=ADMIN)
        check("credits-grant-weekly-disabled", code == 422
              and "weekly-only" in str(body.get("detail", "")), f"got {code} {body}")
        code, body = req("POST", "/api/admin/credits/adjust",
                      {"email": "user1@test.com", "minutes_delta": -5, "clips_delta": 0, "reason": "audit test"},
                      headers=ADMIN)
        check("credits-adjust-weekly-disabled", code == 422
              and "weekly-only" in str(body.get("detail", "")), f"got {code} {body}")
        code, _ = req("POST", "/api/admin/users/user1@test.com/grant-minutes",
                      {"minutes": 30, "source": "promo", "expiry_days": 90, "reason": "audit test"},
                      headers=ADMIN)
        check("grant-minutes-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/users/user1@test.com/topup",
                      {"minutes": 15, "expires_at": int(time.time()) + 30 * 86400,
                       "reason": "audit test"},
                      headers=ADMIN)
        check("user-topup-200", code == 200, f"got {code}")
        code, _ = req("PUT", "/api/admin/users/user1@test.com/overrides",
                      {"weekly_minutes": 500, "reason": "audit test"},
                      headers=ADMIN)
        check("user-overrides-200", code == 200, f"got {code}")
        code, body = req("GET", "/api/admin/plans", headers=ADMIN)
        slugs = [p.get("slug") for p in body] if code == 200 else []
        check("plans-list", code == 200 and "creator" in slugs, f"{code} {slugs}")
        code, _ = req("POST", "/api/admin/users/user1@test.com/plan",
                      {"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
        check("user-plan-set-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/users/user1@test.com/cancel", headers=ADMIN)
        check("user-plan-cancel-200", code == 200, f"got {code}")
        code, _ = req("PUT", "/api/admin/payments/priority",
                      {"order": ["razorpay", "payu", "easybuzz", "cashfree", "phonepe", "paytm", "stripe", "paypal"]},
                      headers=ADMIN)
        check("gateway-priority-200", code == 200, f"got {code}")
        code, _ = req("PATCH", "/api/admin/payments/gateways/razorpay",
                      {"key_id": "rzp_test_id", "key_secret": "rzp_test_secret"},
                      headers=ADMIN)
        check("gateway-keys-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/users/user1@test.com/country",
                      {"country": "IN"}, headers=ADMIN)
        check("admin-country-200", code == 200, f"got {code} {body}")
        code, _ = req("POST", "/api/admin/devices/deviceuser@test.com/unbind", headers=ADMIN)
        check("device-unbind-200", code == 200, f"got {code}")
        audit_snapshot()
        check("grant-minutes-audited", audit_has("topup_minutes_granted", "admin"))
        check("user-topup-audited", audit_has("user_topup_granted", "admin"))
        check("user-overrides-audited", audit_has("user_limit_overrides_set", "admin"))
        check("user-plan-set-audited", audit_has("plan_set", "credits"))
        check("user-plan-cancel-audited", audit_has("plan_canceled", "credits"))
        check("gateway-priority-audited", audit_has("priority_updated", "payments"))
        check("gateway-keys-audited", audit_has("gateway_keys_saved", "payments"))
        check("admin-country-audited", audit_has("country_changed_by_admin", "country"))
        check("device-unbind-audited", audit_has("unbind-admin", "devices"))

        # --- Plans / watermark / ratios / forensic ----------------------
        code, _ = req("PATCH", "/api/admin/plans/creator", {"price_inr": 299}, headers=ADMIN)
        check("plan-patch-200", code == 200, f"got {code}")
        code, _ = req("PATCH", "/api/admin/watermark", {"text": "AUDIT-TEST"}, headers=ADMIN)
        check("watermark-patch-200", code == 200, f"got {code}")
        code, body = req("GET", "/api/admin/ratios", headers=ADMIN)
        ratio_id = body[0].get("id") if code == 200 and body else None
        check("ratios-list", bool(ratio_id), f"{code} {body}")
        code, _ = req("PATCH", f"/api/admin/ratios/{ratio_id}", {"enabled": True}, headers=ADMIN)
        check("ratio-patch-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/clips/clip-audit-1/forensic",
                      {"user_id": "user1@test.com"}, headers=ADMIN)
        check("forensic-200", code == 200, f"got {code}")
        audit_snapshot()
        check("plan-patch-audited", audit_has("plan_updated", "admin"))
        check("watermark-patch-audited", audit_has("watermark_updated", "admin"))
        check("ratio-patch-audited", audit_has("ratio_updated", "admin"))
        check("forensic-audited", audit_has("forensic_code_created", "admin"))

        # --- Caption languages ------------------------------------------
        code, _ = req("POST", "/api/admin/captions/languages",
                      {"code": "xx", "name": "Audit Test", "native_name": "Audit Test"},
                      headers=ADMIN)
        check("caption-add-200", code == 201, f"got {code}")
        code, _ = req("PATCH", "/api/admin/captions/languages/xx",
                      {"name": "Audit Test 2"}, headers=ADMIN)
        check("caption-patch-200", code == 200, f"got {code}")
        code, _ = req("DELETE", "/api/admin/captions/languages/xx", headers=ADMIN)
        check("caption-delete-200", code == 200, f"got {code}")
        audit_snapshot()
        check("caption-add-audited", audit_has("caption_language_added", "admin"))
        check("caption-patch-audited", audit_has("caption_language_updated", "admin"))
        check("caption-delete-audited", audit_has("caption_language_deleted", "admin"))

        # --- Publish clients (secrets: field names only, never values) -
        code, _ = req("POST", "/api/admin/publish/youtube/client",
                      {"client_id": "yt_test_id", "client_secret": "yt_test_secret"},
                      headers=ADMIN)
        check("youtube-client-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/publish/tiktok/client",
                      {"client_key": "tt_test_key", "client_secret": "tt_test_secret"},
                      headers=ADMIN)
        check("tiktok-client-200", code == 200, f"got {code}")
        code, _ = req("PATCH", "/api/admin/social-links",
                      {"youtube": "https://youtube.com/@audit-test"}, headers=ADMIN)
        check("social-links-200", code == 200, f"got {code}")
        audit_snapshot()
        check("youtube-client-audited", audit_has("youtube_client_saved", "admin"))
        check("tiktok-client-audited", audit_has("tiktok_client_saved", "admin"))
        check("social-links-audited", audit_has("social_links_updated", "admin"))

        # --- AI providers / Turnstile / auth methods / SMTP / PIN ------
        code, _ = req("PATCH", "/api/admin/ai", {"api_key": "test-gemini-key-audit"},
                      headers=ADMIN)
        check("ai-keys-200", code == 200, f"got {code}")
        code, body = req("POST", "/api/admin/ai/custom",
                         {"name": "AuditProv", "base_url": "http://127.0.0.1:9",
                          "model": "audit-model", "api_key": "test-custom-key-audit",
                          "enabled": True}, headers=ADMIN)
        check("custom-ai-add-201", code == 201, f"got {code} {body}")
        prov_id = (body.get("provider") or {}).get("id")
        code, _ = req("PATCH", f"/api/admin/ai/custom/{prov_id}",
                      {"model": "audit-model-2"}, headers=ADMIN)
        check("custom-ai-patch-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/ai/custom/reorder",
                      {"ids": [prov_id]}, headers=ADMIN)
        check("custom-ai-reorder-200", code == 200, f"got {code}")
        code, body = req("POST", f"/api/admin/ai/custom/{prov_id}/test", headers=ADMIN)
        check("custom-ai-test-200", code == 200, f"got {code} {body}")
        code, _ = req("DELETE", f"/api/admin/ai/custom/{prov_id}", headers=ADMIN)
        check("custom-ai-delete-200", code == 200, f"got {code}")
        audit_snapshot()
        check("ai-keys-audited", audit_has("ai_keys_saved", "admin"))
        check("custom-ai-add-audited", audit_has("custom_provider_added", "admin"))
        check("custom-ai-patch-audited", audit_has("custom_provider_updated", "admin"))
        check("custom-ai-reorder-audited", audit_has("custom_providers_reordered", "admin"))
        check("custom-ai-test-audited", audit_has("custom_provider_tested", "admin"))
        check("custom-ai-delete-audited", audit_has("custom_provider_deleted", "admin"))

        code, _ = req("PATCH", "/api/admin/security/turnstile",
                      {"enabled": False}, headers=ADMIN)
        check("turnstile-200", code == 200, f"got {code}")
        code, _ = req("PATCH", "/api/admin/auth-methods",
                      {"google_login_enabled": False}, headers=ADMIN)
        check("auth-methods-200", code == 200, f"got {code}")
        code, _ = req("PATCH", "/api/admin/smtp",
                      {"smtp_host": "smtp.test.local", "smtp_port": 587,
                       "smtp_password": "smtp-pass-audit"}, headers=ADMIN)
        check("smtp-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/pin-clear",
                      {"email": "nopin@test.com"}, headers=ADMIN)
        check("pin-clear-200", code == 200, f"got {code}")
        audit_snapshot()
        check("turnstile-audited", audit_has("turnstile_updated", "admin"))
        check("auth-methods-audited", audit_has("auth_methods_updated", "admin"))
        check("smtp-audited", audit_has("smtp_updated", "admin"))
        check("pin-clear-audited", audit_has("pin_cleared", "admin"))

        # --- Referrals ---------------------------------------------------
        code, _ = req("POST", "/api/admin/referrals/upgrade-bonus",
                      {"referee_email": "referee@test.com"}, headers=ADMIN)
        check("upgrade-bonus-200", code == 200, f"got {code} {body}")
        code, _ = req("PATCH", "/api/admin/referrals",
                      {"referrer_reward_credits": 7}, headers=ADMIN)
        check("referral-settings-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/referrals/disable",
                      {"code": "AUDIT01"}, headers=ADMIN)
        check("referral-disable-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/referrals/enable",
                      {"code": "AUDIT01"}, headers=ADMIN)
        check("referral-enable-200", code == 200, f"got {code}")
        audit_snapshot()
        check("upgrade-bonus-audited", audit_has("referral_upgrade_bonus_paid", "admin"))
        check("referral-settings-audited", audit_has("referral_settings_updated", "admin"))
        check("referral-disable-audited", audit_has("referral_code_disabled", "admin"))
        check("referral-enable-audited", audit_has("referral_code_enabled", "admin"))

        # --- Rate limits / maintenance -----------------------------------
        code, _ = req("PATCH", "/api/admin/rate-limits",
                      {"rules": {"login": {"limit": 5}}}, headers=ADMIN)
        check("rate-limits-patch-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
        check("rate-limits-reset-200", code == 200, f"got {code}")
        code, _ = req("PATCH", "/api/admin/maintenance",
                      {"message": "Audit test maintenance"}, headers=ADMIN)
        check("maintenance-patch-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/maintenance/begin-update", headers=ADMIN)
        check("maintenance-begin-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/maintenance/end-update", headers=ADMIN)
        check("maintenance-end-200", code == 200, f"got {code}")
        audit_snapshot()
        check("rate-limits-patch-audited", audit_has("rate_limits_updated", "admin"))
        check("rate-limits-reset-audited", audit_has("rate_limits_reset", "admin"))
        check("maintenance-patch-audited", audit_has("maintenance_updated", "admin"))
        check("maintenance-begin-audited", audit_has("maintenance_update_begun", "admin"))
        check("maintenance-end-audited", audit_has("maintenance_update_ended", "admin"))

        # --- Pages / anticheat / flags / versions / broadcast / beta ----
        code, _ = req("POST", "/api/admin/pages",
                      {"slug": "audit-test-page", "title": "Audit Test",
                       "content": "audit test page", "visible": False}, headers=ADMIN)
        check("page-create-201", code == 201, f"got {code}")
        code, _ = req("PATCH", "/api/admin/pages/audit-test-page",
                      {"title": "Audit Test 2"}, headers=ADMIN)
        check("page-patch-200", code == 200, f"got {code}")
        code, _ = req("DELETE", "/api/admin/pages/audit-test-page", headers=ADMIN)
        check("page-delete-200", code == 200, f"got {code}")
        # Redesign 2026-11-27: unblock only lifts a REAL active block
        # ("ip:"/"device:" identity); unblocking a never-blocked
        # identity is a 404 by design (same as unban). Seed one active
        # device block first, then unblock it.
        seeded = seed_device_block()
        check("anticheat-seed-block", seeded, "store not configured or seed failed")
        code, _ = req("POST", "/api/admin/anticheat/unblock",
                      {"identity": "device:audit-test-device"}, headers=ADMIN)
        check("anticheat-unblock-200", code == 200, f"got {code}")
        code, _ = req("PATCH", "/api/admin/flags",
                      {"flags": {"uploads": True}}, headers=ADMIN)
        check("flags-patch-200", code == 200, f"got {code}")
        code, body = req("GET", "/api/admin/versions", headers=ADMIN)
        snap = None
        for e in (body.get("entries") or []):
            if "Before plan change: creator" in str(e.get("note") or ""):
                snap = e.get("id") or e.get("snapshot_id")
                break
        check("versions-snapshot-found", bool(snap), f"{code} {body}")
        code, _ = req("POST", f"/api/admin/versions/{snap}/rollback", headers=ADMIN)
        check("rollback-200", code == 200, f"got {code}")
        code, _ = req("POST", "/api/admin/notifications/broadcast",
                      {"audience": "audit-broadcast@test.com", "type": "update",
                       "title": "Audit test", "body": "Audit test broadcast."},
                      headers=ADMIN)
        check("broadcast-200", code == 200, f"got {code}")
        code, body = req("POST", "/api/admin/beta-features",
                         {"name": "AuditBeta", "description": "audit test",
                          "enabled": False, "free_rollout_percent": 0,
                          "paid_rollout_percent": 100}, headers=ADMIN)
        check("beta-create-201", code == 201, f"got {code} {body}")
        feat_id = (body.get("feature") or {}).get("id")
        code, _ = req("PATCH", f"/api/admin/beta-features/{feat_id}",
                      {"description": "audit test 2"}, headers=ADMIN)
        check("beta-patch-200", code == 200, f"got {code}")
        code, _ = req("POST", f"/api/admin/beta-features/{feat_id}/release", headers=ADMIN)
        check("beta-release-200", code == 200, f"got {code}")
        code, _ = req("DELETE", f"/api/admin/beta-features/{feat_id}", headers=ADMIN)
        check("beta-delete-200", code == 200, f"got {code}")
        audit_snapshot()
        check("page-create-audited", audit_has("page_created", "admin"))
        check("page-patch-audited", audit_has("page_updated", "admin"))
        check("page-delete-audited", audit_has("page_deleted", "admin"))
        check("anticheat-unblock-audited", audit_has("anticheat_unblocked", "admin"))
        check("flags-patch-audited", audit_has("flags_updated", "admin"))
        check("rollback-audited", audit_has("version_rollback", "admin"))
        check("broadcast-audited", audit_has("notifications_broadcast", "admin"))
        check("beta-create-audited", audit_has("beta_feature_created", "admin"))
        check("beta-patch-audited", audit_has("beta_feature_updated", "admin"))
        check("beta-release-audited", audit_has("beta_feature_released", "admin"))
        check("beta-delete-audited", audit_has("beta_feature_deleted", "admin"))

        # --- Combined read: newest-first, source filter, cap, no secrets
        reset_limits()
        code, body = req("GET", "/api/admin/audit?limit=200", headers=ADMIN)
        events = body.get("events", []) if code == 200 else []
        ts_list = [e.get("ts", 0) for e in events]
        check("audit-newest-first", ts_list == sorted(ts_list, reverse=True),
              f"{ts_list[:10]}")
        check("audit-has-all-sources",
              {"admin", "payments", "credits", "country", "devices"} <= {e.get("source") for e in events},
              f"{sorted({e.get('source') for e in events})}")
        code, body = req("GET", "/api/admin/audit?limit=200&source=payments", headers=ADMIN)
        pay_events = body.get("events", []) if code == 200 else []
        check("audit-source-filter",
              bool(pay_events) and all(e.get("source") == "payments" for e in pay_events),
              f"{code} {len(pay_events)}")
        code, body = req("GET", "/api/admin/audit?limit=500", headers=ADMIN)
        check("audit-limit-capped-200", code == 200 and len(body.get("events", [])) <= 200,
              f"{code} {len(body.get('events', []))}")
        blob = json.dumps(events)
        for secret in ("test-gemini-key-audit", "test-custom-key-audit", "smtp-pass-audit",
                       "rzp_test_secret", "yt_test_secret", "tt_test_secret"):
            check(f"audit-no-secret-{secret[:12]}", secret not in blob)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\n== {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:", ", ".join(failures))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
