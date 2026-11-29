"""Phase 7 team-workspaces tests: minutes — pool, member caps,
workspace top-up buckets, usage endpoints, concurrency (spec §4,
§10.3).

Own uvicorn on :8173 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches
the live backend/data/ files or the live dev servers).

Minutes are exercised in-process (check_and_reserve with fake
project dicts, duration_sec set) for deterministic pool/cap/
concurrency assertions, and over HTTP for the role gates and the
usage endpoints. A real video upload + analyze is used once, for
the Viewer/Editor analyze gate.

Run: python3 tests/test_workspace_minutes.py   (from backend/)
"""
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

PORT = 8173
BASE = f"http://127.0.0.1:{PORT}"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

OWNER = "min-owner@test.com"
ED = "min-editor@test.com"
VIEWER = "min-viewer@test.com"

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


def make_video(path: Path, seconds: int) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=10",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-c:a", "aac", "-shortest", str(path)],
        check=True, timeout=300)


def upload_video(email: str, video_path: Path, workspace_id: str | None = None):
    """Upload a video; returns (status, body)."""
    boundary = "----shortsage-test-" + secrets.token_hex(8)
    data = video_path.read_bytes()
    parts = []
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\n"
                 f"minutes test\r\n".encode())
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n"
                 f"starter\r\n".encode())
    if workspace_id:
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"workspace_id\"\r\n\r\n"
                     f"{workspace_id}\r\n".encode())
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                 f"filename=\"test.mp4\"\r\nContent-Type: video/mp4\r\n\r\n".encode()
                 + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    r = urllib.request.Request(BASE + "/api/upload", data=body, method="POST")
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


def main():
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-ws-min-"))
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
    from app import subscriptions as subs  # noqa: E402
    from app import topups as topups_mod  # noqa: E402
    from app import usage_limits as ul  # noqa: E402
    from app import workspaces as w  # noqa: E402

    aa.set_admin_credential(ADMIN_EMAIL, ADMIN_PASSWORD)
    auth_methods_mod.update_methods(email_verification_enabled=False)
    subs.set_plan(OWNER, "studio-pro")  # 350 min/week pool
    subs.set_plan(ED, "starter")
    subs.set_plan(VIEWER, "starter")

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

        ws = w.create_workspace("Minutes Team", OWNER)
        ws_id = ws["id"]
        for email, role in ((ED, "editor"), (VIEWER, "viewer")):
            _p, raw = w.create_invite(ws_id, email, role, False, OWNER)
            code, body = req("POST", "/api/workspaces/invites/accept",
                             {"token": raw}, email=email)
            assert code == 200, (email, body)
        proj = {"id": "min-proj-1", "duration_sec": 300, "workspace_id": ws_id,
                "user_email": ED}

        # --- (a) pool reserve + charge/release tagging
        print("== (a) pool reserve, charge/release tagging ==")
        r = ul.check_and_reserve(ED, "min-proj-1", 5, workspace_id=ws_id)
        check("editor reserves 5 from the pool",
              r["minutes"] == 5 and r["topup_used"] == 0, str(r))
        usage = ul.get_usage(ED, workspace_id=ws_id)
        check("workspace usage shows 5 used of 350, members listed",
              usage["weekly"]["used"] == 5 and usage["weekly"]["limit"] == 350
              and usage["workspace_id"] == ws_id
              and any(m["email"] == ED and m["used"] == 5 for m in usage["members"]),
              str(usage))
        personal = ul.get_usage(ED)
        check("personal usage is untouched by the workspace reserve (0 used)",
              personal["weekly"]["used"] == 0, str(personal))
        ul.charge_reserve(r["reserve_id"], 4.0)
        rows = json.loads((tmp / "usage_ledger.json").read_text())["rows"]
        tagged = [x for x in rows if x["kind"] in ("charge", "release")]
        check("charge + release rows copy workspace_id + member_email",
              tagged and all(x.get("workspace_id") == ws_id and x.get("member_email") == ED
                             for x in tagged), str(tagged))
        usage = ul.get_usage(ED, workspace_id=ws_id)
        check("pool used is 4 after charging 4 of 5",
              usage["weekly"]["used"] == 4, str(usage["weekly"]))
        r2 = ul.check_and_reserve(ED, "min-proj-1", 3, workspace_id=ws_id)
        ul.release_reserve(r2["reserve_id"])
        usage = ul.get_usage(ED, workspace_id=ws_id)
        check("releasing a reserve returns the minutes (still 4)",
              usage["weekly"]["used"] == 4, str(usage["weekly"]))

        # --- (b) member cap, before pool
        print("== (b) member cap ==")
        w.set_member_cap(ws_id, ED, 5.0, OWNER)
        try:
            ul.check_and_reserve(ED, "min-proj-1", 2, workspace_id=ws_id)
            check("cap blocks at 4 of 5 (MEMBER_CAP_LIMIT)", False, "reserve should have raised")
        except ul.LimitError as e:
            check("cap blocks at 4 of 5 (MEMBER_CAP_LIMIT)",
                  e.code == "MEMBER_CAP_LIMIT" and "4 of your 5 minutes" in e.message
                  and e.resets_at is not None, f"{e.code} {e.message}")
        r3 = ul.check_and_reserve(ED, "min-proj-1", 1, workspace_id=ws_id)
        check("1 minute still fits under the cap", r3["minutes"] == 1, str(r3))
        ul.charge_reserve(r3["reserve_id"], 1.0)
        # Cap fires before the pool: pool has 345 left, cap is full.
        try:
            ul.check_and_reserve(ED, "min-proj-1", 5, workspace_id=ws_id)
            check("cap fires before pool (pool has room, cap is full)", False, "should raise")
        except ul.LimitError as e:
            check("cap fires before pool (pool has room, cap is full)",
                  e.code == "MEMBER_CAP_LIMIT", f"{e.code} {e.message}")
        w.set_member_cap(ws_id, ED, None, OWNER)

        # --- (c) pool exhaustion + workspace top-up + personal buckets
        # NOTE: the weekly limit snapshots the HIGHEST value seen
        # this week (a mid-week downgrade never cuts the allowance),
        # so the small pool needs a FRESH owner whose override is
        # set BEFORE any reserve lands.
        print("== (c) pool exhaustion and workspace top-ups ==")
        OWNER2 = "min-owner2@test.com"
        subs.set_plan(OWNER2, "studio-pro")
        ul.set_overrides(OWNER2, {"weekly_minutes": 6.0}, "minutes suite", ADMIN_EMAIL)
        ws_c = w.create_workspace("Small Pool", OWNER2)
        ws_c_id = ws_c["id"]
        _p, raw = w.create_invite(ws_c_id, ED, "editor", False, OWNER2)
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw}, email=ED)
        assert code == 200, body
        ul.check_and_reserve(ED, "min-proj-c", 5, workspace_id=ws_c_id)
        try:
            ul.check_and_reserve(ED, "min-proj-c", 2, workspace_id=ws_c_id)
            check("pool exhausted (6 limit, 5 used) is WEEKLY_LIMIT", False, "should raise")
        except ul.LimitError as e:
            check("pool exhausted (6 limit, 5 used) is WEEKLY_LIMIT",
                  e.code == "WEEKLY_LIMIT", f"{e.code} {e.message}")
        # A personal top-up for the editor must NOT unblock the pool.
        import time as _time
        ul.grant_topup(ED, 60, int(_time.time()) + 86400, "personal topup")
        try:
            ul.check_and_reserve(ED, "min-proj-c", 2, workspace_id=ws_c_id)
            check("personal top-up never spendable in a workspace", False, "should raise")
        except ul.LimitError as e:
            check("personal top-up never spendable in a workspace",
                  e.code == "WEEKLY_LIMIT", f"{e.code} {e.message}")
        check("personal bucket still full after the refused reserve",
              topups_mod.total_extra_minutes(ED) == 60,
              str(topups_mod.total_extra_minutes(ED)))
        # A workspace grant unblocks it, drawn from the ws: bucket.
        code, body = req("POST", f"/api/admin/workspaces/{ws_c_id}/grant-minutes",
                         {"minutes": 10, "expiry_days": 90, "reason": "suite grant"},
                         headers=ADMIN)
        check("admin workspace grant 200, source admin_grant",
              code == 200 and body.get("topup_minutes") == 10, f"{code} {body}")
        r4 = ul.check_and_reserve(ED, "min-proj-c", 2, workspace_id=ws_c_id)
        check("workspace top-up unblocks the reserve (1.0 from bucket)",
              r4["minutes"] == 2 and r4["topup_used"] == 1.0, str(r4))
        ul.charge_reserve(r4["reserve_id"], 2.0)
        check("workspace bucket dropped by exactly the excess (10 -> 9)",
              topups_mod.total_extra_minutes(f"ws:{ws_c_id}") == 9,
              str(topups_mod.total_extra_minutes(f"ws:{ws_c_id}")))
        # Referral/promo buckets are refused for ws: owners.
        try:
            topups_mod.create_bucket(f"ws:{ws_c_id}", "referral", 10,
                                     __import__("datetime").datetime.now(
                                         __import__("datetime").timezone.utc)
                                     + __import__("datetime").timedelta(days=30))
            check("referral bucket refused for ws: owner", False, "should raise")
        except ValueError:
            check("referral bucket refused for ws: owner", True)
        reset_limits()

        # --- (d) usage endpoints + role gates
        print("== (d) usage endpoints ==")
        code, body = req("GET", f"/api/usage?workspace_id={ws_id}", email=OWNER)
        check("owner GET /api/usage?workspace_id= shows the pool",
              code == 200 and body.get("workspace_id") == ws_id
              and body.get("weekly", {}).get("limit") == 350, f"{code} {body}")
        code, body = req("GET", f"/api/usage?workspace_id={ws_id}", email=ED)
        check("editor GET /api/usage?workspace_id= is 403", code == 403, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/usage", email=ED)
        check("editor GET /api/workspaces/{id}/usage is 403", code == 403, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_id}/usage", email=OWNER)
        check("owner GET /api/workspaces/{id}/usage is 200",
              code == 200 and body.get("workspace_id") == ws_id, f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_c_id}/topups", email=OWNER2)
        check("workspace topups lists the ws: bucket only",
              code == 200 and body.get("topup_minutes") == 9
              and len(body.get("buckets", [])) == 1
              and body["buckets"][0].get("source") == "admin_grant"
              and body["buckets"][0].get("minutes_remaining") == 9,
              f"{code} {body}")
        code, body = req("GET", f"/api/workspaces/{ws_c_id}/topups", email=ED)
        check("editor cannot list workspace topups (403)", code == 403, f"{code} {body}")
        reset_limits()

        # --- (e) pool concurrency: 10 threads, pool 20, 5-min jobs -> 4 win
        # Fresh owner again: the override must be set before any
        # reserve snapshots the week's limit.
        print("== (e) pool concurrency ==")
        OWNER3 = "min-owner3@test.com"
        subs.set_plan(OWNER3, "studio-pro")
        ul.set_overrides(OWNER3, {"weekly_minutes": 20.0}, "race", ADMIN_EMAIL)
        ws2 = w.create_workspace("Race Pool", OWNER3)
        ws2_id = ws2["id"]
        _p, raw = w.create_invite(ws2_id, ED, "editor", False, OWNER3)
        code, body = req("POST", "/api/workspaces/invites/accept",
                         {"token": raw}, email=ED)
        assert code == 200, body
        ul.set_overrides(OWNER, {"weekly_minutes": 20.0}, "race", ADMIN_EMAIL)
        results = []

        def _reserve_one(i):
            try:
                rr = ul.check_and_reserve(ED, f"race-proj-{i}", 5, workspace_id=ws2_id)
                results.append((i, True, rr["reserve_id"]))
            except ul.LimitError as e:
                results.append((i, False, e.code))

        threads = [threading.Thread(target=_reserve_one, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        wins = [r for r in results if r[1]]
        check("exactly 4 of 10 concurrent 5-min reserves succeed at pool 20",
              len(wins) == 4, f"results={results}")
        check("the 6 losers all get WEEKLY_LIMIT",
              all(r[2] == "WEEKLY_LIMIT" for r in results if not r[1]),
              f"results={results}")
        usage2 = ul.get_usage(ED, workspace_id=ws2_id)
        check("pool used is exactly 20 after the race",
              usage2["weekly"]["used"] == 20, str(usage2["weekly"]))
        reset_limits()

        # --- (f) analyze role gate over HTTP (real upload)
        print("== (f) analyze role gate ==")
        video = tmp / "min30.mp4"
        make_video(video, 30)
        code, up = upload_video(OWNER, video, workspace_id=ws_id)
        check("owner uploads a 30s video into the workspace",
              code == 202 and up.get("project", {}).get("workspace_id") == ws_id,
              f"{code} {up}")
        proj_id = up.get("project", {}).get("id")
        job_id = (up.get("job") or {}).get("id")
        # Wait for the upload validation job: analyze refuses a
        # project whose source is still being checked.
        ready = False
        for _ in range(40):
            code_j, job = req("GET", f"/api/jobs/{job_id}/progress", email=OWNER)
            if code_j == 200 and job.get("status") in ("done", "failed", "cancelled"):
                ready = job.get("status") == "done"
                break
            time.sleep(3)
        check("upload validation job finished", ready, f"{code_j} {job}")
        used_before = ul.get_usage(ED, workspace_id=ws_id)["weekly"]["used"]
        code, body = req("POST", f"/api/projects/{proj_id}/analyze", {}, email=VIEWER)
        check("viewer analyze is 403 (before any reserve)",
              code == 403, f"{code} {body}")
        used_after = ul.get_usage(ED, workspace_id=ws_id)["weekly"]["used"]
        check("viewer attempt reserved nothing",
              used_after == used_before, f"{used_before} -> {used_after}")
        code, body = req("POST", f"/api/projects/{proj_id}/analyze", {}, email=ED)
        check("editor analyze is not 403 (202 queued)",
              code == 202, f"{code} {body}")
        reset_limits()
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
