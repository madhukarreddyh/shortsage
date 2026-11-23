"""Plan enable/disable tests for ShortSage (stdlib only — run with the
backend venv).

Starts a fresh uvicorn on port 8177 with ADMIN_TOKEN=<redacted>
SHORTSAGE_PLANS_FILE pointed at a throwaway temp copy of plans.json
plus every SHORTSAGE_*_DATA_DIR override pointed at the same temp
dir, so the live backend/data/ files are never touched. Supabase
keys come from backend/.env (never blanked in the server env — an
empty SUPABASE_* var would shadow .env). Creates test users via the
Supabase Admin API and deletes them afterwards.

Covers (user order 2026-11-23 — plan enable/disable):
  (a) all 4 seed plans start enabled=true; GET /api/plans lists them;
  (b) PATCH enabled=false -> the plan is STILL listed (never hidden)
      with enabled=false; an upgrade order for it -> 422 with the
      exact message "This plan is disabled. Please choose another
      plan.";
  (c) disabling a plan with subscribers does NOT change their
      subscriptions (still on the plan afterwards);
  (d) the admin set-user-plan override can still assign a disabled
      plan;
  (e) PATCH enabled=true again -> the order attempt passes the
      disabled gate (501 no gateway keys configured, never the
      disabled message);
  (f) the legacy {"is_active": false} PATCH still flips the flag
      (deprecated alias) and GET shows enabled=false;
  (g) disabling Starter does NOT break signup: a brand-new user
      still gets Starter (30 min quota);
  (h) the PATCH toggle is audited (plan_updated row mentions
      enabled);
  (i) in-process: old plans.json dicts with is_active parse via the
      alias; a plan with no flag defaults to enabled=true.
  Extra: live plans.json untouched (all enabled=true afterwards),
  live notifications.json unchanged in shape and valid JSON.

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_plan_enabled.py
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

PORTS = (8177, 18187, 18188, 18189, 18190)
BASE = ["http://127.0.0.1:8177"]
ADMIN_TOKEN = "test123"
ADMIN = {"X-Admin-Token": ADMIN_TOKEN}
DISABLED_MSG = "This plan is disabled. Please choose another plan."

TAG = secrets.token_hex(4)
EMAIL_A = f"shortsage-test-plans-{TAG}a@gmail.com"
EMAIL_B = f"shortsage-test-plans-{TAG}b@gmail.com"
EMAIL_C = f"shortsage-test-plans-{TAG}c@gmail.com"
PW = "Test@" + "".join(secrets.choice("482913576") for _ in range(8))

# Every data-dir override the backend honours -> the temp dir, so no
# suite write can ever land in the live backend/data/.
_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_EMERGENCY_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_UPLOADS_DIR",
]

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
    r = urllib.request.Request(BASE[0] + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except Exception as e:
        return 0, json.dumps({"error": str(e)})


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def reset_rate_limits() -> None:
    status, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    if status != 200:
        print(f"    (rate-limit reset answered {status} — continuing)")


def login(email: str, password: str):
    """POST /api/auth/login after clearing the login rate-limit
    bucket, so one probe never trips the 5-attempt lock."""
    reset_rate_limits()
    return req("POST", "/api/auth/login", {"email": email, "password": password})


def login_token(email: str):
    """A live access token for a user (login must succeed)."""
    status, text = login(email, PW)
    data = body_json(text)
    token = data.get("access_token") or data.get("token") or ""
    return status, token, data


def plan_by_slug(plans: list, slug: str) -> dict:
    for p in plans:
        if p.get("slug") == slug:
            return p
    return {}


def sub_plan_for(email: str) -> str:
    status, text = req("GET", "/api/admin/subscriptions", headers=ADMIN)
    subs = body_json(text).get("subscriptions", [])
    for s in subs:
        if (s.get("email") or "").lower() == email.lower():
            return s.get("plan_slug") or ""
    return ""


def main() -> int:
    # --- (i) in-process: alias + default, no server needed -----------
    print("== (i) in-process model checks ==")
    from app.plans import Plan, PlanUpdate
    base = dict(slug="x", name="X", price_inr=0, price_usd=0.0, minutes_monthly=0,
                clips_per_month=0, clips_per_video=3, max_duration_min=1,
                max_file_mb=1, storage_gb=0, quality="720x1280", watermark=True,
                translation=False, seats=1)
    check("old dict with is_active:false parses to enabled=false",
          Plan(**{**base, "is_active": False}).enabled is False)
    check("plan with no flag defaults to enabled=true",
          Plan(**base).enabled is True)
    check("PlanUpdate alias dumps as enabled",
          PlanUpdate(is_active=False).model_dump(exclude_unset=True) == {"enabled": False})

    from app import supabase_auth as sb
    if not sb.service_configured():
        print("FAIL: Supabase service key not configured (backend/.env).")
        return 1

    created_ids: list[str] = []
    try:
        for u in sb.admin_list_all_users():
            em = (u.get("email") or "")
            if em.startswith("shortsage-test-plans-"):
                sb.delete_user(u["id"])
                print(f"(cleaned up leftover test user {em[:30]}...)")
    except Exception as exc:
        print(f"FAIL: could not list Supabase users for cleanup: {exc}")
        return 1

    live_data = ROOT / "data"
    live_plans = json.loads((live_data / "plans.json").read_text(encoding="utf-8"))
    live_notifications_before = (live_data / "notifications.json").read_text(encoding="utf-8") \
        if (live_data / "notifications.json").exists() else None

    tmpdir = Path(tempfile.mkdtemp(prefix="plan_enabled_"))
    # Seed the temp plans store as a copy of the live one.
    shutil.copy(live_data / "plans.json", tmpdir / "plans.json")
    (tmpdir / "emergency.json").write_text(json.dumps({
        "lockdown": False, "reason": None, "triggered_by": None, "triggered_at": None,
        "auto_lockdown": {"admin_login_burst": True, "sqli_burst": True,
                          "auth_failures": True, "mass_delete": True,
                          "new_admin_ip": True},
        "known_admin_ips": [],
    }, indent=2), encoding="utf-8")
    (tmpdir / "security_events.json").write_text(json.dumps({"events": []}), encoding="utf-8")

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        if not env.get(var):
            env.pop(var, None)
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)
    env["SHORTSAGE_PLANS_FILE"] = str(tmpdir / "plans.json")

    proc = None
    server_log = tmpdir / "uvicorn.log"
    log_f = open(server_log, "w", encoding="utf-8")
    try:
        for port in PORTS:
            BASE[0] = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=ROOT, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True,
            )
            ok = False
            for _ in range(60):
                if proc.poll() is not None:
                    break  # died on bind (port busy) — try the next port
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200:
                        a_status, _ = req("GET", "/api/admin/plans", headers=ADMIN)
                        if a_status == 200:
                            ok = True
                            break
                except Exception:
                    pass
                time.sleep(0.5)
            if ok:
                print(f"(test server on :{port}, temp data dir {tmpdir})")
                break
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
            proc = None
        if proc is None:
            print("FAIL: could not start our own test server (all ports busy)")
            return 1

        # --- setup: create the test users -----------------------------
        print("== setup: create test users ==")
        for email in (EMAIL_A, EMAIL_B):
            created = sb.admin_create_user(email, PW, name="Plan Enabled Test")
            created_ids.append(created["id"])
            check(f"created test user {email[:30]}...", bool(created.get("id")),
                  str(created)[:120])
        time.sleep(1)  # let Supabase settle before the login calls

        # --- (a) seed: all 4 plans enabled -----------------------------
        print("== (a) seed plans enabled ==")
        status, text = req("GET", "/api/plans")
        plans = body_json(text) if isinstance(body_json(text), list) else body_json(text).get("plans", [])
        check("GET /api/plans lists 4 plans", status == 200 and len(plans) == 4,
              f"{status} n={len(plans)}")
        check("all 4 seed plans enabled=true",
              all(p.get("enabled") is True for p in plans), str([(p.get("slug"), p.get("enabled")) for p in plans]))

        # --- (b) disable creator: still listed, order rejected ---------
        print("== (b) disable creator ==")
        status, text = req("PATCH", "/api/admin/plans/creator", {"enabled": False}, headers=ADMIN)
        check("PATCH creator enabled=false -> 200",
              status == 200 and body_json(text).get("enabled") is False, f"{status} {text[:200]}")
        status, text = req("GET", "/api/plans")
        plans = body_json(text) if isinstance(body_json(text), list) else body_json(text).get("plans", [])
        check("disabled creator still listed (never hidden)",
              status == 200 and len(plans) == 4
              and plan_by_slug(plans, "creator").get("enabled") is False,
              f"{status} n={len(plans)}")
        status, token_a, _ = login_token(EMAIL_A)
        check("login A -> 200 + access token", status == 200 and bool(token_a),
              f"{status} token={'yes' if token_a else 'no'}")
        auth_a = {"Authorization": f"Bearer {token_a}"} if token_a else {}
        status, text = req("POST", "/api/payments/order",
                           {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                           headers=auth_a)
        detail = body_json(text).get("detail", "")
        check("upgrade order for disabled creator -> 422 exact message",
              status == 422 and detail == DISABLED_MSG, f"{status} {text[:300]}")

        # --- (d) admin override can still assign the disabled plan ----
        print("== (d) admin override assigns disabled plan ==")
        status, text = req("POST", f"/api/admin/users/{EMAIL_A}/plan",
                           {"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
        check("admin set-user-plan to disabled creator -> 200",
              status == 200, f"{status} {text[:200]}")
        check("user A is on creator after override",
              sub_plan_for(EMAIL_A) == "creator", sub_plan_for(EMAIL_A))
        status, _ = req("POST", f"/api/admin/users/{EMAIL_A}/cancel", headers=ADMIN)
        check("cancel A back to free -> 200", status == 200, str(status))

        # --- (c) subscribers unaffected by disabling -------------------
        print("== (c) subscribers keep their plan when disabled ==")
        status, _ = req("PATCH", "/api/admin/plans/creator", {"enabled": True}, headers=ADMIN)
        check("re-enable creator for setup -> 200", status == 200, str(status))
        status, text = req("POST", f"/api/admin/users/{EMAIL_B}/plan",
                           {"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
        check("set user B on creator -> 200", status == 200, f"{status} {text[:200]}")
        check("user B on creator before disable",
              sub_plan_for(EMAIL_B) == "creator", sub_plan_for(EMAIL_B))
        status, _ = req("PATCH", "/api/admin/plans/creator", {"enabled": False}, headers=ADMIN)
        check("disable creator again -> 200", status == 200, str(status))
        check("user B STILL on creator after disable",
              sub_plan_for(EMAIL_B) == "creator", sub_plan_for(EMAIL_B))

        # --- (e) re-enable -> order passes the disabled gate -----------
        print("== (e) re-enable creator ==")
        status, _ = req("PATCH", "/api/admin/plans/creator", {"enabled": True}, headers=ADMIN)
        check("PATCH creator enabled=true -> 200", status == 200, str(status))
        status, text = req("POST", "/api/payments/order",
                           {"gateway": "razorpay", "plan_slug": "creator", "billing": "monthly"},
                           headers=auth_a)
        detail = body_json(text).get("detail", "")
        check("order after re-enable passes the disabled gate (501 no keys, never the disabled message)",
              status == 501 and DISABLED_MSG not in detail, f"{status} {text[:300]}")

        # --- (f) legacy is_active alias --------------------------------
        print("== (f) legacy is_active alias ==")
        status, text = req("PATCH", "/api/admin/plans/creator", {"is_active": False}, headers=ADMIN)
        check("PATCH legacy is_active=false -> 200, enabled=false",
              status == 200 and body_json(text).get("enabled") is False, f"{status} {text[:200]}")
        status, text = req("GET", "/api/plans")
        plans = body_json(text) if isinstance(body_json(text), list) else body_json(text).get("plans", [])
        check("GET shows enabled=false after legacy PATCH",
              plan_by_slug(plans, "creator").get("enabled") is False)
        status, _ = req("PATCH", "/api/admin/plans/creator", {"enabled": True}, headers=ADMIN)
        check("restore creator enabled=true -> 200", status == 200, str(status))

        # --- (g) disabling Starter does not break signup ---------------
        print("== (g) Starter disabled, signup still works ==")
        status, _ = req("PATCH", "/api/admin/plans/starter", {"enabled": False}, headers=ADMIN)
        check("disable starter -> 200", status == 200, str(status))
        created = sb.admin_create_user(EMAIL_C, PW, name="Plan Enabled Test")
        created_ids.append(created["id"])
        check("created test user C", bool(created.get("id")), str(created)[:120])
        time.sleep(1)
        status, token_c, _ = login_token(EMAIL_C)
        check("login C (fresh user, starter disabled) -> 200", status == 200 and bool(token_c),
              f"{status} token={'yes' if token_c else 'no'}")
        auth_c = {"Authorization": f"Bearer {token_c}"} if token_c else {}
        status, text = req("GET", "/api/billing/credits", headers=auth_c)
        check("fresh user still gets Starter quota (30 min)",
              status == 200 and body_json(text).get("minutes_remaining") == 30.0,
              f"{status} {text[:200]}")
        status, _ = req("PATCH", "/api/admin/plans/starter", {"enabled": True}, headers=ADMIN)
        check("restore starter enabled=true -> 200", status == 200, str(status))

        # --- (h) PATCH toggle is audited --------------------------------
        print("== (h) audit ==")
        audit_path = tmpdir / "admin_audit.log"
        audit_text = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        check("plan_updated audit rows mention enabled",
              "plan_updated" in audit_text and "enabled" in audit_text, audit_text[-300:])

        # --- live guards -------------------------------------------------
        print("== live guards ==")
        live_now = json.loads((live_data / "plans.json").read_text(encoding="utf-8"))
        live_plans_now = live_now["plans"] if isinstance(live_now, dict) else live_now
        check("live plans.json untouched (all enabled=true)",
              all(p.get("enabled") is True for p in live_plans_now),
              str([(p.get("slug"), p.get("enabled")) for p in live_plans_now]))
        live_notif_after = (live_data / "notifications.json").read_text(encoding="utf-8") \
            if (live_data / "notifications.json").exists() else None
        try:
            parsed_before = json.loads(live_notifications_before) if live_notifications_before is not None else None
            parsed_after = json.loads(live_notif_after) if live_notif_after is not None else None
            notif_ok = type(parsed_before) is type(parsed_after)
        except json.JSONDecodeError:
            notif_ok = False
        check("live notifications.json still valid JSON, same shape", notif_ok)
    finally:
        # --- teardown: delete test users, stop server -------------------
        print("== teardown ==")
        for uid in created_ids:
            try:
                sb.delete_user(uid)
            except Exception as exc:
                print(f"    (could not delete test user {uid}: {exc})")
        # Verify the users are gone.
        try:
            remaining = [u.get("email") for u in sb.admin_list_all_users()
                         if (u.get("email") or "").startswith("shortsage-test-plans-")]
            check("all test users deleted afterwards", not remaining, str(remaining))
        except Exception as exc:
            check("all test users deleted afterwards", False, str(exc))
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            log_f.close()
        except Exception:
            pass

    print(f"\nPlan enable/disable tests: {CHECKS - len(FAILURES)} passed, {len(FAILURES)} failed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
