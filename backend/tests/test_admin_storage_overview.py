"""Admin storage overview tests for ShortSage (stdlib only —
run with the backend venv).

Starts a fresh uvicorn on port 8174 with ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR overrides pointed at a throwaway temp dir, plus
SHORTSAGE_PLANS_FILE pointed at a temp copy of the live plans.json
(with one extra "zero" plan, storage_gb 0) — so the live
backend/data/ is never touched (verified by a hash guard: the live
storage-related files are byte-identical before and after, and the
live uploads/clips/combined/analysis dirs have identical listings).

Covers GET /api/admin/storage/overview:
  (a) total used == sum of the per-user rows; total limit == sum of
      the per-user limits;
  (b) a per-user `used` value matches storage_usage.py computed
      directly for that user — the row equals the exact on-disk file
      size (150,516 bytes for the test video) AND equals
      GET /api/me/storage for the same user;
  (c) per-user limits match that user's plan storage_gb
      (Creator 10 GB, Starter 2 GB, zero-plan 0 GB);
  (d) a user at/over their limit is flagged storage_full (a user
      downgraded to the zero plan after uploading), and users under
      their limit are not;
  (e) the numbers MOVE when a project is added/deleted (live
      computation, not cached): upload -> used rises by exactly the
      file size (and the total moves by the same delta); delete the
      project -> used falls back to 0;
  (f) unauthenticated -> 401 (and a wrong token -> 401).
  Extra: sweeper settings + last sweep come from the existing sweep
  API (defaults enabled/24h; last_sweep null until a sweep runs,
  then the POST /api/admin/storage/sweep dry-run shows up as the
  last sweep); a project owner with NO subscription record still
  appears (enumerated from projects); a GET writes no audit rows
  (read-only); a subscription-only user with no projects appears
  with 0 bytes.

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_admin_storage_overview.py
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

PORTS = (8174, 18174, 28174, 38174)
BASE = ["http://127.0.0.1:8174"]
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
VIDEO = ROOT / "tests" / "media" / "test_en.mp4"
VIDEO_SIZE = VIDEO.stat().st_size
GB = 1024 ** 3

TAG = secrets.token_hex(4)
USER_A = f"shortsage-test-storage-{TAG}a@example.com"  # creator, uploads
USER_B = f"shortsage-test-storage-{TAG}b@example.com"  # starter, no projects
USER_C = f"shortsage-test-storage-{TAG}c@example.com"  # starter, no projects
USER_D = f"shortsage-test-storage-{TAG}d@example.com"  # creator -> zero plan (storage-full)
USER_E = f"shortsage-test-storage-{TAG}e@example.com"  # live-movement test
USER_F = f"shortsage-test-storage-{TAG}f@example.com"  # project owner, record removed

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
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def body_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def req_upload(email: str, path: Path):
    """POST /api/upload with a real file (stdlib multipart)."""
    boundary = "----shortsage-storage-test-boundary"
    data = path.read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"test-video.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE[0] + "/api/upload", method="POST", data=body)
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


def overview() -> tuple[int, dict]:
    status, text = req("GET", "/api/admin/storage/overview", headers=ADMIN)
    return status, body_json(text)


def row_for(data: dict, email: str) -> dict | None:
    for row in data.get("users", []):
        if isinstance(row, dict) and row.get("email") == email:
            return row
    return None


def set_plan(email: str, plan_slug: str) -> bool:
    code, _ = req("POST", f"/api/admin/users/{email}/plan",
                 body={"plan_slug": plan_slug, "billing": "monthly"}, headers=ADMIN)
    return code == 200


def grant(email: str, minutes: int = 60, clips: int = 10) -> bool:
    # WEEKLY-ONLY (2026-11-23): the monthly credits grant is disabled
    # by design (422) — grant Extra minutes via grant-minutes instead.
    # `clips` stays in the signature for call-site compatibility; the
    # weekly system has no clip grants. The grants here only top up
    # the user's Extra minutes before they upload; the storage
    # assertions below do not depend on the grant itself.
    code, _ = req("POST", f"/api/admin/users/{email}/grant-minutes",
                  body={"minutes": minutes, "source": "promo", "expiry_days": 90,
                        "reason": "storage overview test top-up"}, headers=ADMIN)
    return code == 200


def reset_limits() -> bool:
    code, _ = req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)
    return code == 200


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "<missing>"


def dir_listing(path: Path) -> list[str]:
    if not path.exists():
        return []
    return sorted(p.name for p in path.iterdir())


def main() -> int:
    live_data = ROOT / "data"
    live_files = ["plans.json", "subscriptions.json", "notifications.json",
                  "storage_settings.json"]
    live_hashes_before = {f: sha256(live_data / f) for f in live_files}
    live_dirs = ["uploads", "clips", "combined", "analysis"]
    live_listings_before = {d: dir_listing(live_data / d) for d in live_dirs}

    tmpdir = Path(tempfile.mkdtemp(prefix="admin_storage_overview_"))
    # Temp plans store: a copy of the live file (real 4-plan catalogue)
    # plus one extra "zero" plan (storage_gb 0) for the storage-full test.
    plans = json.loads((live_data / "plans.json").read_text(encoding="utf-8"))
    zero_plan = dict(plans["plans"][0])
    zero_plan.update({"slug": "zero", "name": "Zero Storage",
                      "storage_gb": 0, "max_file_mb": 500})
    plans["plans"].append(zero_plan)
    (tmpdir / "plans.json").write_text(json.dumps(plans, indent=2), encoding="utf-8")
    # Three seeded subscribers: A creator, B + C starter (no projects).
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def sub_record(plan_slug: str) -> dict:
        return {"plan_slug": plan_slug, "status": "active", "billing": "monthly",
                "period_start": now_iso, "period_end": now_iso,
                "gateway": None, "gateway_ref": None, "updated_at": now_iso,
                "history": []}

    (tmpdir / "subscriptions.json").write_text(json.dumps({
        "users": {
            USER_A: sub_record("creator"),
            USER_B: sub_record("starter"),
            USER_C: sub_record("starter"),
        },
    }, indent=2), encoding="utf-8")

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")

    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # User identity in this suite is the local-dev X-User-Email header,
    # which only works when NO Supabase keys are configured (see
    # _identity_email) — so blank them in the server process, exactly
    # like test_storage_management.py does.
    env["SUPABASE_URL"] = ""
    env["SUPABASE_ANON_KEY"] = ""
    env["SUPABASE_SERVICE_KEY"] = ""
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmpdir / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmpdir / "plans.json")
    env["SHORTSAGE_STORAGE_SWEEP_ENABLED"] = "0"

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
                        o_status, _ = overview()
                        if o_status == 200:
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

        # --- baseline: seeded users, zero usage, sweeper defaults ------
        print("== baseline ==")
        status, data = overview()
        check("GET /api/admin/storage/overview 200", status == 200, f"{status} {str(data)[:200]}")
        check("baseline has the 3 seeded users",
              status == 200 and {r.get("email") for r in data.get("users", [])}
              == {USER_A, USER_B, USER_C},
              str([r.get("email") for r in data.get("users", [])]))
        check("baseline totals are zero",
              data.get("total_used_bytes") == 0 and data.get("total_limit_bytes") == 14 * GB
              and data.get("user_count") == 3 and data.get("storage_full_count") == 0,
              str({k: data.get(k) for k in ("total_used_bytes", "total_limit_bytes", "user_count", "storage_full_count")}))
        check("sweeper settings are the defaults (enabled, 24h)",
              data.get("sweeper") == {"enabled": True, "interval_hours": 24},
              str(data.get("sweeper")))
        check("last_sweep is null before any sweep",
              data.get("last_sweep") is None, str(data.get("last_sweep")))
        row_b = row_for(data, USER_B)
        check("subscription-only user appears with 0 bytes",
              row_b is not None and row_b.get("used_bytes") == 0
              and row_b.get("project_count") == 0 and row_b.get("storage_full") is False,
              str(row_b))

        # --- read-only: a GET writes no audit rows ----------------------
        print("== read-only ==")
        audit_path = tmpdir / "admin_audit.log"
        audit_before = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        status, _ = overview()
        audit_after = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        check("GET overview writes no audit rows",
              status == 200 and audit_before == audit_after)

        # --- (f) auth ----------------------------------------------------
        print("== (f) auth ==")
        status, _ = req("GET", "/api/admin/storage/overview")
        check("unauthenticated -> 401", status == 401, str(status))
        status, _ = req("GET", "/api/admin/storage/overview",
                        headers={"X-Admin-Token": "wrong-token"})
        check("wrong token -> 401", status == 401, str(status))

        # --- seed real usage: D uploads, then downgrades to zero --------
        print("== seed usage ==")
        check("set-plan D creator", set_plan(USER_D, "creator"))
        check("grant D minutes", grant(USER_D))
        check("grant E minutes", grant(USER_E))
        check("grant F minutes", grant(USER_F))
        check("reset upload rate limits", reset_limits())
        code, up_d = req_upload(USER_D, VIDEO)
        proj_d = (up_d.get("project") or {}).get("id")
        check("upload D accepted (202)", code == 202 and bool(proj_d),
              f"{code} {str(up_d)[:200]}")
        check("set-plan D zero (downgrade below usage)", set_plan(USER_D, "zero"))
        reset_limits()
        code, up_f = req_upload(USER_F, VIDEO)
        proj_f = (up_f.get("project") or {}).get("id")
        check("upload F accepted (202)", code == 202 and bool(proj_f),
              f"{code} {str(up_f)[:200]}")
        reset_limits()

        # --- (a) totals == sums of rows ----------------------------------
        print("== (a) totals ==")
        status, data = overview()
        rows = data.get("users", [])
        check("overview 200 after seeding", status == 200, str(status))
        check("total used == sum of per-user rows",
              data.get("total_used_bytes") == sum(r.get("used_bytes", 0) for r in rows),
              f"total={data.get('total_used_bytes')} rows={[r.get('used_bytes') for r in rows]}")
        check("total limit == sum of per-user limits",
              data.get("total_limit_bytes") == sum(r.get("limit_bytes", 0) for r in rows),
              f"total={data.get('total_limit_bytes')} rows={[r.get('limit_bytes') for r in rows]}")
        check("total percent matches used/limit",
              abs(data.get("total_percent_used", -1)
                  - round(100.0 * data["total_used_bytes"] / data["total_limit_bytes"], 2)) < 0.01,
              str(data.get("total_percent_used")))

        # --- (b) per-user used matches storage_usage.py directly ---------
        print("== (b) live computation ==")
        row_d = row_for(data, USER_D)
        check("D used == exact on-disk file size (no clips/analysis yet)",
              row_d is not None and row_d.get("used_bytes") == VIDEO_SIZE,
              f"row={row_d}")
        code, meter = req("GET", "/api/me/storage", headers={"X-User-Email": USER_D})
        meter = body_json(meter) if isinstance(meter, str) else meter
        check("D row == GET /api/me/storage for the same user",
              code == 200 and row_d is not None
              and meter.get("usage_bytes") == row_d.get("used_bytes")
              and meter.get("limit_bytes") == row_d.get("limit_bytes"),
              f"meter={str(meter)[:200]} row={row_d}")

        # --- (c) limits match plan storage_gb -----------------------------
        print("== (c) limits ==")
        row_a = row_for(data, USER_A)
        check("A (creator) limit == 10 GB",
              row_a is not None and row_a.get("limit_bytes") == 10 * GB
              and row_a.get("plan_slug") == "creator", str(row_a))
        check("B (starter) limit == 2 GB",
              row_b is not None and row_b.get("limit_bytes") == 2 * GB, str(row_b))
        check("D (zero plan) limit == 0 GB",
              row_d is not None and row_d.get("limit_bytes") == 0
              and row_d.get("plan_slug") == "zero", str(row_d))

        # --- (d) storage-full flag -----------------------------------------
        print("== (d) storage-full ==")
        check("D (used 150KB, limit 0) is flagged storage_full",
              row_d is not None and row_d.get("storage_full") is True
              and row_d.get("percent_used", 0) >= 100, str(row_d))
        check("A/B/C (under limit) are not flagged storage_full",
              all((row_for(data, e) or {}).get("storage_full") is False
                  for e in (USER_A, USER_B, USER_C)),
              str([(e, (row_for(data, e) or {}).get("storage_full")) for e in (USER_A, USER_B, USER_C)]))
        check("storage_full_count == 1",
              data.get("storage_full_count") == 1, str(data.get("storage_full_count")))

        # --- project owner with NO subscription record still appears -----
        print("== enumeration ==")
        subs_path = tmpdir / "subscriptions.json"
        subs = json.loads(subs_path.read_text(encoding="utf-8"))
        subs["users"].pop(USER_F, None)
        subs_path.write_text(json.dumps(subs, indent=2), encoding="utf-8")
        subs_now = json.loads(subs_path.read_text(encoding="utf-8"))
        check("F record removed from subscriptions.json before the call",
              USER_F not in subs_now.get("users", {}))
        status, data = overview()
        row_f = row_for(data, USER_F)
        check("project owner F still appears (enumerated from projects)",
              status == 200 and row_f is not None
              and row_f.get("used_bytes") == VIDEO_SIZE
              and row_f.get("plan_slug") == "starter",
              str(row_f))

        # --- (e) numbers MOVE on add/delete (live, not cached) ------------
        print("== (e) live movement ==")
        check("set-plan E creator", set_plan(USER_E, "creator"))
        status, before = overview()
        row_e_before = row_for(before, USER_E)
        total_before = before.get("total_used_bytes")
        check("E starts at 0 bytes",
              row_e_before is not None and row_e_before.get("used_bytes") == 0,
              str(row_e_before))
        code, up_e = req_upload(USER_E, VIDEO)
        proj_e = (up_e.get("project") or {}).get("id")
        check("upload E accepted (202)", code == 202 and bool(proj_e),
              f"{code} {str(up_e)[:200]}")
        status, after_add = overview()
        row_e_add = row_for(after_add, USER_E)
        check("E used rises by exactly the file size after upload",
              row_e_add is not None and row_e_add.get("used_bytes") == VIDEO_SIZE,
              str(row_e_add))
        check("total rises by exactly the file size after upload",
              after_add.get("total_used_bytes") == total_before + VIDEO_SIZE,
              f"{total_before} -> {after_add.get('total_used_bytes')}")
        code, _ = req("DELETE", f"/api/projects/{proj_e}", headers={"X-User-Email": USER_E})
        check("delete E project (200)", code == 200, str(code))
        status, after_del = overview()
        row_e_del = row_for(after_del, USER_E)
        check("E used falls back to 0 after delete",
              row_e_del is not None and row_e_del.get("used_bytes") == 0,
              str(row_e_del))
        check("total falls back after delete",
              after_del.get("total_used_bytes") == total_before,
              f"{after_del.get('total_used_bytes')} vs {total_before}")

        # --- last sweep: a real sweep run shows up -------------------------
        print("== last sweep ==")
        code, sweep = req("POST", "/api/admin/storage/sweep?dry_run=true", headers=ADMIN)
        check("dry-run sweep 200", code == 200, f"{code} {str(sweep)[:200]}")
        status, data = overview()
        last = data.get("last_sweep") or {}
        check("last_sweep present after a sweep run",
              status == 200 and last.get("event") == "storage_sweep_run"
              and bool(last.get("at")) and isinstance(last.get("ts"), int),
              str(last))
        check("sweeper settings still the defaults in the same response",
              data.get("sweeper") == {"enabled": True, "interval_hours": 24},
              str(data.get("sweeper")))

        # --- live-data guard -------------------------------------------
        print("== live-data guard ==")
        for f in live_files:
            check(f"live {f} hash identical before/after",
                  sha256(live_data / f) == live_hashes_before[f],
                  f"{live_hashes_before[f]} -> {sha256(live_data / f)}")
        for d in live_dirs:
            check(f"live data/{d}/ listing identical before/after",
                  dir_listing(live_data / d) == live_listings_before[d],
                  f"{live_listings_before[d]} -> {dir_listing(live_data / d)}")
        live_notif = live_data / "notifications.json"
        live_notif_text = live_notif.read_text(encoding="utf-8") if live_notif.exists() else ""
        check("live notifications.json has no test rows",
              TAG not in live_notif_text and USER_A not in live_notif_text)
        try:
            json.loads(live_notif_text or "")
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
