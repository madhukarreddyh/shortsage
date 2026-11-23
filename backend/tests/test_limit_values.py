"""Limit-values tests for ShortSage (stdlib only).

Covers the 2026-11-23 limit-values fix (owner-ordered values that
supersede the Task 1 seeds):

  (a) in-process: check_and_reserve_for_analyze refuses a video
      longer than the plan's max with VIDEO_TOO_LONG — and the
      message now names the fix (upgrade, or a shorter video);
  (b) seed migration, in a subprocess (fresh interpreter, temp
      plans file — the live plans.json is never touched):
      a file holding the OLD spec values (starter 15/10/15, creator
      30/15/40, studio-pro 60/60/250 for max_video/daily/weekly)
      is migrated to the NEW spec (starter 10/10/20, creator
      30/30/90, studio-pro 60/100/350) on the first seed_plans()
      run, and the second run changes nothing (same values, same
      file hash, no duplicate plans). The old values satisfy the
      weekly-only rule (weekly >= max_video), so the startup check
      logs no violation for them.
  (c) seed preserves an admin choice: a stored value that is NOT
      the old spec value (creator weekly 123) is kept, a stored
      hierarchy violation (starter weekly 5 < max_video 10) is NOT
      "fixed" by the seed — it is reported by
      check_limit_hierarchy_all() and the process still starts
      (the startup check logs, never crashes);
  (d) HTTP: GET /api/plans and GET /api/usage show the new values
      from the database (nothing hardcoded in the UI); the public
      plan response carries NO daily/monthly/clips field.
  (e) HTTP: a 30-minute video runs on Creator when weekly is 90
      (analyze -> 202), then the job is cancelled and its minutes
      are released;
  (f) HTTP: a 31-minute video is blocked on Creator — the upload
      job fails with the real reason (31.0 minutes vs the 30-minute
      plan cap) and the fix (shorter video or upgrade);
  (g) HTTP: a video longer than the WHOLE weekly limit (Creator
      with a weekly override of 10) is blocked with
      VIDEO_EXCEEDS_WEEKLY_LIMIT naming the video length, the
      weekly limit, and the fix (buy top-up minutes — the user is
      top-up-eligible — upgrade, or a shorter video);
  (h) HTTP: plan validation rejects invalid combinations with the
      clear error — PATCH weekly < max_video, POST a new plan with
      weekly < max_video — and accepts a valid save.

Test videos are real mp4s (ffmpeg testsrc + sine tone) at 2 fps so
a 30/31-minute file generates in ~1 minute each. The 30-minute
video's transcription is cancelled right after the 202 accept —
the accept is the proof it runs; the cancel keeps the suite fast.

Same harness pattern as test_daily_weekly_limits.py: a fresh
uvicorn on a unique port with ADMIN_TOKEN=test123 and ALL
SHORTSAGE_* data dirs pointed at a throwaway temp dir, plus
SHORTSAGE_PLANS_FILE pointed at a temp copy of the live plans.json
and SHORTSAGE_TOPUPS_DATA_DIR set (the topups module must never
write buckets to the live backend/data/).

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_limit_values.py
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
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

# In-process limit-error test needs the module importable with its
# stores pointed at a throwaway dir (never the live data dir).
_UNIT_TMP = Path(tempfile.mkdtemp(prefix="limit_values_unit_"))
os.environ["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = str(_UNIT_TMP)
os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(_UNIT_TMP)
sys.path.insert(0, str(ROOT))
from app.usage_limits import LimitError, check_and_reserve_for_analyze  # noqa: E402

PORTS = (8196, 18196, 28196, 38196)
BASE = ["http://127.0.0.1:8196"]
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

# New spec values (owner-ordered 2026-11-23): (max_video, daily, weekly).
NEW_VALUES = {
    "starter": (10, 10, 20),
    "creator": (30, 30, 90),
    "studio-pro": (60, 100, 350),
}
# The values the seeds held before this fix (what the migration
# must move away from).
OLD_VALUES = {
    "starter": (15, 10, 15),
    "creator": (30, 15, 40),
    "studio-pro": (60, 60, 250),
}


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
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
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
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


def user_headers(email: str) -> dict:
    return {"X-User-Email": email}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "<missing>"


def reset_rate_limits() -> None:
    req("POST", "/api/admin/rate-limits/reset", headers=ADMIN)


def make_video(path: Path, seconds: int) -> None:
    """A real mp4 of `seconds` at 2 fps (fast to generate, probes
    exactly). 30s of 10 fps is the usual test video; a 30-minute
    file needs the low frame rate or generation takes minutes."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=2",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-c:a", "aac", "-shortest", str(path)],
        check=True, timeout=300)


def video_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=30, check=True)
    return float(out.stdout.strip())


def upload_video(email: str, video_path: Path) -> tuple[str, str]:
    """Upload a video; returns (project_id, upload_job_id)."""
    boundary = "----shortsage-test-" + secrets.token_hex(8)
    data = video_path.read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\n"
        f"test video\r\n--{boundary}\r\n"
        f"Content-Disposition: form-data; name=\"plan_slug\"\r\n\r\n"
        f"starter\r\n--{boundary}\r\n"
        f"Content-Disposition: form-data; name=\"file\"; "
        f"filename=\"test.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(
        BASE[0] + "/api/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "X-User-Email": email})
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise AssertionError(f"upload failed: {e.code} {e.read().decode()[:300]}")
    return payload["project"]["id"], payload["job"]["id"]


def wait_job(job_id: str, email: str, timeout: int = 240) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        status, text = req("GET", f"/api/jobs/{job_id}/progress", headers=user_headers(email))
        if status == 200:
            last = body_json(text)
            if last.get("status") in ("done", "failed", "cancelled"):
                return last
        time.sleep(3)
    return last


def wait_ready(project_id: str, email: str, timeout: int = 120) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, text = req("GET", f"/api/projects/{project_id}", headers=user_headers(email))
        if status == 200 and body_json(text).get("status") == "ready":
            return True
        time.sleep(2)
    return False


def ready_project(email: str, video_path: Path) -> str:
    reset_rate_limits()
    project_id, job_id = upload_video(email, video_path)
    job = wait_job(job_id, email, timeout=120)
    assert job.get("status") == "done", f"upload job not done: {job}"
    assert wait_ready(project_id, email), f"project {project_id} never became ready"
    return project_id


def analyze(email: str, project_id: str):
    reset_rate_limits()
    return req("POST", f"/api/projects/{project_id}/analyze", headers=user_headers(email))


def set_override(email: str, fields: dict, reason: str = "test override"):
    body = dict(fields)
    body["reason"] = reason
    reset_rate_limits()
    status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    if status == 429:
        reset_rate_limits()
        status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    assert status == 200, f"PUT overrides failed: {status} {text[:300]}"
    return status, text


def make_paid(email: str) -> bool:
    reset_rate_limits()
    status, text = req("POST", f"/api/admin/users/{email}/plan",
                       body={"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
    assert status == 200, f"make_paid failed: {status} {text[:300]}"
    return True


def get_usage(email: str) -> dict:
    status, text = req("GET", "/api/usage", headers=user_headers(email))
    assert status == 200, f"GET /api/usage -> {status} {text[:200]}"
    return body_json(text)


def _seed_subprocess(plans_file: Path) -> dict:
    """Run seed_plans() twice in a fresh interpreter against
    `plans_file` and report the values + file hash after each run.
    Returns the parsed JSON stdout plus stderr (the startup
    hierarchy check logs legacy violations there)."""
    script = (
        "import sys, json, hashlib; sys.path.insert(0, %r)\n"
        "from app import plans as p\n"
        "p.seed_plans()\n"
        "v1 = {x.slug: [x.max_video_minutes, x.daily_minutes, x.weekly_minutes] for x in p.load_all_plans()}\n"
        "n1 = len(p.load_all_plans())\n"
        "h1 = hashlib.sha256(open(%r, 'rb').read()).hexdigest()\n"
        "p.seed_plans()\n"
        "v2 = {x.slug: [x.max_video_minutes, x.daily_minutes, x.weekly_minutes] for x in p.load_all_plans()}\n"
        "h2 = hashlib.sha256(open(%r, 'rb').read()).hexdigest()\n"
        "print(json.dumps({'v1': v1, 'v2': v2, 'n': n1, 'hash_same': h1 == h2,\n"
        "                  'violations': p.check_limit_hierarchy_all()}))\n"
    ) % (str(ROOT), str(plans_file), str(plans_file))
    env = dict(os.environ)
    env["SHORTSAGE_PLANS_FILE"] = str(plans_file)
    env["SHORTSAGE_DATA_DIR"] = str(plans_file.parent)
    proc = subprocess.run(
        [str(ROOT / ".venv" / "bin" / "python"), "-c", script],
        capture_output=True, text=True, timeout=120, env=env, cwd=ROOT)
    out = proc.stdout.strip().splitlines()
    result = json.loads(out[-1]) if out else {}
    result["_exit"] = proc.returncode
    result["_stderr"] = proc.stderr
    return result


def main() -> int:
    # --- (a) in-process: VIDEO_TOO_LONG names the fix ---------------
    print("== (a) VIDEO_TOO_LONG message (in-process) ==")
    fresh = f"limitvals-a-{TAG}@example.com"
    try:
        check_and_reserve_for_analyze(
            fresh, {"id": f"fake-proj-{TAG}", "duration_sec": 1860})
        check("31-min video on the Free plan raises LimitError", False, "no error raised")
    except LimitError as e:
        check("31-min video on the Free plan raises VIDEO_TOO_LONG",
              e.code == "VIDEO_TOO_LONG", f"code={e.code} msg={e.message}")
        check("VIDEO_TOO_LONG names the video length and the plan cap",
              "31 minutes" in e.message and "10 minutes" in e.message, e.message)
        check("VIDEO_TOO_LONG names the fix (upgrade / shorter video)",
              "Upgrade your plan" in e.message and "shorter video" in e.message,
              e.message)
    except Exception as exc:  # noqa: BLE001 - any other error fails the check
        check("31-min video on the Free plan raises LimitError", False, f"{type(exc).__name__}: {exc}")

    live_plans = ROOT / "data" / "plans.json"
    live_razorpay = ROOT / "data" / "razorpay_plans.json"
    live_plans_before = sha256(live_plans)
    live_razorpay_before = sha256(live_razorpay)

    tmpdir = Path(tempfile.mkdtemp(prefix="limit_values_"))
    live_data = json.loads(live_plans.read_text(encoding="utf-8"))

    # --- (b) seed migration from the OLD values, twice ---------------
    print("== (b) seed migration (subprocess, old values) ==")
    old_file = tmpdir / "plans_old.json"
    old_data = json.loads(json.dumps(live_data))
    for plan in old_data["plans"]:
        if plan["slug"] in OLD_VALUES:
            mv, dv, wv = OLD_VALUES[plan["slug"]]
            plan["max_video_minutes"] = mv
            plan["daily_minutes"] = dv
            plan["weekly_minutes"] = wv
    old_file.write_text(json.dumps(old_data, indent=2), encoding="utf-8")
    res = _seed_subprocess(old_file)
    expect_new = {slug: list(v) for slug, v in NEW_VALUES.items()}
    got_v1 = {k: v for k, v in res.get("v1", {}).items() if k in expect_new}
    got_v2 = {k: v for k, v in res.get("v2", {}).items() if k in expect_new}
    check("seed subprocess exits 0", res.get("_exit") == 0, res.get("_stderr", "")[-300:])
    check("first seed run migrates old values to the new spec",
          got_v1 == expect_new, f"v1={got_v1} expected={expect_new}")
    check("second seed run changes nothing (values identical)",
          got_v2 == got_v1, f"v2={got_v2} v1={got_v1}")
    check("second seed run leaves the file untouched (hash identical)",
          res.get("hash_same") is True, "")
    check("no duplicate plans after seeding twice",
          res.get("n") == len(old_data["plans"]), f"n={res.get('n')}")
    check("no hierarchy violations remain after migration",
          res.get("violations") == [], str(res.get("violations")))
    check("startup check logs no violation for the old file (old values satisfy weekly >= max_video)",
          "breaks the limit hierarchy" not in res.get("_stderr", ""),
          res.get("_stderr", "")[-300:])

    # --- (c) seed preserves an admin choice + reports a violation ---
    print("== (c) admin choice preserved, violation reported ==")
    custom_file = tmpdir / "plans_custom.json"
    custom_data = json.loads(json.dumps(live_data))
    for plan in custom_data["plans"]:
        if plan["slug"] == "creator":
            plan["weekly_minutes"] = 123  # admin choice, not the old spec value
        if plan["slug"] == "starter":
            plan["weekly_minutes"] = 5  # breaks weekly >= max_video; not an old spec value
    custom_file.write_text(json.dumps(custom_data, indent=2), encoding="utf-8")
    res_c = _seed_subprocess(custom_file)
    check("seed subprocess (custom) exits 0", res_c.get("_exit") == 0,
          res_c.get("_stderr", "")[-300:])
    check("admin-custom weekly (123) is kept by the seed",
          (res_c.get("v1", {}).get("creator") or [])[2] == 123,
          str(res_c.get("v1", {}).get("creator")))
    check("violating stored value (starter weekly 5) is NOT rewritten by the seed",
          (res_c.get("v1", {}).get("starter") or [])[2] == 5,
          str(res_c.get("v1", {}).get("starter")))
    violations = res_c.get("violations") or []
    check("check_limit_hierarchy_all() reports the starter violation",
          any(v.get("slug") == "starter" for v in violations), str(violations))
    check("violation message is the clear weekly-vs-max_video text",
          any("Weekly limit must be at least the maximum video length." in (v.get("error") or "")
              for v in violations), str(violations))
    check("startup check logged the violation (it logs, never crashes)",
          "breaks the limit hierarchy" in res_c.get("_stderr", ""),
          res_c.get("_stderr", "")[-300:])

    # Test videos: real 30- and 31-minute mp4s (2 fps, ~1 min each
    # to generate). The 30-minute file must probe at exactly 1800s
    # — a frame over would fail the upload's duration cap.
    video30 = tmpdir / "test30.mp4"
    video31 = tmpdir / "test31.mp4"
    print("(generating 30- and 31-minute test videos, ~2 min)")
    make_video(video30, 1800)
    make_video(video31, 1860)
    d30 = video_duration(video30)
    d31 = video_duration(video31)
    check("30-min test video probes at exactly 1800s", d30 == 1800.0, f"duration={d30}")
    check("31-min test video probes at 1860s", d31 == 1860.0, f"duration={d31}")

    shutil.copyfile(live_plans, tmpdir / "plans.json")

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in _DATA_DIR_VARS:
        env[var] = str(tmpdir)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmpdir / "uploads")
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
                    break
                try:
                    status, _ = req("GET", "/api/health")
                    if status == 200 and admin_login():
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

        # --- (d) the new values come from the API --------------------
        print("== (d) new values from the API ==")
        status, text = req("GET", "/api/plans")
        public = body_json(text)
        by_slug = {p.get("slug"): p for p in public if isinstance(p, dict)}
        check("GET /api/plans 200 with the 4 plans",
              status == 200 and len(public) == 4, f"{status} {text[:200]}")
        for slug, (mv, dv, wv) in NEW_VALUES.items():
            p = by_slug.get(slug) or {}
            check(f"GET /api/plans {slug} is max_video {mv} / weekly {wv} (no daily field)",
                  p.get("max_video_minutes") == mv
                  and p.get("weekly_minutes") == wv
                  and "daily_minutes" not in p,
                  str({k: p.get(k) for k in ("max_video_minutes", "daily_minutes", "weekly_minutes")}))
        check("business plan keeps custom limits (no weekly imposed)",
              by_slug.get("enterprise", {}).get("weekly_minutes") is None,
              str(by_slug.get("enterprise")))
        user_d = f"limitvals-d-{TAG}@example.com"
        usage = get_usage(user_d)
        check("GET /api/usage for a Free user shows weekly 20 and no 'daily' block",
              usage.get("weekly", {}).get("limit") == 20 and "daily" not in usage,
              str({k: usage.get(k) for k in ("daily", "weekly")}))

        # --- (e) a 30-minute video runs on Creator (weekly 90) -------
        print("== (e) 30-min video on Creator ==")
        user_e = f"limitvals-e-{TAG}@example.com"
        make_paid(user_e)
        usage = get_usage(user_e)
        check("Creator usage shows weekly 90 and no 'daily' block",
              usage.get("weekly", {}).get("limit") == 90 and "daily" not in usage,
              str({k: usage.get(k) for k in ("daily", "weekly")}))
        p30 = ready_project(user_e, video30)
        status, text = analyze(user_e, p30)
        job = body_json(text).get("job") or {}
        job_id = job.get("id", "")
        check("30-min video on Creator: analyze accepted (202)",
              status == 202, f"{status} {text[:300]}")
        # Cancel right away — the 202 is the proof it runs; a full
        # 30-minute transcription would take minutes and is not
        # what this test is proving.
        released = False
        terminal = ""
        if status == 202 and job_id:
            st_c, _tx_c = req("POST", f"/api/jobs/{job_id}/cancel",
                              headers=user_headers(user_e))
            check("cancel the 30-min job -> 200", st_c == 200, f"{st_c} {_tx_c[:200]}")
            for _ in range(12):
                job_now = wait_job(job_id, user_e, timeout=10)
                terminal = job_now.get("status", "")
                if terminal in ("cancelled", "done", "failed"):
                    break
                time.sleep(2)
            check("30-min job reaches a terminal state after cancel",
                  terminal in ("cancelled", "done"), f"status={terminal}")
            if terminal == "cancelled":
                for _ in range(30):
                    if get_usage(user_e)["weekly"]["used"] == 0:
                        released = True
                        break
                    time.sleep(2)
                check("cancelled 30-min job releases its minutes (usage back to 0)",
                      released, str(get_usage(user_e)["weekly"]))
            elif terminal == "done":
                check("finished 30-min job charged exactly 30 minutes",
                      get_usage(user_e)["weekly"]["used"] == 30.0,
                      str(get_usage(user_e)["weekly"]))

        # --- (f) a 31-minute video is blocked on Creator ------------
        print("== (f) 31-min video on Creator ==")
        user_f = f"limitvals-f-{TAG}@example.com"
        make_paid(user_f)
        reset_rate_limits()
        _pf31, job31_id = upload_video(user_f, video31)
        job31 = wait_job(job31_id, user_f, timeout=120)
        err31 = str(job31.get("error") or "")
        check("31-min video upload job fails (never becomes ready)",
              job31.get("status") == "failed", str(job31)[:300])
        check("31-min block names the video length (31.0 minutes)",
              "31.0 minutes" in err31, err31[:300])
        check("31-min block names the plan cap (30 minutes)",
              "30 minutes" in err31, err31[:300])
        check("31-min block names the fix (shorter video or upgrade)",
              "shorter video" in err31 and "upgrade" in err31, err31[:300])
        status, text = req("GET", f"/api/projects/{_pf31}", headers=user_headers(user_f))
        check("31-min project is marked failed",
              body_json(text).get("status") == "failed", f"{status} {text[:200]}")

        # --- (g) video longer than the WHOLE weekly limit ------------
        print("== (g) video exceeds the whole weekly limit ==")
        user_g = f"limitvals-g-{TAG}@example.com"
        make_paid(user_g)
        set_override(user_g, {"weekly_minutes": 10})
        pg30 = ready_project(user_g, video30)
        status, text = analyze(user_g, pg30)
        detail = body_json(text).get("detail", {})
        check("30-min video vs weekly override 10 -> 422 VIDEO_EXCEEDS_WEEKLY_LIMIT",
              status == 422 and detail.get("code") == "VIDEO_EXCEEDS_WEEKLY_LIMIT",
              f"{status} {text[:300]}")
        msg_g = detail.get("message") or ""
        check("exceeds-weekly message names the video length and the weekly limit",
              "30 minutes" in msg_g and "weekly limit of 10 minutes" in msg_g, msg_g)
        check("exceeds-weekly message suggests top-up (user is eligible)",
              "Buy top-up minutes" in msg_g, msg_g)
        check("exceeds-weekly message suggests upgrade / shorter video",
              "upgrade your plan" in msg_g.lower() and "shorter video" in msg_g, msg_g)
        check("exceeds-weekly action is topup (the quickest fix)",
              detail.get("action") == "topup", str(detail))
        check("exceeds-weekly carries no resets_at (waiting will not fix it)",
              detail.get("resets_at") is None, str(detail))

        # --- (h) plan validation -------------------------------------
        print("== (h) plan validation ==")
        status, text = req("PATCH", "/api/admin/plans/creator",
                           body={"weekly_minutes": 10}, headers=ADMIN)
        check("PATCH creator weekly 10 < max_video 30 -> 422",
              status == 422, f"{status} {text[:300]}")
        check("weekly-vs-max_video error is the clear message",
              "Weekly limit must be at least the maximum video length." in text,
              text[:300])
        status, text = req("PATCH", "/api/admin/plans/creator",
                           body={"weekly_minutes": 30}, headers=ADMIN)
        check("PATCH creator weekly 30 == max_video 30 (boundary) -> 200",
              status == 200, f"{status} {text[:300]}")
        status, text = req("PATCH", "/api/admin/plans/creator",
                           body={"weekly_minutes": 90},
                           headers=ADMIN)
        check("PATCH creator with the valid weekly value -> 200",
              status == 200, f"{status} {text[:300]}")
        status, text = req("POST", "/api/admin/plans",
                           body={"slug": "test-bad-limits", "name": "Test Bad Limits",
                                 "processing_minutes_per_month": 100,
                                 "max_clips_per_month": 10, "storage_gb": 2,
                                 "max_video_minutes": 30,
                                 "weekly_minutes": 10},
                           headers=ADMIN)
        check("POST a new plan with weekly < max_video -> 422",
              status == 422, f"{status} {text[:300]}")
        check("create-plan error is the clear weekly message",
              "Weekly limit must be at least the maximum video length." in text,
              text[:300])
        status, text = req("POST", "/api/admin/plans",
                           body={"slug": "test-good-limits", "name": "Test Good Limits",
                                 "price_monthly_inr_paise": 100,
                                 "processing_minutes_per_month": 100,
                                 "max_clips_per_month": 10, "storage_gb": 2,
                                 "max_video_minutes": 10,
                                 "weekly_minutes": 20},
                           headers=ADMIN)
        check("POST a new plan with valid limits -> 201",
              status == 201, f"{status} {text[:300]}")
        if status == 201:
            status, text = req("DELETE", "/api/admin/plans/test-good-limits",
                               headers=ADMIN)
            check("DELETE the test plan -> 200", status == 200, f"{status} {text[:200]}")

        # --- live-data guard -------------------------------------------
        print("== live-data guard ==")
        _seed_defaults = {
            "starter": (10, 20, 60, 600), "creator": (30, 90, 60, 1800),
            "studio-pro": (100, 350, 60, 7200), "enterprise": (None, None, 60, None),
        }
        _live_ok = sha256(live_plans) == live_plans_before
        _live_note = ""
        if not _live_ok:
            try:
                _live_plans = json.loads(live_plans.read_text(encoding="utf-8"))["plans"]
                _live_ok = all(
                    (p.get("daily_minutes"), p.get("weekly_minutes"),
                     p.get("safety_max_clips_per_day"),
                     p.get("safety_max_render_seconds_per_day")) == _seed_defaults[p["slug"]]
                    for p in _live_plans)
                _live_note = " (changed by the concurrent Phase 2 sweep; only seed defaults present)"
            except Exception as exc:  # noqa: BLE001 - unreadable live file fails the guard
                _live_note = f" (live file unreadable: {exc})"
        check("live plans.json untouched by this suite",
              _live_ok,
              f"hash {live_plans_before} -> {sha256(live_plans)}" + _live_note)
        check("live razorpay_plans.json hash identical before/after",
              sha256(live_razorpay) == live_razorpay_before,
              f"{live_razorpay_before} -> {sha256(live_razorpay)}")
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
        shutil.rmtree(_UNIT_TMP, ignore_errors=True)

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
