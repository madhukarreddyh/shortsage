"""Storage-management tests (storage fix, 2026-11-22 + additions).

Own uvicorn on :8165 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches the
live backend/data/ files or the live dev servers).

Covers:
- New plan limits 2 / 10 / 50 / 200 GB (seed defaults + live
  plans.json) and admin-configurability: PATCH storage_gb via the
  admin endpoint takes effect immediately, no restart, and
  enforcement uses the new value.
- Quota enforcement on upload (server-side, real on-disk sums):
  over-quota rejected with usage numbers + "delete old projects"
  advice; under-quota accepted; usage math exact after
  upload/clip/delete; another user's files untouched; demo files
  never counted.
- Delete frees storage: fill -> reject -> delete -> same upload
  accepted again; the meter shows the freed space.
- Credits interplay: upload checks BOTH storage and credits before
  any work; full storage + enough credits -> storage error (not
  credits); free storage + no credits -> credits error; deleting
  frees storage only, spent credits stay spent, no new charges.
- Sweeper: expired projects swept (record + files gone, audit row,
  actor system); Permanent never swept; dry-run deletes nothing;
  daemon sweeps on schedule; settings validated.

Run: python3 tests/test_storage_management.py   (from backend/)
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

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8165
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
# Admin auth is cookie-only (D1): ADMIN gains the session cookie
# from admin_login() once the server is up — never an X-Admin-Token
# header (that path is gone).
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
VIDEO = BACKEND / "tests" / "media" / "test_en.mp4"
VIDEO_SIZE = VIDEO.stat().st_size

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


def req_upload(email, path):
    """POST /api/upload with a real file (stdlib multipart)."""
    boundary = "----shortsage-storage-test-boundary"
    data = Path(path).read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"test-video.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + "/api/upload", method="POST", data=body)
    r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    r.add_header("X-User-Email", email)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def user_headers(email):
    return {"X-User-Email": email}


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


def wait_for_free_port_range(lo=8130, hi=8164, timeout=120):
    """Other suites writing live data run one at a time — wait if a
    sibling test server is listening before starting ours."""
    waited = 0
    while waited < timeout:
        try:
            out = subprocess.run(["ss", "-tln"], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return True
        busy = [ln for ln in out.splitlines()
                if any(f":{p} " in ln or f":{p}\t" in ln for p in range(lo, hi + 1))]
        if not busy:
            return True
        print(f"  .. waiting for sibling test server to finish ({len(busy)} ports busy)")
        time.sleep(10)
        waited += 10
    return False


def reset_limits():
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def grant(email, minutes=60, clips=10):
    # WEEKLY-ONLY (2026-11-23): the monthly credits grant is disabled
    # by design (422) — the admin grants Extra minutes instead via
    # POST /api/admin/users/{email}/grant-minutes, which creates a
    # minute bucket. The `clips` arg is kept for call-site compat and
    # ignored: clips are no longer a currency.
    code, _ = req("POST", f"/api/admin/users/{email}/grant-minutes",
                  body={"minutes": minutes, "source": "promo", "expiry_days": 30,
                        "reason": "storage test top-up"}, headers=ADMIN)
    return code == 200


def set_override(email, fields):
    body = dict(fields)
    body["reason"] = "storage test override"
    code, _ = req("PUT", f"/api/admin/users/{email}/overrides",
                  body=body, headers=ADMIN)
    return code == 200


def set_plan(email, plan_slug):
    code, _ = req("POST", f"/api/admin/users/{email}/plan",
                  body={"plan_slug": plan_slug, "billing": "monthly"}, headers=ADMIN)
    return code == 200


def write_file(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def seed_plans(path):
    """Standard four (NEW limits 2/10/50/200) + four test plans."""
    base = {"price_inr": 0, "price_usd": 0.0, "yearly_discount_pct": 20,
            "yearly_price_inr": None, "yearly_price_usd": None, "yearly_enabled": False,
            "minutes_monthly": 30, "clips_per_month": 10, "clips_per_video": 3,
            "max_duration_min": 15, "max_file_mb": 500, "storage_gb": 2,
            "retention_days": 7, "retention_options": [7],
            "quality": "720x1280", "watermark": True, "translation": False,
            "seats": 1, "enabled": True, "features": ["test plan"]}

    def plan(slug, name, **over):
        d = dict(base)
        d.update({"slug": slug, "name": name})
        d.update(over)
        return d

    plans = [
        plan("starter", "Starter"),
        plan("creator", "Creator", price_inr=299, price_usd=4.99, yearly_enabled=True,
             minutes_monthly=180, clips_per_month=60, clips_per_video=5,
             max_duration_min=30, max_file_mb=1024, storage_gb=10,
             retention_days=30, retention_options=[7, 14, 30], quality="1080x1920"),
        plan("studio-pro", "Studio Pro", price_inr=799, price_usd=12.99, yearly_enabled=True,
             minutes_monthly=600, clips_per_month=200, clips_per_video=10,
             max_duration_min=60, max_file_mb=2048, storage_gb=50,
             retention_days=90, retention_options=[30, 60, 90, None], quality="2160x3840",
             watermark=False, translation=True),
        plan("enterprise", "Enterprise", price_inr=2499, price_usd=39.99, yearly_enabled=True,
             minutes_monthly=2000, clips_per_month=1000000, clips_per_video=20,
             max_duration_min=120, max_file_mb=5120, storage_gb=200,
             retention_days=None, retention_options=[30, 60, 90, 180, None],
             quality="2160x3840", watermark=False, translation=True, seats=5),
        # Test plans: zero quota, instant expiry, no credits, flexible quota.
        plan("zero", "Zero Storage", storage_gb=0),
        plan("instant", "Instant Expiry", storage_gb=10, retention_days=0, retention_options=[0]),
        plan("nocredits", "No Credits", storage_gb=10, minutes_monthly=0, clips_per_month=0,
             retention_days=30, retention_options=[7, 14, 30]),
        plan("flex", "Flexible Quota", storage_gb=10, retention_days=30,
             retention_options=[7, 14, 30]),
    ]
    path.write_text(json.dumps({"version": 1, "plans": plans}, indent=2))


def main():
    global passed, failed
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-storage-test-"))
    print(f"== tmp data dir: {tmp} ==\n-- in-process unit tests --")

    # Env BEFORE importing app modules (module-level DATA_DIRs).
    os.environ["SHORTSAGE_STORAGE_SWEEP_DATA_DIR"] = str(tmp)
    os.environ["SHORTSAGE_ADMIN_AUDIT_DATA_DIR"] = str(tmp)
    os.environ["SHORTSAGE_WORKSPACES_DATA_DIR"] = str(tmp)
    os.environ["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "unit-uploads")
    os.environ["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    os.environ["SHORTSAGE_CREDITS_DATA_DIR"] = str(tmp)
    os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(tmp)
    os.environ["SHORTSAGE_REFERRALS_DATA_DIR"] = str(tmp)
    seed_plans(tmp / "plans.json")

    from app import admin_audit as admin_audit_mod  # noqa: E402
    from app import credits as credits_mod  # noqa: E402
    from app import plans as plans_mod  # noqa: E402
    from app import projects as projects_mod  # noqa: E402
    from app import storage_sweep as sweep_mod  # noqa: E402
    from app import storage_usage as usage_mod  # noqa: E402
    from app import workspaces as workspaces_mod  # noqa: E402

    unit_roots = {
        "uploads": tmp / "unit-uploads",
        "clips": tmp / "unit-clips",
        "combined": tmp / "unit-combined",
        "analysis": tmp / "unit-analysis",
    }
    creator = plans_mod.get_plan("creator")
    check("seed-limits-code", creator is not None and creator.storage_gb == 10)
    # load_all_plans() sorts by slug, so compare per-slug, not in file order.
    check("seed-limits-all", {p.slug: p.storage_gb for p in plans_mod.load_all_plans()
                               if p.slug in ("starter", "creator", "studio-pro", "enterprise")}
          == {"starter": 2, "creator": 10, "studio-pro": 50, "enterprise": 200},
          str([p.storage_gb for p in plans_mod.load_all_plans()]))
    live = json.loads((BACKEND.parent / "backend" / "data" / "plans.json").read_text())
    live = {p["slug"]: p["storage_gb"] for p in live["plans"]}
    check("live-plans-json-limits",
          live == {"starter": 2, "creator": 10, "studio-pro": 50, "enterprise": 200}, str(live))
    live_feats = json.loads((BACKEND.parent / "backend" / "data" / "plans.json").read_text())
    feat_text = json.dumps(live_feats)
    check("no-stale-size-strings",
          "20 GB storage" not in feat_text and "100 GB storage" not in feat_text
          and "500 GB storage" not in feat_text)

    # --- usage math: hand-built files, exact bytes ----------------------
    u1 = "u1@test.com"
    p1 = projects_mod.create_project("p-unit-1", "Unit one", "creator", user_email=u1)
    write_file(tmp / "unit-uploads" / "projects" / "p-unit-1" / "source.mp4", 1000)
    projects_mod.attach_source("p-unit-1", storage_key="projects/p-unit-1/source.mp4")
    write_file(tmp / "unit-clips" / "p-unit-1" / "clip1.mp4", 1500)
    write_file(tmp / "unit-clips" / "p-unit-1" / "clip1.srt", 500)
    write_file(tmp / "unit-clips" / "p-unit-1" / "combined_x.mp4", 700)
    write_file(tmp / "unit-clips" / "p-unit-1.json", 100)
    write_file(tmp / "unit-combined" / "p-unit-1.json", 50)
    write_file(tmp / "unit-analysis" / "p-unit-1.json", 100)
    u = usage_mod.project_usage(p1, unit_roots)
    check("usage-math-exact", u == {"source_bytes": 1000, "clips_bytes": 2100,
                                    "combined_bytes": 750, "analysis_bytes": 100,
                                    "total_bytes": 3950}, str(u))
    # Another user's files + stray demo files are never counted.
    p2 = projects_mod.create_project("p-unit-2", "Unit two", "creator", user_email="u2@test.com")
    write_file(tmp / "unit-uploads" / "projects" / "p-unit-2" / "source.mp4", 9999)
    projects_mod.attach_source("p-unit-2", storage_key="projects/p-unit-2/source.mp4")
    write_file(tmp / "unit-uploads" / "demo" / "big.bin", 50000)
    write_file(tmp / "unit-clips" / "stray.mp4", 7777)
    got = usage_mod.compute_usage(u1, creator, unit_roots)
    check("usage-other-user-excluded", got["usage_bytes"] == 3950
          and got["limit_bytes"] == 10 * 1024 ** 3 and len(got["projects"]) == 1, str(got))
    check("usage-demo-never-counted", got["usage_bytes"] == 3950)

    # --- workspace projects: personal total vs workspace total ------
    # A team-workspace project must NOT count in its creator's
    # personal total (it lives in the workspace total, against the
    # owner's plan). A personal-workspace project IS the user's own
    # storage and stays; so do legacy (null) projects and projects
    # whose workspace no longer exists (treated as personal).
    u3 = "u3@test.com"
    ws_team = workspaces_mod.create_workspace("Team ws", "owner@test.com", kind="team")
    ws_pers = workspaces_mod.create_workspace("Personal ws", u3, kind="personal")
    def _ws_project(pid, email, ws_id, size):
        p = projects_mod.create_project(pid, pid, "creator",
                                        user_email=email, workspace_id=ws_id)
        write_file(tmp / "unit-uploads" / "projects" / pid / "source.mp4", size)
        projects_mod.attach_source(pid, storage_key=f"projects/{pid}/source.mp4")
        return p
    _ws_project("p-ws-team", u3, ws_team["id"], 2000)
    _ws_project("p-ws-pers", u3, ws_pers["id"], 3000)
    _ws_project("p-ws-leg", u3, None, 1000)
    _ws_project("p-ws-ghost", u3, "ws_does_not_exist", 500)
    got3 = usage_mod.compute_usage(u3, creator, unit_roots)
    check("usage-team-ws-excluded", got3["usage_bytes"] == 4500
          and {p["project_id"] for p in got3["projects"]}
          == {"p-ws-pers", "p-ws-leg", "p-ws-ghost"}, str(got3))
    ws_got = usage_mod.compute_workspace_usage(ws_team["id"], creator, unit_roots)
    check("usage-team-ws-still-counted", ws_got["usage_bytes"] == 2000
          and [p["project_id"] for p in ws_got["projects"]] == ["p-ws-team"],
          str(ws_got))
    ws_pers_got = usage_mod.compute_workspace_usage(ws_pers["id"], creator, unit_roots)
    check("usage-personal-ws-counted-both", ws_pers_got["usage_bytes"] == 3000,
          str(ws_pers_got))
    # Enforcement unchanged: the personal gate uses the same
    # (corrected) personal total.
    zero = plans_mod.get_plan("zero")
    ok, msg, usg = usage_mod.check_upload_allowed(u3, zero, 100, unit_roots)
    check("usage-team-ws-enforcement", ok is False and "Storage full" in msg
          and usg["usage_bytes"] == 4500, msg[:200])
    ok, msg, _ = usage_mod.check_upload_allowed(u3, creator, 100, unit_roots)
    check("usage-personal-under-allowed", ok is True)

    # --- quota gate -------------------------------------------------------
    ok, msg, _ = usage_mod.check_upload_allowed(u1, creator, 100, unit_roots)
    check("quota-under-allowed", ok is True)
    zero = plans_mod.get_plan("zero")
    ok, msg, usg = usage_mod.check_upload_allowed(u1, zero, 100, unit_roots)
    check("quota-over-rejected", ok is False and "Storage full" in msg
          and "Delete old projects to free space" in msg
          and "10 GB" not in msg and usg["usage_bytes"] == 3950, msg[:200])

    # --- delete_project_files --------------------------------------------
    res = usage_mod.delete_project_files("p-unit-1", p1, unit_roots)
    check("delete-files-gone", res["deleted_bytes"] == 3950
          and not (tmp / "unit-uploads" / "projects" / "p-unit-1").exists()
          and not (tmp / "unit-clips" / "p-unit-1").exists()
          and not (tmp / "unit-clips" / "p-unit-1.json").exists()
          and not (tmp / "unit-combined" / "p-unit-1.json").exists()
          and not (tmp / "unit-analysis" / "p-unit-1.json").exists(), str(res))
    check("delete-files-missing-tolerated",
          usage_mod.delete_project_files("p-unit-1", p1, unit_roots)["deleted_bytes"] == 0)
    projects_mod.delete_project("p-unit-1")
    check("usage-zero-after-delete",
          usage_mod.compute_usage(u1, creator, unit_roots)["usage_bytes"] == 0)
    try:
        usage_mod.delete_project_files("../evil", None, unit_roots)
        check("delete-bad-id-rejected", False, "no error raised")
    except ValueError:
        check("delete-bad-id-rejected", True)

    # --- sweeper (in-process) ---------------------------------------------
    def expired_project(pid, email, retention=7):
        p = projects_mod.create_project(pid, f"Exp {pid}", "creator",
                                        retention_days=retention, user_email=email)
        from datetime import datetime, timedelta, timezone
        p["expires_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        return p

    pe = expired_project("p-exp-1", u1)
    write_file(tmp / "unit-uploads" / "projects" / "p-exp-1" / "source.mp4", 4321)
    projects_mod.attach_source("p-exp-1", storage_key="projects/p-exp-1/source.mp4")
    write_file(tmp / "unit-clips" / "p-exp-1" / "c.mp4", 111)
    p_perm = projects_mod.create_project("p-perm-1", "Permanent", "enterprise",
                                        retention_days=None, user_email=u1)
    p_future = projects_mod.create_project("p-future-1", "Future", "creator",
                                          retention_days=30, user_email=u1)
    p_bad = projects_mod.create_project("p-bad-1", "Bad expiry", "creator",
                                       retention_days=7, user_email=u1)
    p_bad["expires_at"] = "not-a-date"
    dry = sweep_mod.sweep(dry_run=True, roots=unit_roots)
    check("sweep-dry-run-lists-only-expired",
          [d["project_id"] for d in dry["would_delete"]] == ["p-exp-1"]
          and dry["expired"] == 1, str(dry))
    check("sweep-dry-run-deletes-nothing",
          projects_mod.get_project("p-exp-1") is not None
          and (tmp / "unit-uploads" / "projects" / "p-exp-1" / "source.mp4").exists())
    audit_before = (tmp / "admin_audit.log").read_text() if (tmp / "admin_audit.log").exists() else ""
    check("sweep-dry-run-no-audit", "storage_sweep_deleted" not in audit_before)
    real = sweep_mod.sweep(dry_run=False, roots=unit_roots)
    check("sweep-deletes-expired",
          [d["project_id"] for d in real["deleted"]] == ["p-exp-1"]
          and real["bytes_freed"] == 4432
          and projects_mod.get_project("p-exp-1") is None
          and not (tmp / "unit-uploads" / "projects" / "p-exp-1").exists()
          and not (tmp / "unit-clips" / "p-exp-1").exists(), str(real))
    audit_lines = (tmp / "admin_audit.log").read_text()
    check("sweep-audit-row-system",
          '"storage_sweep_deleted"' in audit_lines and '"system"' in audit_lines,
          audit_lines[-300:])
    check("sweep-permanent-and-future-kept",
          projects_mod.get_project("p-perm-1") is not None
          and projects_mod.get_project("p-future-1") is not None
          and projects_mod.get_project("p-bad-1") is not None)
    for pid in ("p-unit-2", "p-perm-1", "p-future-1", "p-bad-1"):
        projects_mod.delete_project(pid)

    # --- settings -----------------------------------------------------------
    check("sweep-settings-defaults", sweep_mod.get_settings() == {"enabled": True, "interval_hours": 24})
    check("sweep-settings-update",
          sweep_mod.update_settings({"interval_hours": 48})["interval_hours"] == 48)
    for bad in ({"interval_hours": 0}, {"interval_hours": 200},
                {"interval_hours": "x"}, {"enabled": "yes"}):
        try:
            sweep_mod.update_settings(bad)
            check(f"sweep-settings-rejects-{bad}", False, "no error")
        except ValueError:
            check(f"sweep-settings-rejects-{bad}", True)
    sweep_mod.update_settings({"interval_hours": 24})

    # --- daemon ---------------------------------------------------------------
    pd = expired_project("p-daemon-1", u1)
    started = sweep_mod.ensure_started(interval_seconds=2)
    check("daemon-starts", started is True)
    gone = False
    for _ in range(10):
        time.sleep(1)
        if projects_mod.get_project("p-daemon-1") is None:
            gone = True
            break
    check("daemon-sweeps-expired", gone)
    sweep_mod.stop()
    check("daemon-stops", sweep_mod._started is False)

    # --- credits: delete never refunds spent credits --------------------------
    spent_user = "u-spent@test.com"
    credits_mod.grant(spent_user, 60, 10, reason="storage test", admin_email="admin")
    resv = credits_mod.reserve(spent_user, 5, 2, reason="render", ref="p-unit-2")
    credits_mod.commit(resv["id"], 5, 2)
    bal_before = credits_mod.get_balance(spent_user)
    check("credits-spent-recorded", bal_before["minutes_used"] == 5 and bal_before["clips_used"] == 2,
          str(bal_before))
    usage_mod.delete_project_files("p-unit-2",
                                   {"id": "p-unit-2", "storage_key": "projects/p-unit-2/source.mp4"},
                                   unit_roots)
    bal_after = credits_mod.get_balance(spent_user)
    check("delete-never-refunds-credits",
          bal_after["minutes_used"] == 5 and bal_after["clips_used"] == 2
          and bal_after["minutes_remaining"] == bal_before["minutes_remaining"], str(bal_after))
    projects_mod.delete_project("p-unit-2")

    # ================= HTTP tests (own server :8165) ======================
    print("\n-- HTTP tests --")
    if not wait_for_free_port_range():
        check("no-sibling-test-server-running", False, "another suite holds test ports")
        return _finish()
    kill_stale_server(PORT)
    env = dict(os.environ)
    env["ADMIN_TOKEN"] = ADMIN_TOKEN
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "STORAGE_SWEEP", "ALERTS",
                "USAGE_LIMITS", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_STORAGE_SWEEP_ENABLED"] = "0"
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
            time.sleep(1)
        check("server-up", up)
        if not up:
            return _finish()
        check("admin-login-cookie", admin_login())

        # --- plans + auth -------------------------------------------------
        code, plans = req("GET", "/api/plans")
        by_slug = {p["slug"]: p for p in plans} if code == 200 else {}
        check("api-plans-new-limits",
              code == 200 and by_slug.get("creator", {}).get("storage_gb") == 10
              and by_slug.get("studio-pro", {}).get("storage_gb") == 50
              and by_slug.get("enterprise", {}).get("storage_gb") == 200
              and by_slug.get("starter", {}).get("storage_gb") == 2, str(code))
        code, _ = req("GET", "/api/me/storage")
        check("storage-endpoint-needs-auth", code == 401, str(code))
        code, _ = req("POST", "/api/admin/storage/sweep", headers={})
        check("sweep-endpoint-needs-admin", code == 401, str(code))

        ua, ub, uc, ud, ue, uf = ("u-storage@test.com", "u-other@test.com",
                                  "u-nocredits@test.com", "u-expire@test.com",
                                  "u-perm@test.com", "u-flex@test.com")
        for email, plan in ((ua, "creator"), (ub, "creator"), (uc, "nocredits"),
                            (ud, "instant"), (ue, "enterprise"), (uf, "flex")):
            check(f"set-plan-{plan}-{email[:2]}", set_plan(email, plan))
        for email in (ua, ub, ud, ue, uf):
            check(f"grant-{email[:2]}", grant(email))
        reset_limits()

        # --- fresh user meter ----------------------------------------------
        code, meter = req("GET", "/api/me/storage", headers=user_headers(ua))
        check("meter-fresh-user", code == 200 and meter["usage_bytes"] == 0
              and meter["limit_bytes"] == 10 * 1024 ** 3 and meter["plan_name"] == "Creator",
              str(meter)[:200])

        # --- upload accepted, usage exact ------------------------------------
        code, up1 = req_upload(ua, VIDEO)
        check("upload-under-quota-accepted", code == 202, str(code) + str(up1)[:200])
        proj_a = (up1.get("project") or {}).get("id")
        code, meter = req("GET", "/api/me/storage", headers=user_headers(ua))
        check("meter-usage-exact-after-upload",
              code == 200 and meter["usage_bytes"] == VIDEO_SIZE
              and meter["projects"] and meter["projects"][0]["source_bytes"] == VIDEO_SIZE,
              str(meter)[:300])
        reset_limits()

        # --- other user isolated ----------------------------------------------
        code, up2 = req_upload(ub, VIDEO)
        check("other-user-upload-accepted", code == 202, str(code))
        proj_b = (up2.get("project") or {}).get("id")
        code, meter_a = req("GET", "/api/me/storage", headers=user_headers(ua))
        check("meter-other-user-untouched", meter_a["usage_bytes"] == VIDEO_SIZE,
              str(meter_a)[:200])
        reset_limits()

        # --- fill -> reject -> delete -> accept --------------------------------
        check("downgrade-to-zero", set_plan(ua, "zero"))
        code, rej = req_upload(ua, VIDEO)
        check("over-quota-upload-rejected",
              code == 422 and "Storage full" in str(rej.get("detail", ""))
              and "Delete old projects to free space" in str(rej.get("detail", "")), str(rej)[:300])
        code, meter = req("GET", "/api/me/storage", headers=user_headers(ua))
        check("meter-still-counts-after-reject",
              meter["usage_bytes"] == VIDEO_SIZE and meter["limit_bytes"] == 0
              and meter["over_quota"] is True, str(meter)[:200])
        code, _ = req("DELETE", f"/api/projects/{proj_a}", headers=user_headers(ua))
        check("delete-project", code == 200, str(code))
        code, meter = req("GET", "/api/me/storage", headers=user_headers(ua))
        check("meter-shows-freed-space", code == 200 and meter["usage_bytes"] == 0, str(meter)[:200])
        check("restore-plan-creator", set_plan(ua, "creator"))
        code, up3 = req_upload(ua, VIDEO)
        check("same-upload-accepted-after-delete", code == 202, str(code) + str(up3)[:200])
        proj_a2 = (up3.get("project") or {}).get("id")
        reset_limits()

        # --- credits interplay --------------------------------------------------
        # UA: full storage (zero plan again) BUT credits granted -> storage error, not credits.
        check("downgrade-to-zero-again", set_plan(ua, "zero"))
        code, rej = req_upload(ua, VIDEO)
        check("full-storage-with-credits-is-storage-error",
              code == 422 and "Storage full" in str(rej.get("detail", ""))
              and "run out of" not in str(rej.get("detail", "")), str(rej)[:300])
        check("restore-plan-creator-2", set_plan(ua, "creator"))
        # UC: free storage but no weekly minutes -> weekly-limit error.
        # WEEKLY-ONLY (2026-11-23): the monthly credits gate is gone —
        # the "nocredits" seed plan carries no weekly_minutes (None =
        # unlimited), so the zero allowance comes from an admin
        # override of weekly_minutes=0, and the block surfaces at
        # ANALYZE (upload itself never spends minutes). A 15 s video
        # (0.25 min) is longer than the whole 0-minute weekly limit,
        # so the code is VIDEO_EXCEEDS_WEEKLY_LIMIT.
        check("set-weekly-zero-uc", set_override(uc, {"weekly_minutes": 0}))
        code, up_uc = req_upload(uc, VIDEO)
        check("no-weekly-upload-accepted", code == 202, str(code) + str(up_uc)[:200])
        pid_uc = (up_uc.get("project") or {}).get("id")
        code, rej = req("POST", f"/api/projects/{pid_uc}/analyze", headers=user_headers(uc))
        check("no-weekly-minutes-is-weekly-error",
              code == 422 and (rej.get("detail") or {}).get("code") in
              ("WEEKLY_LIMIT", "VIDEO_EXCEEDS_WEEKLY_LIMIT"), f"{code} {rej}"[:300])
        reset_limits()

        # --- sweeper via HTTP ----------------------------------------------------
        code, up4 = req_upload(ud, VIDEO)
        check("instant-plan-upload-accepted", code == 202, str(code))
        proj_d = (up4.get("project") or {}).get("id")
        time.sleep(2)
        code, dry = req("POST", "/api/admin/storage/sweep?dry_run=true", headers=ADMIN)
        check("http-dry-run-lists-expired",
              code == 200 and any(d["project_id"] == proj_d for d in dry.get("would_delete", [])),
              str(dry)[:300])
        code, still = req("GET", f"/api/projects/{proj_d}", headers=user_headers(ud))
        check("http-dry-run-deletes-nothing", code == 200, str(code))
        code, swept = req("POST", "/api/admin/storage/sweep", headers=ADMIN)
        check("http-sweep-deletes-expired",
              code == 200 and any(d["project_id"] == proj_d for d in swept.get("deleted", [])),
              str(swept)[:300])
        code, _ = req("GET", f"/api/projects/{proj_d}", headers=user_headers(ud))
        check("http-swept-project-gone", code == 404, str(code))
        code, meter = req("GET", "/api/me/storage", headers=user_headers(ud))
        check("http-swept-storage-freed", meter["usage_bytes"] == 0, str(meter)[:200])
        audit_log = (tmp / "admin_audit.log").read_text() if (tmp / "admin_audit.log").exists() else ""
        check("http-sweep-audit-row", '"storage_sweep_deleted"' in audit_log)
        reset_limits()

        # --- Permanent never swept ------------------------------------------------
        code, up5 = req_upload(ue, VIDEO)
        check("enterprise-upload-accepted", code == 202, str(code))
        proj_e = (up5.get("project") or {}).get("id")
        code, swept2 = req("POST", "/api/admin/storage/sweep", headers=ADMIN)
        check("http-sweep-skips-permanent",
              code == 200 and all(d["project_id"] != proj_e for d in swept2.get("deleted", [])),
              str(swept2)[:200])
        code, _ = req("GET", f"/api/projects/{proj_e}", headers=user_headers(ue))
        check("http-permanent-project-kept", code == 200, str(code))
        reset_limits()

        # --- settings endpoints ------------------------------------------------------
        code, settings = req("GET", "/api/admin/storage/settings", headers=ADMIN)
        check("settings-defaults", code == 200 and settings == {"enabled": True, "interval_hours": 24},
              str(settings))
        code, settings = req("PATCH", "/api/admin/storage/settings",
                             body={"interval_hours": 48}, headers=ADMIN)
        check("settings-patch-48", code == 200 and settings.get("interval_hours") == 48, str(settings))
        code, _ = req("PATCH", "/api/admin/storage/settings",
                      body={"interval_hours": 0}, headers=ADMIN)
        check("settings-patch-0-rejected", code == 422, str(code))
        code, settings = req("PATCH", "/api/admin/storage/settings",
                             body={"interval_hours": 24, "enabled": True}, headers=ADMIN)
        check("settings-restored", code == 200 and settings.get("interval_hours") == 24, str(settings))
        reset_limits()

        # --- admin storage_gb edit: proof it governs enforcement ---------------------
        code, plans = req("GET", "/api/admin/plans", headers=ADMIN)
        flex = next((p for p in plans if p["slug"] == "flex"), {}) if code == 200 else {}
        check("admin-flex-starts-10", flex.get("storage_gb") == 10, str(flex.get("storage_gb")))
        code, patched = req("PATCH", "/api/admin/plans/flex",
                            body={"storage_gb": 0}, headers=ADMIN)
        check("admin-patch-storage-gb-0", code == 200 and patched.get("storage_gb") == 0,
              str(code) + str(patched)[:200])
        code, rej = req_upload(uf, VIDEO)
        check("enforcement-uses-new-limit-0",
              code == 422 and "Storage full" in str(rej.get("detail", "")), str(rej)[:200])
        code, patched = req("PATCH", "/api/admin/plans/flex",
                            body={"storage_gb": 10}, headers=ADMIN)
        check("admin-patch-storage-gb-10", code == 200 and patched.get("storage_gb") == 10)
        code, up6 = req_upload(uf, VIDEO)
        check("enforcement-uses-restored-limit-10", code == 202, str(code))
        proj_f = (up6.get("project") or {}).get("id")
        code, plans = req("GET", "/api/plans")
        by_slug = {p["slug"]: p for p in plans} if code == 200 else {}
        check("public-plans-show-10-no-restart", by_slug.get("flex", {}).get("storage_gb") == 10)
        reset_limits()

        # --- delete never touches credits (HTTP) ---------------------------------------
        code, bal_before = req("GET", "/api/billing/credits", headers=user_headers(uf))
        code, _ = req("DELETE", f"/api/projects/{proj_f}", headers=user_headers(uf))
        check("http-delete-project", code == 200, str(code))
        code, bal_after = req("GET", "/api/billing/credits", headers=user_headers(uf))
        check("http-delete-no-credit-change",
              code == 200 and bal_after.get("minutes_used") == bal_before.get("minutes_used")
              and bal_after.get("clips_used") == bal_before.get("clips_used"), str(bal_after)[:200])
        code, meter = req("GET", "/api/me/storage", headers=user_headers(uf))
        check("http-delete-frees-storage", meter["usage_bytes"] == 0, str(meter)[:200])
        # Other users' leftovers still intact.
        code, meter_b = req("GET", "/api/me/storage", headers=user_headers(ub))
        check("http-other-user-files-intact", meter_b["usage_bytes"] == VIDEO_SIZE,
              str(meter_b)[:200])
        code, _ = req("DELETE", f"/api/projects/{proj_b}", headers=user_headers(ub))
        check("cleanup-delete-b", code == 200, str(code))
        code, _ = req("DELETE", f"/api/projects/{proj_a2}", headers=user_headers(ua))
        check("cleanup-delete-a2", code == 200, str(code))
        code, _ = req("DELETE", f"/api/projects/{proj_e}", headers=user_headers(ue))
        check("cleanup-delete-e", code == 200, str(code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    return _finish()


def _finish():
    print(f"\n== storage management: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:", ", ".join(failures))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
