"""Admin plans CRUD tests for ShortSage (stdlib only —
run with the backend venv).

Starts a fresh uvicorn on port 8173 with ADMIN_TOKEN=test123 and ALL
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, plus
SHORTSAGE_PLANS_FILE pointed at a temp copy of the live plans.json —
so the live backend/data/plans.json is never touched (verified by a
hash guard: the live file is byte-identical before and after the run).
plans.py already honours SHORTSAGE_PLANS_FILE (None-aware env
override, same pattern as storage.py/render.py), so no app-code
change was needed for test isolation.

Covers:
  (a) create -> 201 and the new plan appears in GET /api/admin/plans
      (and the public GET /api/plans) with the fields as sent;
  (b) edit price via PATCH -> effective in GET; PATCH unknown -> 404;
  (c) delete with subscribers -> refused 409, error names the
      subscriber count and points at POST /api/admin/users/{email}/plan;
      plan still present afterwards;
  (d) delete with zero subscribers -> 200, gone from GET;
  (e) duplicate slug -> 409; malformed slug -> 422; negative price
      -> 422; missing required field -> 422; delete unknown -> 404;
  (f) unauthenticated -> 401 (and a wrong token -> 401).
  Extra: audit rows plan_created / plan_updated / plan_deleted are
  written to the temp admin_audit.log; live plans.json and
  subscriptions.json hashes are identical before/after.

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_admin_plans_crud.py
"""
import hashlib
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

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

PORTS = (8173, 18173, 28173, 38173)
BASE = ["http://127.0.0.1:8173"]
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): populated by admin_login() once the
# server is up — the session cookie is sent as a Cookie header, never
# as X-Admin-Token (that header path is gone).
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


def _admin_credential_json() -> str:
    """Test admin credential record for the SHORTSAGE_ADMIN_CREDENTIALS_JSON
    bootstrap: hash + salt only, never a plaintext password. The server
    writes it to SHORTSAGE_ADMIN_DATA_DIR on first start."""
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    """Log in as the test admin; carry the session cookie in ADMIN.
    The token is never in the login body — it arrives only as
    Set-Cookie. Returns True on 200."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    r = urllib.request.Request(BASE[0] + "/api/admin/login", data=data, method="POST",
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

TAG = secrets.token_hex(4)
SUB_A = f"shortsage-test-plans-{TAG}a@example.com"
SUB_B = f"shortsage-test-plans-{TAG}b@example.com"

NEW_PLAN = {
    "slug": "test-pro",
    "name": "Test Pro",
    "price_monthly_inr_paise": 49900,
    "price_monthly_usd_cents": 799,
    "price_yearly_total_inr_paise": 479000,
    "price_yearly_total_usd_cents": 7670,
    "processing_minutes_per_month": 300,
    "max_clips_per_month": 100,
    "max_clips_per_video": 8,
    "max_video_minutes": 45,
    "max_upload_mb": 1500,
    "storage_gb": 25,
    "retention_days": 60,
    "retention_options": [30, 60],
    "quality": "1080x1920",
    "watermark": False,
    "translation_enabled": True,
    "seats": 2,
    "features": ["300 processing minutes / month", "Test feature line"],
}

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
    "SHORTSAGE_FLAGS_DATA_DIR",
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
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def admin_plans() -> tuple[int, list]:
    status, text = req("GET", "/api/admin/plans", headers=ADMIN)
    data = body_json(text)
    return status, data if isinstance(data, list) else []


def plan_by_slug(plans: list, slug: str) -> dict | None:
    for p in plans:
        if isinstance(p, dict) and p.get("slug") == slug:
            return p
    return None


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "<missing>"


def main() -> int:
    live_plans = ROOT / "data" / "plans.json"
    live_subs = ROOT / "data" / "subscriptions.json"
    live_notifications = ROOT / "data" / "notifications.json"
    live_plans_before = sha256(live_plans)
    live_subs_before = sha256(live_subs)

    tmpdir = Path(tempfile.mkdtemp(prefix="admin_plans_crud_"))
    # Temp plans store: a copy of the live file, so the suite starts
    # from the real 4-plan catalogue but writes only to the temp copy.
    shutil.copyfile(live_plans, tmpdir / "plans.json")
    # Two subscribers on Creator — the delete-refusal test counts them.
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (tmpdir / "subscriptions.json").write_text(json.dumps({
        "users": {
            SUB_A: {"plan_slug": "creator", "status": "active", "billing": "monthly",
                    "period_start": now_iso, "period_end": now_iso,
                    "gateway": None, "gateway_ref": None, "updated_at": now_iso,
                    "history": []},
            SUB_B: {"plan_slug": "creator", "status": "active", "billing": "monthly",
                    "period_start": now_iso, "period_end": now_iso,
                    "gateway": None, "gateway_ref": None, "updated_at": now_iso,
                    "history": []},
        },
    }, indent=2), encoding="utf-8")

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")

    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # Never let an empty SUPABASE_* var shadow backend/.env in the
    # server process (load_dotenv never overrides existing env vars).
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
                        if not admin_login():
                            break  # not our server (or no credential) — try the next port
                        a_status, _ = admin_plans()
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

        # --- baseline: the temp store starts from the real catalogue --
        print("== baseline ==")
        status, plans = admin_plans()
        check("GET /api/admin/plans 200 with the 4 seeded plans",
              status == 200 and len(plans) == 4
              and {p.get("slug") for p in plans} == {"starter", "creator", "studio-pro", "enterprise"},
              f"{status} slugs={[p.get('slug') for p in plans]}")

        # --- (a) create -> appears in GET with the fields as sent ----
        print("== (a) create ==")
        status, text = req("POST", "/api/admin/plans", body=dict(NEW_PLAN), headers=ADMIN)
        created = body_json(text)
        check("POST /api/admin/plans 201", status == 201, f"{status} {text[:200]}")
        check("create returns the plan with the slug as sent",
              created.get("slug") == "test-pro" and created.get("name") == "Test Pro",
              str(created)[:200])
        status, plans = admin_plans()
        got = plan_by_slug(plans, "test-pro")
        fields_ok = got is not None and all(
            got.get(k) == v for k, v in NEW_PLAN.items()
        )
        check("created plan appears in GET /api/admin/plans with fields as sent",
              status == 200 and fields_ok,
              f"got={str(got)[:300]}" if got else "missing from GET")
        status, text = req("GET", "/api/plans")
        public = body_json(text)
        check("created plan also shows on the public GET /api/plans",
              status == 200 and isinstance(public, list)
              and plan_by_slug(public, "test-pro") is not None,
              f"{status} {text[:200]}")

        # --- (b) edit price via PATCH -> effective in GET -------------
        print("== (b) edit ==")
        status, text = req("PATCH", "/api/admin/plans/test-pro",
                           body={"price_monthly_inr_paise": 59900, "price_monthly_usd_cents": 999}, headers=ADMIN)
        check("PATCH price 200", status == 200, f"{status} {text[:200]}")
        status, plans = admin_plans()
        got = plan_by_slug(plans, "test-pro")
        check("edited price effective in GET (59900 / 999, other fields kept)",
              got is not None and got.get("price_monthly_inr_paise") == 59900
              and got.get("price_monthly_usd_cents") == 999
              and got.get("processing_minutes_per_month") == 300
              and got.get("name") == "Test Pro",
              str(got)[:300] if got else "missing")
        status, _ = req("PATCH", "/api/admin/plans/no-such-plan",
                        body={"price_monthly_inr_paise": 100}, headers=ADMIN)
        check("PATCH unknown slug -> 404", status == 404, str(status))

        # --- (c) delete with subscribers -> refused -------------------
        print("== (c) delete refused with subscribers ==")
        status, text = req("DELETE", "/api/admin/plans/creator", headers=ADMIN)
        detail = body_json(text).get("detail", "")
        check("DELETE creator (2 subscribers) -> 409", status == 409,
              f"{status} {text[:200]}")
        check("refusal names the subscriber count (2)",
              "2 subscriber" in detail, detail)
        check("refusal points at POST /api/admin/users/{email}/plan",
              "POST /api/admin/users/{email}/plan" in detail, detail)
        status, plans = admin_plans()
        check("creator still present after refused delete",
              plan_by_slug(plans, "creator") is not None,
              f"slugs={[p.get('slug') for p in plans]}")

        # --- (d) delete with zero subscribers -> gone -----------------
        print("== (d) delete with zero subscribers ==")
        status, text = req("DELETE", "/api/admin/plans/test-pro", headers=ADMIN)
        check("DELETE test-pro (0 subscribers) -> 200", status == 200,
              f"{status} {text[:200]}")
        status, plans = admin_plans()
        check("deleted plan gone from GET /api/admin/plans",
              plan_by_slug(plans, "test-pro") is None,
              f"slugs={[p.get('slug') for p in plans]}")
        status, text = req("GET", "/api/plans")
        public = body_json(text)
        check("deleted plan gone from public GET /api/plans",
              isinstance(public, list) and plan_by_slug(public, "test-pro") is None)

        # --- (e) invalid input ----------------------------------------
        print("== (e) invalid input ==")
        status, text = req("POST", "/api/admin/plans", body=dict(NEW_PLAN), headers=ADMIN)
        check("re-create test-pro after delete -> 201 (slug freed)",
              status == 201, f"{status} {text[:200]}")
        status, text = req("POST", "/api/admin/plans", body=dict(NEW_PLAN), headers=ADMIN)
        check("duplicate slug -> 409", status == 409, f"{status} {text[:200]}")
        bad_slug = dict(NEW_PLAN, slug="Bad Slug!")
        status, text = req("POST", "/api/admin/plans", body=bad_slug, headers=ADMIN)
        check("malformed slug -> 422", status == 422, f"{status} {text[:200]}")
        neg_price = dict(NEW_PLAN, slug="neg-price", price_monthly_inr_paise=-5)
        status, text = req("POST", "/api/admin/plans", body=neg_price, headers=ADMIN)
        check("negative price -> 422", status == 422, f"{status} {text[:200]}")
        neg_minutes = dict(NEW_PLAN, slug="neg-min", processing_minutes_per_month=-1)
        status, text = req("POST", "/api/admin/plans", body=neg_minutes, headers=ADMIN)
        check("negative minutes -> 422", status == 422, f"{status} {text[:200]}")
        missing_name = {k: v for k, v in NEW_PLAN.items() if k != "name"}
        missing_name["slug"] = "no-name"
        status, text = req("POST", "/api/admin/plans", body=missing_name, headers=ADMIN)
        check("missing required field (name) -> 422", status == 422,
              f"{status} {text[:200]}")
        status, text = req("DELETE", "/api/admin/plans/no-such-plan", headers=ADMIN)
        check("DELETE unknown slug -> 404", status == 404, f"{status} {text[:200]}")
        status, text = req("DELETE", "/api/admin/plans/" + urllib.request.quote("Bad Slug!"), headers=ADMIN)
        check("DELETE malformed slug -> 422", status == 422, f"{status} {text[:200]}")
        # Clean up the re-created test plan so the temp store ends tidy.
        status, _ = req("DELETE", "/api/admin/plans/test-pro", headers=ADMIN)
        check("cleanup delete of re-created test-pro -> 200", status == 200, str(status))

        # --- (f) auth --------------------------------------------------
        print("== (f) auth ==")
        status, _ = req("GET", "/api/admin/plans")
        check("GET no token -> 401", status == 401, str(status))
        status, _ = req("POST", "/api/admin/plans", body=dict(NEW_PLAN))
        check("POST no token -> 401", status == 401, str(status))
        status, _ = req("DELETE", "/api/admin/plans/creator")
        check("DELETE no token -> 401", status == 401, str(status))
        status, _ = req("GET", "/api/admin/plans", headers={"X-Admin-Token": "wrong-token"})
        check("GET wrong token -> 401", status == 401, str(status))
        status, _ = req("POST", "/api/admin/plans", body=dict(NEW_PLAN),
                        headers={"X-Admin-Token": "wrong-token"})
        check("POST wrong token -> 401", status == 401, str(status))
        status, _ = req("DELETE", "/api/admin/plans/creator",
                        headers={"X-Admin-Token": "wrong-token"})
        check("DELETE wrong token -> 401", status == 401, str(status))

        # --- audit rows ------------------------------------------------
        print("== audit ==")
        audit_path = tmpdir / "admin_audit.log"
        audit_text = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        events = [json.loads(line).get("event") for line in audit_text.splitlines() if line.strip()]
        check("audit log has plan_created", "plan_created" in events, str(events))
        check("audit log has plan_updated", "plan_updated" in events, str(events))
        check("audit log has plan_deleted", "plan_deleted" in events, str(events))

        # --- live-data guard -------------------------------------------
        print("== live-data guard ==")
        check("live plans.json hash identical before/after",
              sha256(live_plans) == live_plans_before,
              f"{live_plans_before} -> {sha256(live_plans)}")
        check("live subscriptions.json hash identical before/after",
              sha256(live_subs) == live_subs_before,
              f"{live_subs_before} -> {sha256(live_subs)}")
        live_after = live_notifications.read_text(encoding="utf-8") if live_notifications.exists() else ""
        check("live notifications.json has no test rows",
              TAG not in live_after and SUB_A not in live_after and SUB_B not in live_after)
        try:
            json.loads(live_after or "")
            valid_json = True
        except (json.JSONDecodeError, TypeError):
            valid_json = False
        check("live notifications.json is still valid JSON", valid_json)
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            log_f.close()
        except Exception:
            pass
        shutil.rmtree(tmpdir, ignore_errors=True)

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL GREEN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
