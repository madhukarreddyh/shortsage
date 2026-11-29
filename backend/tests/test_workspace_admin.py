"""Phase 7 team-workspaces tests: admin — plan seats, workspace
list/detail/revoke/restore/seat override/audit, grant-minutes,
combined audit (spec §3.6, §9, §10).

Own uvicorn on :8176 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches
the live backend/data/ files or the live dev servers).

Run: python3 tests/test_workspace_admin.py   (from backend/)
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

PORT = 8176
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

OWNER = "adm-owner@test.com"
ED = "adm-editor@test.com"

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


def req(method, path, body=None, email=None, headers=None):
    r = urllib.request.Request(BASE + path, method=method)
    if body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if email:
        r.add_header("X-User-Email", email)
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


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-ws-admin-"))
    env = dict(os.environ, ADMIN_TOKEN="test123", PYTHONUNBUFFERED="1")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["APP_URL"] = BASE
    os.environ.update({k: v for k, v in env.items()
                       if k.startswith("SHORTSAGE_") or k == "ADMIN_TOKEN"
                       or k.startswith("SUPABASE_") or k == "APP_URL"})

    from app import admin_auth as aa  # noqa: E402
    from app import auth_methods as auth_methods_mod  # noqa: E402
    from app import plans as plans_mod  # noqa: E402
    from app import subscriptions as subs  # noqa: E402
    from app import workspaces as w  # noqa: E402

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    auth_methods_mod.update_methods(email_verification_enabled=False)
    subs.set_plan(OWNER, "studio-pro")

    # --- (a) plan seats (unit-level, same tmp dir)
    print("== (a) plan seats ==")
    base = plans_mod.get_plan("creator").model_dump()
    try:
        plans_mod.Plan(**{**base, "seats": None})
        check("Plan(seats=None) validates (unlimited)", True)
    except Exception as e:
        check("Plan(seats=None) validates (unlimited)", False, str(e))
    try:
        plans_mod.Plan(**{**base, "seats": 0})
        check("Plan(seats=0) is refused", False, "should have raised")
    except Exception:
        check("Plan(seats=0) is refused", True)
    # Explicit null sets unlimited; omitted seats leaves the value.
    upd = plans_mod.PlanUpdate(**{"seats": None})
    check("PlanUpdate explicit null sets unlimited (field set)",
          "seats" in upd.model_dump(exclude_unset=True)
          and upd.model_dump(exclude_unset=True)["seats"] is None, str(upd))
    upd2 = plans_mod.PlanUpdate(**{"name": "x"})
    check("PlanUpdate omitted seats leaves the value (field unset)",
          "seats" not in upd2.model_dump(exclude_unset=True), str(upd2))
    seed = plans_mod.seed_plans()
    by_slug = {p.slug: p for p in seed}
    check("seed seats: starter 1, creator 2, studio-pro 5, enterprise null",
          by_slug.get("starter") is not None and by_slug["starter"].seats == 1
          and by_slug.get("creator") is not None and by_slug["creator"].seats == 2
          and by_slug.get("studio-pro") is not None and by_slug["studio-pro"].seats == 5
          and by_slug.get("enterprise") is not None and by_slug["enterprise"].seats is None,
          str({k: v.seats for k, v in by_slug.items()}))

    kill_stale_server(PORT)
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=open(tmp / "uvicorn.log", "w", encoding="utf-8"),
        stderr=subprocess.STDOUT, text=True)
    try:
        ok = False
        for _ in range(60):
            if proc.poll() is not None:
                break
            try:
                status, _ = req("GET", "/api/health")
                if status == 200 and admin_login():
                    ok = True
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if not ok:
            print("FAIL: could not start test server")
            return 1

        code, ws = req("POST", "/api/workspaces", {"name": "Admin Team"}, email=OWNER)
        assert code == 201, ws
        ws_id = ws["id"]
        _p, raw = w.create_invite(ws_id, ED, "editor", False, OWNER)
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw}, email=ED)
        assert code == 200, body
        code, proj = req("POST", "/api/projects",
                         {"name": "Admin video", "workspace_id": ws_id}, email=OWNER)
        assert code == 201, proj

        # --- (b) admin list/detail
        print("== (b) admin list/detail ==")
        code, body = req("GET", "/api/admin/workspaces", headers=ADMIN)
        check("admin list shows the workspace with counts",
              code == 200 and body.get("total") == 1
              and body["workspaces"][0].get("id") == ws_id
              and body["workspaces"][0].get("member_count") == 2
              and body["workspaces"][0].get("project_count") == 1,
              f"{code} {body}")
        code, body = req("GET", "/api/admin/workspaces?search=admin%20team", headers=ADMIN)
        check("admin list search matches the name",
              code == 200 and body.get("total") == 1, f"{code} {body}")
        code, body = req("GET", "/api/admin/workspaces?search=zzz-no-match", headers=ADMIN)
        check("admin list search with no match is empty",
              code == 200 and body.get("total") == 0, f"{code} {body}")
        code, body = req("GET", "/api/admin/workspaces", email=OWNER)
        check("non-admin cannot list workspaces (401)",
              code == 401, f"{code} {body}")
        code, detail = req("GET", f"/api/admin/workspaces/{ws_id}", headers=ADMIN)
        check("admin detail has members + invites + project_count + usage",
              code == 200 and len(detail.get("members", [])) == 2
              and detail.get("project_count") == 1
              and detail.get("usage") is not None
              and detail.get("workspace", {}).get("id") == ws_id,
              f"{code} {detail}")
        code, body = req("GET", "/api/admin/workspaces/ws_000000000000", headers=ADMIN)
        check("admin detail unknown id is 404", code == 404, f"{code} {body}")
        reset_limits()

        # --- (c) revoke / restore
        print("== (c) revoke/restore ==")
        code, body = req("POST", f"/api/admin/workspaces/{ws_id}/revoke",
                         {"reason": ""}, headers=ADMIN)
        check("revoke without a reason is 422", code == 422, f"{code} {body}")
        code, body = req("POST", f"/api/admin/workspaces/{ws_id}/revoke",
                         {"reason": "abuse investigation"}, headers=ADMIN)
        check("revoke with a reason works",
              code == 200 and body.get("status") == "revoked", f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OWNER)
        check("member read of a revoked workspace is 403 WORKSPACE_REVOKED",
              code == 403 and "WORKSPACE_REVOKED" in str(body.get("detail", "")),
              f"{code} {body}")
        code, body = req("POST", f"/api/admin/workspaces/{ws_id}/revoke",
                         {"reason": "again"}, headers=ADMIN)
        check("double revoke is 409", code == 409, f"{code} {body}")
        code, body = req("POST", f"/api/admin/workspaces/{ws_id}/restore",
                         {"reason": "cleared"}, headers=ADMIN)
        check("restore works",
              code == 200 and body.get("status") == "active", f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}", email=OWNER)
        check("member read works again after restore",
              code == 200, f"{code} {body}")
        code, body = req("POST", f"/api/admin/workspaces/{ws_id}/restore",
                         {"reason": "again"}, headers=ADMIN)
        check("restore of an active workspace is 409", code == 409, f"{code} {body}")
        reset_limits()

        # --- (d) seat override
        print("== (d) seat override ==")
        code, body = req("PATCH", f"/api/admin/workspaces/{ws_id}/seats",
                         {"seat_limit_override": 10}, headers=ADMIN)
        check("seat override 10 takes effect",
              code == 200 and body.get("seat_limit") == 10, f"{code} {body}")
        code, body = req("PATCH", f"/api/admin/workspaces/{ws_id}/seats",
                         {"seat_limit_override": 0}, headers=ADMIN)
        check("seat override 0 is 422", code == 422, f"{code} {body}")
        code, body = req("PATCH", f"/api/admin/workspaces/{ws_id}/seats",
                         {"seat_limit_override": None}, headers=ADMIN)
        check("null override clears back to the plan value (5)",
              code == 200 and body.get("seat_limit") == 5, f"{code} {body}")
        reset_limits()

        # --- (e) grant-minutes + audit
        print("== (e) grant-minutes + audit ==")
        code, body = req("POST", f"/api/admin/workspaces/{ws_id}/grant-minutes",
                         {"minutes": 25, "expiry_days": 30, "reason": "goodwill"},
                         headers=ADMIN)
        check("admin workspace grant 200, 25 minutes",
              code == 200 and body.get("topup_minutes") == 25, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/topups", email=OWNER)
        check("granted minutes show as an admin_grant bucket",
              code == 200 and body.get("topup_minutes") == 25
              and body["buckets"][0].get("source") == "admin_grant",
              f"{code} {body}")
        code, body = req("POST", f"/api/admin/workspaces/{ws_id}/grant-minutes",
                         {"minutes": 0, "expiry_days": 30}, headers=ADMIN)
        check("grant of 0 minutes is 422", code == 422, f"{code} {body}")
        code, body = req("GET", f"/api/admin/workspaces/{ws_id}/audit", headers=ADMIN)
        events = body.get("events", [])
        kinds = [e.get("event") for e in events]
        check("workspace audit lists events incl. grant + revoke/restore",
              code == 200 and "workspace_topup_granted" in kinds
              and "workspace_revoked" in kinds and "workspace_restored" in kinds,
              f"{code} {kinds}")
        code, body = req("GET", "/api/admin/audit?source=workspaces&limit=50", headers=ADMIN)
        check("combined audit ?source=workspaces shows workspace events",
              code == 200 and any(e.get("source") == "workspaces"
                                  for e in body.get("events", [])),
              f"{code} {body}")
        reset_limits()

        # --- (f) plan seats over HTTP (admin plans CRUD)
        print("== (f) plan seats over HTTP ==")
        code, body = req("GET", "/api/plans", email=OWNER)
        plans_list = body if isinstance(body, list) else body.get("plans", [])
        by_slug = {p.get("slug"): p for p in plans_list}
        check("GET /api/plans shows seats",
              by_slug.get("creator", {}).get("seats") == 2
              and by_slug.get("enterprise", {}).get("seats") is None,
              f"{code} {body}")
        code, body = req("PATCH", "/api/admin/plans/creator", {"seats": 3}, headers=ADMIN)
        check("admin sets creator seats to 3",
              code == 200 and body.get("seats") == 3, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/plans/creator", {"seats": 0}, headers=ADMIN)
        check("admin cannot set seats 0 (422)", code == 422, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/plans/creator", {"seats": None}, headers=ADMIN)
        check("admin can set seats null (unlimited)",
              code == 200 and body.get("seats") is None, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/plans/creator", {"seats": 2}, headers=ADMIN)
        check("admin restores creator seats to 2", code == 200, f"{code} {body}")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            pass

    print(f"\n{passed} passed, {failed} failed")
    if failures:
        print("failures:", failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
