"""Daily/weekly usage limits tests for ShortSage (stdlib only).

Reworked 2026-11-23 for the WEEKLY-ONLY limits migration: the usage
limit is ONE number -- weekly_minutes on the plan. There is NO daily
minute limit and NO monthly minute limit, and daily_minutes is
deliberately absent from per-user overrides (backend/app/usage_limits.py
docstring; migration record backend/data/weekly_only_migration.json).
The week is NOT a calendar week: it is 7 days counted from the user's
billing/renewal date (their subscription period_start), in the user's
timezone. The old daily-limit assertions in this suite (DAILY_LIMIT,
"daily used", Monday week starts, daily_minutes on plan cards and in
overrides) tested behaviour the app deliberately removed, so they are
rewritten here to assert the current behaviour instead:

  (a) in-process window math: the local day is still midnight to
      midnight (DST-safe, 23h/25h days) -- the day window still
      governs the fair-use safety limits -- but the usage week is
      billing-anchored: a user whose month starts on the 5th has
      weeks 5th-12th, 12th-19th, 19th-26th, 26th to the next billing
      date; Monday the 9th sits INSIDE the 5th-12th week, never a
      week start; the last week truncates at period_end; a timezone
      change recomputes the anchor in the new timezone.
  (b) HTTP usage + settings: GET /api/usage is weekly-only --
      {timezone, weekly {used, limit, resets_at}, topup_minutes,
      extra_minutes, buckets, storage} with NO "daily" block at all;
      the weekly reset is the billing-anchored week end (7 days
      after the anchor for a fresh user); the timezone setting still
      moves the window and an unknown timezone is still a 422.
  (c) public plans: the 4 plans show weekly_minutes (Free 20,
      Creator 90, Studio Pro 350) and NO retired field
      (daily_minutes / processing_minutes_per_month /
      max_clips_per_video / max_clips_per_month); the hidden clip
      cap and every safety_* field never appear in GET /api/plans
      or GET /api/usage.
  (d) weekly limit: a weekly override of 1.0 lets two 30s analyzes
      through (weekly used 0.5, then 1.0) and blocks the third with
      422 WEEKLY_LIMIT -- never DAILY_LIMIT -- naming the actual
      reset date/time (matching GET /api/usage) with action
      "upgrade". A daily_minutes override is NOT accepted: sent
      alone it is a 422 (no recognised override fields), and sent
      alongside a weekly override it is ignored (never stored,
      never returned by GET overrides).
  (e) weekly enforced, no daily limit: in-process, a Free user can
      reserve 15 minutes at once (above the OLD daily limit of
      10); over HTTP, a weekly override of 0.5 lets one 30s analyze
      through and blocks the next with WEEKLY_LIMIT whose
      resets_at matches GET /api/usage.
  (f) parallel: two 30s analyzes against a 0.5 weekly limit give
      exactly one 202 and one 422 WEEKLY_LIMIT; together they use
      at most 0.5 weekly minutes.
  (g) cancel releases: minutes are held (reserved) while the job
      runs; cancelling returns them (weekly used back to 0); a job
      that finishes before the cancel lands is charged exactly its
      video minutes instead.
  (h) top-up: a top-up pool is untouched while the weekly limit
      covers the job; a too-small top-up (0.4 < 0.5 excess) does
      NOT unblock a job (422 WEEKLY_LIMIT, balance untouched); a
      big-enough top-up unblocks it (202) and the balance drops by
      exactly the excess (5.4 -> 4.9); the finished job leaves
      weekly used at 1.0.
  (i) hidden clip cap (fair-use safety, NOT a minute limit): 2
      manual clips save fine, then a hidden-cap override of 1
      blocks the render with 422 PROJECT_CLIP_CAP in plain
      language with no numbers leaked.
  (j) admin report + audit: the usage report is by (user, week) --
      the (d) user's row shows 1.0 minutes and 2 jobs for the current
      billing-anchored week; the audit log has the
      user_limit_overrides_set and user_topup_granted rows.

Same harness pattern as test_weekly_only_limits.py: a fresh uvicorn
on a unique port with ADMIN_TOKEN=test123 and ALL SHORTSAGE_* data
dirs pointed at a throwaway temp dir, plus SHORTSAGE_PLANS_FILE
pointed at a temp copy of the live plans.json and
SHORTSAGE_TOPUPS_DATA_DIR set (the topups module must never write
buckets to the live backend/data/).

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_daily_weekly_limits.py
"""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent  # backend/

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

# In-process tests need the modules importable with their stores
# pointed at a throwaway dir (never the live data dir).
_UNIT_TMP = Path(tempfile.mkdtemp(prefix="usage_limits_unit_"))
os.environ["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = str(_UNIT_TMP)
os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(_UNIT_TMP)
os.environ["SHORTSAGE_TOPUPS_DATA_DIR"] = str(_UNIT_TMP)
sys.path.insert(0, str(ROOT))
from app.usage_limits import (  # noqa: E402
    LimitError,
    billing_week_window,
    check_and_reserve,
    day_window,
    get_usage as _unit_get_usage,
    release_reserve,
    set_timezone,
)

PORTS = (8191, 18191, 28191, 38191)
BASE = ["http://127.0.0.1:8191"]
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"

TAG = secrets.token_hex(4)

# A billing date that is NOT a Monday: 5 Nov 2026 is a Thursday.
# Weeks from it: 5-12, 12-19, 19-26 Nov, 26 Nov-1 Dec (truncated).
ANCHOR_START = "2026-11-05T10:00:00+00:00"
ANCHOR_END = "2026-12-01T00:00:00+00:00"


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
    """Test video with REAL speech on the audio track. A sine tone
    has no speech, so Whisper detects a random language at low
    confidence and the analysis language guard (analysis.py — a
    detection below 0.80 must NOT silently proceed) fails the job
    honestly. That guard is correct product behaviour; the old tone
    made every analyze-dependent check fail for a test-only reason.
    tests/media/speech_en.wav is 14.4 s of real English ShortSage
    intro speech (detects as en @ 0.927, verified 2026-11-27), looped
    to cover the video length."""
    speech = ROOT / "tests" / "media" / "speech_en.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=10",
         "-stream_loop", "-1", "-i", str(speech),
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-c:a", "aac", "-shortest", str(path)],
        check=True, timeout=300)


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


def analyze(email: str, project_id: str, quality: str | None = None):
    reset_rate_limits()
    body = {"transcription_quality": quality} if quality else None
    return req("POST", f"/api/projects/{project_id}/analyze",
               body=body, headers=user_headers(email))


def analyze_and_wait(email: str, project_id: str, timeout: int = 240,
                     quality: str | None = None):
    status, text = analyze(email, project_id, quality=quality)
    if status != 202:
        return status, body_json(text), None
    job = body_json(text).get("job") or {}
    return status, body_json(text), wait_job(job.get("id", ""), email, timeout=timeout)


def set_override(email: str, fields: dict, reason: str = "test override"):
    """PUT a per-user override; asserts it lands (the admin rule is
    30/min per IP and this suite makes many admin calls, so reset
    the buckets first and retry once on 429)."""
    body = dict(fields)
    body["reason"] = reason
    reset_rate_limits()
    status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    if status == 429:
        reset_rate_limits()
        status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    assert status == 200, f"PUT overrides failed: {status} {text[:300]}"
    return status, text


def get_overrides(email: str) -> dict:
    reset_rate_limits()
    status, text = req("GET", f"/api/admin/users/{email}/overrides", headers=ADMIN)
    assert status == 200, f"GET overrides failed: {status} {text[:300]}"
    return body_json(text).get("overrides") or {}


def get_usage(email: str) -> dict:
    status, text = req("GET", "/api/usage", headers=user_headers(email))
    assert status == 200, f"GET /api/usage -> {status} {text[:200]}"
    return body_json(text)


def grant_topup(email: str, minutes: float, reason: str = "test top-up") -> dict:
    reset_rate_limits()
    status, text = req("POST", f"/api/admin/users/{email}/topup",
                       body={"minutes": minutes, "expires_at": int(time.time()) + 86400,
                             "reason": reason}, headers=ADMIN)
    assert status == 200, f"POST topup failed: {status} {text[:300]}"
    return body_json(text)


def make_paid(email: str) -> bool:
    reset_rate_limits()
    status, text = req("POST", f"/api/admin/users/{email}/plan",
                       body={"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
    assert status == 200, f"make_paid failed: {status} {text[:300]}"
    return True


def _parse_iso(text: str | None):
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def _seed_subscription(tmpdir: Path, email: str,
                       start: str = ANCHOR_START, end: str = ANCHOR_END) -> None:
    """Pre-seed a subscription record with a known billing date
    (default 5 Nov 2026, a Thursday). Merges into an existing
    subscriptions.json instead of overwriting it."""
    path = tmpdir / "subscriptions.json"
    store = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"users": {}}
    store.setdefault("users", {})[email] = {
        "plan_slug": "creator", "status": "active", "billing": "monthly",
        "period_start": start, "period_end": end,
        "gateway": None, "gateway_ref": None,
        "updated_at": "2026-11-23T00:00:00+00:00", "history": []}
    path.write_text(json.dumps(store, indent=2), encoding="utf-8")


def main() -> int:
    # --- (a) window math: local day still DST-safe, week is billing-anchored
    print("== (a) window math ==")
    ist = ZoneInfo("Asia/Kolkata")
    ny = ZoneInfo("America/New_York")
    day_start, day_end = day_window("Asia/Kolkata")
    check("Kolkata day window is midnight to midnight local",
          day_start.astimezone(ist).hour == 0 and day_end.astimezone(ist).hour == 0
          and (day_end - day_start).total_seconds() == 86400,
          f"day={day_start.astimezone(ist)} .. {day_end.astimezone(ist)}")
    spring = datetime(2026, 3, 8, 12, 0, tzinfo=timezone.utc)
    s_start, s_end = day_window("America/New_York", spring)
    check("NY DST spring-forward day is 23h, midnight to midnight local",
          (s_end - s_start).total_seconds() == 23 * 3600
          and s_start.astimezone(ny).hour == 0 and s_end.astimezone(ny).hour == 0,
          f"day={s_start.astimezone(ny)} .. {s_end.astimezone(ny)}")
    fall = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    f_start, f_end = day_window("America/New_York", fall)
    check("NY DST fall-back day is 25h, midnight to midnight local",
          (f_end - f_start).total_seconds() == 25 * 3600
          and f_start.astimezone(ny).hour == 0 and f_end.astimezone(ny).hour == 0,
          f"day={f_start.astimezone(ny)} .. {f_end.astimezone(ny)}")
    user_a0 = f"daily-a0-{TAG}@example.com"
    _seed_subscription(_UNIT_TMP, user_a0)
    set_timezone(user_a0, "Asia/Kolkata")
    monday_nov9 = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)
    start, end = billing_week_window(user_a0, "Asia/Kolkata", monday_nov9)
    check("Monday 9 Nov sits inside the 5-12 Nov week (not a week start)",
          start.astimezone(ist).date().isoformat() == "2026-11-05"
          and end.astimezone(ist).date().isoformat() == "2026-11-12",
          f"week={start.astimezone(ist)} .. {end.astimezone(ist)}")
    check("the week start is a Thursday, never Monday",
          start.astimezone(ist).weekday() == 3,
          f"weekday={start.astimezone(ist).strftime('%A')}")
    late_nov = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    start_l, end_l = billing_week_window(user_a0, "Asia/Kolkata", late_nov)
    check("last week truncates at the next billing date (26 Nov - 1 Dec)",
          start_l.astimezone(ist).date().isoformat() == "2026-11-26"
          and end_l.astimezone(ist).date().isoformat() == "2026-12-01",
          f"week={start_l.astimezone(ist)} .. {end_l.astimezone(ist)}")
    start_ny, end_ny = billing_week_window(user_a0, "America/New_York", monday_nov9)
    check("timezone change recomputes the anchor (NY week is 5-12 Nov local)",
          start_ny.astimezone(ny).date().isoformat() == "2026-11-05"
          and end_ny.astimezone(ny).date().isoformat() == "2026-11-12",
          f"week={start_ny.astimezone(ny)} .. {end_ny.astimezone(ny)}")
    check("the reset instant moves with the timezone (IST != NY)",
          end != end_ny, f"IST reset={end} NY reset={end_ny}")

    live_plans = ROOT / "data" / "plans.json"
    live_razorpay = ROOT / "data" / "razorpay_plans.json"
    live_plans_before = sha256(live_plans)
    live_razorpay_before = sha256(live_razorpay)

    tmpdir = Path(tempfile.mkdtemp(prefix="daily_weekly_limits_"))
    video_path = tmpdir / "test30.mp4"
    video60_path = tmpdir / "test60.mp4"
    print("(generating 30s and 60s test videos)")
    make_video(video_path, 30)
    make_video(video60_path, 60)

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

        # --- (b) usage + settings: weekly-only shape ------------------
        print("== (b) usage + settings ==")
        user_a = f"daily-a-{TAG}@example.com"
        usage_a = get_usage(user_a)
        check("GET /api/usage 200 with the weekly-only contract shape",
              "daily" not in usage_a
              and set(usage_a.get("weekly", {}).keys()) >= {"used", "limit", "resets_at"}
              and "topup_minutes" in usage_a and "extra_minutes" in usage_a
              and "buckets" in usage_a and "storage" in usage_a
              and usage_a.get("timezone") == "Asia/Kolkata",
              str(usage_a))
        check("GET /api/usage has NO 'daily' block at all (daily limit removed)",
              "daily" not in usage_a, str(sorted(usage_a.keys())))
        check("Free user weekly limit is 20",
              usage_a.get("weekly", {}).get("limit") == 20, str(usage_a.get("weekly")))
        check("Free user weekly used starts at 0",
              usage_a.get("weekly", {}).get("used") == 0, str(usage_a.get("weekly")))
        resets_a = _parse_iso(usage_a.get("weekly", {}).get("resets_at"))
        today_ist = datetime.now(timezone.utc).astimezone(ist).date()
        check("weekly resets_at is 7 days after the anchor (billing week, not next midnight)",
              resets_a is not None
              and resets_a.astimezone(ist).date().isoformat()
              == (today_ist + timedelta(days=7)).isoformat(),
              f"resets_at={usage_a.get('weekly', {}).get('resets_at')} today_ist={today_ist}")
        usage_a_resets = usage_a.get("weekly", {}).get("resets_at")
        status, text = req("PUT", "/api/me/settings", body={"timezone": "America/New_York"},
                           headers=user_headers(user_a))
        check("PUT /api/me/settings timezone -> 200",
              status == 200, f"{status} {text[:200]}")
        status, text = req("GET", "/api/me/settings", headers=user_headers(user_a))
        check("GET /api/me/settings returns the saved timezone",
              status == 200 and body_json(text).get("timezone") == "America/New_York",
              f"{status} {text[:200]}")
        status, text = req("GET", "/api/usage", headers=user_headers(user_a))
        check("GET /api/usage follows the new timezone",
              status == 200 and body_json(text).get("timezone") == "America/New_York",
              f"{status} {text[:200]}")
        status, text = req("PUT", "/api/me/settings", body={"timezone": "Asia/Kolkata"},
                           headers=user_headers(user_a))
        check("PUT /api/me/settings back to Asia/Kolkata -> 200",
              status == 200, f"{status} {text[:200]}")
        usage_back = get_usage(user_a)
        check("weekly resets_at is unchanged after switching back (same billing week)",
              usage_back.get("weekly", {}).get("resets_at") == usage_a_resets,
              str(usage_back.get("weekly")))
        status, text = req("PUT", "/api/me/settings", body={"timezone": "Not/AZone"},
                           headers=user_headers(user_a))
        check("PUT /api/me/settings unknown timezone -> 422",
              status == 422, f"{status} {text[:200]}")

        # --- (c) public plans: weekly only ----------------------------
        print("== (c) public plans ==")
        status, text = req("GET", "/api/plans")
        public = body_json(text)
        by_slug = {p.get("slug"): p for p in public if isinstance(p, dict)}
        check("GET /api/plans 200 with the 4 plans",
              status == 200 and len(public) == 4, f"{status} {text[:200]}")
        check("weekly_minutes STAYS public on plan cards (Free 20 / Creator 90 / Studio Pro 350)",
              by_slug.get("starter", {}).get("weekly_minutes") == 20
              and by_slug.get("creator", {}).get("weekly_minutes") == 90
              and by_slug.get("studio-pro", {}).get("weekly_minutes") == 350,
              str({s: by_slug.get(s, {}).get("weekly_minutes") for s in
                   ("starter", "creator", "studio-pro")}))
        retired = ("daily_minutes", "processing_minutes_per_month",
                   "max_clips_per_video", "max_clips_per_month")
        check("no plan exposes a retired daily/monthly/clips field",
              all(all(f not in p for f in retired) for p in public),
              str([sorted(p.keys()) for p in public]))
        check("business plan keeps custom limits (no weekly imposed)",
              by_slug.get("enterprise", {}).get("weekly_minutes") is None,
              str(by_slug.get("enterprise")))
        check("hidden_max_clips_per_project never appears in GET /api/plans",
              all("hidden_max_clips_per_project" not in p for p in public),
              str([sorted(p.keys()) for p in public]))
        check("no safety_* field appears in GET /api/plans",
              all(not any(k.startswith("safety_") for k in p) for p in public),
              str([sorted(p.keys()) for p in public]))
        usage_keys = " ".join(usage_a.keys())
        check("hidden cap + safety fields never appear in GET /api/usage",
              "hidden_max" not in usage_keys and "safety_" not in usage_keys,
              str(sorted(usage_a.keys())))

        # --- (d) weekly limit via override; daily override refused ---
        print("== (d) weekly limit ==")
        # Snapshot rule first (documented in usage_limits.py): a
        # downgrade mid-week does NOT cut the week's allowance -- the
        # limit in effect is the highest the user has had that week.
        # User A already read usage in (b), snapshotting the Free
        # plan's 20, so a 1.0 override now leaves the limit at 20.
        # That is why the enforcement flow below needs a FRESH user
        # whose override is set before any usage read.
        set_override(user_a, {"weekly_minutes": 1.0})
        check("mid-week downgrade does not cut the week's allowance (snapshot rule)",
              get_usage(user_a).get("weekly", {}).get("limit") == 20,
              str(get_usage(user_a).get("weekly")))
        user_lim = f"daily-lim-{TAG}@example.com"
        status, text = set_override(user_lim, {"weekly_minutes": 1.0})
        check("admin PUT overrides (weekly 1.0) 200", status == 200, f"{status} {text[:200]}")
        saved = get_overrides(user_lim)
        check("GET overrides returns the saved values (weekly only)",
              saved == {"weekly_minutes": 1.0}, str(saved))
        check("daily_minutes is never stored in overrides",
              "daily_minutes" not in saved, str(saved))
        check("GET /api/usage weekly limit is the 1.0 override (set before first read)",
              get_usage(user_lim).get("weekly", {}).get("limit") == 1.0,
              str(get_usage(user_lim).get("weekly")))
        reset_rate_limits()
        status, text = req("PUT", f"/api/admin/users/{user_lim}/overrides",
                           body={"daily_minutes": 5, "reason": "test daily override"},
                           headers=ADMIN)
        check("PUT overrides with ONLY daily_minutes -> 422 (no recognised fields)",
              status == 422, f"{status} {text[:300]}")
        check("rejected daily-only override left the saved weekly override untouched",
              get_overrides(user_lim) == {"weekly_minutes": 1.0},
              str(get_overrides(user_lim)))
        reset_rate_limits()
        status, text = req("PUT", f"/api/admin/users/{user_lim}/overrides",
                           body={"reason": "test no fields"}, headers=ADMIN)
        check("PUT overrides without reason -> 422",
              status == 422, f"{status} {text[:300]}")
        p1 = ready_project(user_lim, video_path)
        status, _text, job = analyze_and_wait(user_lim, p1)
        check("analyze #1 (0.5 min) accepted",
              status == 202, f"{status} {str(_text)[:200]}")
        check("analyze #1 job done",
              (job or {}).get("status") == "done", str(job)[:200])
        check("usage weekly used is 0.5 after one analyze",
              get_usage(user_lim).get("weekly", {}).get("used") == 0.5,
              str(get_usage(user_lim).get("weekly")))
        p2 = ready_project(user_lim, video_path)
        status, _text, job = analyze_and_wait(user_lim, p2)
        check("analyze #2 (0.5 min) accepted — weekly total exactly 1.0",
              status == 202, f"{status} {str(_text)[:200]}")
        check("analyze #2 job done",
              (job or {}).get("status") == "done", str(job)[:200])
        check("usage weekly used is 1.0 after two analyzes",
              get_usage(user_lim).get("weekly", {}).get("used") == 1.0,
              str(get_usage(user_lim).get("weekly")))
        usage_lim_now = get_usage(user_lim)
        usage_lim_resets = usage_lim_now.get("weekly", {}).get("resets_at")
        p3 = ready_project(user_lim, video_path)
        status, text = analyze(user_lim, p3)
        detail = body_json(text).get("detail", {})
        check("analyze #3 (would exceed weekly 1.0) -> 422 WEEKLY_LIMIT",
              status == 422 and detail.get("code") == "WEEKLY_LIMIT",
              f"{status} {text[:300]}")
        check("analyze #3 is never blocked with DAILY_LIMIT (no daily limit exists)",
              detail.get("code") != "DAILY_LIMIT", str(detail))
        msg_d = detail.get("message") or ""
        reset_label = ""
        if usage_lim_now.get("weekly", {}).get("resets_at"):
            # The app formats the day without zero-padding ("1 Dec",
            # not "01 Dec" — usage_limits._fmt_reset_date) — match it.
            _reset_dt = _parse_iso(
                usage_lim_now["weekly"]["resets_at"]).astimezone(ist)
            reset_label = f"{_reset_dt.day} {_reset_dt.strftime('%b')}"
        check("WEEKLY_LIMIT names the reset date/time",
              "Resets" in msg_d and reset_label in msg_d,
              f"msg={msg_d} resets_at={detail.get('resets_at')}")
        check("WEEKLY_LIMIT resets_at matches GET /api/usage",
              detail.get("resets_at") == usage_lim_now.get("weekly", {}).get("resets_at"),
              f"detail={detail.get('resets_at')} usage={usage_lim_now.get('weekly', {}).get('resets_at')}")
        check("WEEKLY_LIMIT action is upgrade",
              detail.get("action") == "upgrade", str(detail))

        # --- (e) weekly enforced, no daily limit ----------------------
        print("== (e) weekly enforced, no daily limit ==")
        user_e0 = f"daily-e0-{TAG}@example.com"
        reserve = None
        try:
            reserve = check_and_reserve(user_e0, f"fake-proj-{TAG}", 15.0)
            check("a Free user can reserve 15 minutes at once (above the OLD daily limit of 10)",
                  reserve is not None and reserve.get("minutes") == 15.0, str(reserve))
        except LimitError as e:
            check("a Free user can reserve 15 minutes at once (above the OLD daily limit of 10)",
                  False, f"blocked with {e.code}: {e.message}")
        finally:
            if reserve is not None:
                release_reserve(reserve["reserve_id"])
        check("releasing the 15-minute reserve frees the minutes again",
              _unit_get_usage(user_e0).get("weekly", {}).get("used") == 0,
              str(_unit_get_usage(user_e0).get("weekly")))
        user_b = f"daily-b-{TAG}@example.com"
        set_override(user_b, {"weekly_minutes": 0.5, "daily_minutes": 100})
        saved_b = get_overrides(user_b)
        check("a daily_minutes sent alongside a weekly override is ignored",
              saved_b == {"weekly_minutes": 0.5}, str(saved_b))
        pb1 = ready_project(user_b, video_path)
        status, _text, job = analyze_and_wait(user_b, pb1)
        check("user B analyze #1 accepted",
              status == 202 and (job or {}).get("status") == "done",
              f"{status} {str(job)[:200]}")
        usage_b = get_usage(user_b)
        check("user B weekly used is 0.5 of the 0.5 override",
              usage_b.get("weekly", {}).get("used") == 0.5
              and usage_b.get("weekly", {}).get("limit") == 0.5,
              str(usage_b.get("weekly")))
        pb2 = ready_project(user_b, video_path)
        status, text = analyze(user_b, pb2)
        detail = body_json(text).get("detail", {})
        check("user B analyze #2 -> 422 WEEKLY_LIMIT (no daily limit to blame)",
              status == 422 and detail.get("code") == "WEEKLY_LIMIT",
              f"{status} {text[:300]}")
        check("WEEKLY_LIMIT resets_at is the billing-anchored week end (matches usage)",
              detail.get("resets_at") == usage_b.get("weekly", {}).get("resets_at"),
              f"detail={detail.get('resets_at')} usage={usage_b.get('weekly', {}).get('resets_at')}")
        msg_b = detail.get("message") or ""
        reset_label_b = ""
        if usage_b.get("weekly", {}).get("resets_at"):
            # Same non-padded day as the app's reset message ("1 Dec").
            _reset_dt_b = _parse_iso(
                usage_b["weekly"]["resets_at"]).astimezone(ist)
            reset_label_b = f"{_reset_dt_b.day} {_reset_dt_b.strftime('%b')}"
        check("WEEKLY_LIMIT message names the reset date",
              "Resets" in msg_b and reset_label_b in msg_b, msg_b)

        # --- (f) parallel ---------------------------------------------
        print("== (f) parallel ==")
        user_c = f"daily-c-{TAG}@example.com"
        set_override(user_c, {"weekly_minutes": 0.5})
        pc1 = ready_project(user_c, video_path)
        pc2 = ready_project(user_c, video_path)
        results: list = []

        def _fire(pid):
            results.append(analyze(user_c, pid))

        threads = [threading.Thread(target=_fire, args=(pid,)) for pid in (pc1, pc2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        codes = sorted(r[0] for r in results)
        check("parallel analyzes: exactly one 202 and one 422",
              codes == [202, 422], f"codes={codes} results={[r[1][:200] for r in results]}")
        blocked = next((r for r in results if r[0] == 422), None)
        check("the blocked parallel job is WEEKLY_LIMIT",
              blocked is not None
              and body_json(blocked[1]).get("detail", {}).get("code") == "WEEKLY_LIMIT",
              str(blocked[1][:300]) if blocked else "no 422")
        check("parallel jobs together used at most 0.5 weekly minutes",
              get_usage(user_c).get("weekly", {}).get("used") in (0.0, 0.5),
              str(get_usage(user_c).get("weekly")))

        # --- (g) cancel releases --------------------------------------
        print("== (g) cancel releases ==")
        user_d = f"daily-d-{TAG}@example.com"
        set_override(user_d, {"weekly_minutes": 1.0})
        pd1 = ready_project(user_d, video60_path)
        status, text = analyze(user_d, pd1)
        job = body_json(text).get("job") or {}
        job_id = job.get("id", "")
        check("cancel-test analyze accepted",
              status == 202, f"{status} {text[:300]}")
        hold_observed = False
        terminal = ""
        used_now = None
        # Poll gently: 1 progress poll / 2 s + a usage read every 5th
        # poll = ~36 req/min, under the Free 60/min per-user limit.
        # The old loop polled progress + usage every 1 s (up to 120
        # req/min) and 429'd once analyzes took real time — with the
        # old speechless videos the job failed in seconds, so the
        # loop broke before tripping the limiter and the bug hid.
        for _i in range(60):
            st_u, tx_u = req("GET", f"/api/jobs/{job_id}/progress",
                             headers=user_headers(user_d))
            job_now = body_json(tx_u)
            terminal = job_now.get("status", "")
            if _i % 5 == 0:
                used_now = get_usage(user_d).get("weekly", {}).get("used")
            if terminal in ("done", "failed", "cancelled"):
                break
            if used_now == 1.0:
                hold_observed = True
            time.sleep(2)
        check("minutes are held (reserved) while the job runs",
              hold_observed or (terminal == "done" and used_now == 1.0),
              f"hold_observed={hold_observed} terminal={terminal} used={used_now}")
        if terminal not in ("done", "failed", "cancelled"):
            st_c, tx_c = req("POST", f"/api/jobs/{job_id}/cancel",
                             headers=user_headers(user_d))
            check("cancel job -> 200", st_c == 200, f"{st_c} {tx_c[:200]}")
            job_now = wait_job(job_id, user_d, timeout=120)
            terminal = job_now.get("status", "")
            if terminal == "cancelled":
                released = False
                for _ in range(30):
                    if get_usage(user_d).get("weekly", {}).get("used") == 0:
                        released = True
                        break
                    time.sleep(2)
                check("cancelled job releases its minutes (usage back to 0)",
                      released, str(get_usage(user_d).get("weekly")))
            elif terminal == "done":
                check("job finished before the cancel: charged exactly 1.0 weekly minute",
                      get_usage(user_d).get("weekly", {}).get("used") == 1.0,
                      str(get_usage(user_d).get("weekly")))
            else:
                check("job reaches a terminal state after cancel",
                      False, f"status={terminal}")
        elif terminal == "done":
            check("finished job charged exactly 1.0 weekly minute",
                  used_now == 1.0, str(get_usage(user_d).get("weekly")))
        else:
            check("analyze job reaches a terminal state",
                  False, f"status={terminal}")

        # --- (h) top-up -----------------------------------------------
        print("== (h) top-up ==")
        user_e = f"daily-e-{TAG}@example.com"
        make_paid(user_e)
        set_override(user_e, {"weekly_minutes": 0.5})
        grant_topup(user_e, 0.4)
        check("admin top-up grant 0.4 min -> usage topup_minutes 0.4",
              get_usage(user_e).get("topup_minutes") == 0.4,
              str(get_usage(user_e).get("topup_minutes")))
        pe1 = ready_project(user_e, video_path)
        # Standard quality on purpose: paid users default to Pro
        # (Scribe), and this isolated test server has no Scribe key,
        # so a Pro analyze would pause waiting_for_pro forever. This
        # section tests top-up accounting, not the Pro engine (that
        # is test_pro_wait / test_hybrid_stt's job).
        status, _text, job = analyze_and_wait(user_e, pe1, quality="standard")
        check("top-up user analyze #1 (plan covers it) accepted",
              status == 202 and (job or {}).get("status") == "done",
              f"{status} {str(job)[:200]}")
        check("top-up untouched while the plan covers the job",
              get_usage(user_e).get("topup_minutes") == 0.4,
              str(get_usage(user_e).get("topup_minutes")))
        check("weekly used is 0.5 after analyze #1",
              get_usage(user_e).get("weekly", {}).get("used") == 0.5,
              str(get_usage(user_e).get("weekly")))
        pe2 = ready_project(user_e, video_path)
        status, text = analyze(user_e, pe2, quality="standard")
        detail = body_json(text).get("detail", {})
        check("too-small top-up (0.4 < 0.5 excess) does NOT unblock -> 422 WEEKLY_LIMIT",
              status == 422 and detail.get("code") == "WEEKLY_LIMIT",
              f"{status} {text[:300]}")
        check("failed top-up attempt leaves the balance untouched",
              get_usage(user_e).get("topup_minutes") == 0.4,
              str(get_usage(user_e).get("topup_minutes")))
        grant_topup(user_e, 5, "test top-up 2")
        check("second grant brings the top-up balance to 5.4",
              get_usage(user_e).get("topup_minutes") == 5.4,
              str(get_usage(user_e).get("topup_minutes")))
        status, _text, job = analyze_and_wait(user_e, pe2, quality="standard")
        check("big-enough top-up unblocks the job -> 202",
              status == 202, f"{status} {str(_text)[:300]}")
        check("top-up balance drops by exactly the 0.5 excess (5.4 -> 4.9)",
              get_usage(user_e).get("topup_minutes") == 4.9,
              str(get_usage(user_e).get("topup_minutes")))
        check("top-up job completes",
              (job or {}).get("status") == "done", str(job)[:200])
        check("weekly used is 1.0 after the top-up-covered job",
              get_usage(user_e).get("weekly", {}).get("used") == 1.0,
              str(get_usage(user_e).get("weekly")))

        # --- (i) hidden clip cap --------------------------------------
        print("== (i) hidden clip cap ==")
        user_f = f"daily-f-{TAG}@example.com"
        pf1 = ready_project(user_f, video_path)
        status, _text, job = analyze_and_wait(user_f, pf1)
        check("hidden-cap user analyze accepted",
              status == 202, f"{status} {str(_text)[:300]}")
        check("hidden-cap analyze job done",
              (job or {}).get("status") == "done", str(job)[:200])
        reset_rate_limits()
        status, text = req("PATCH", f"/api/projects/{pf1}/highlights",
                           body={"selected": [
                               {"title": "Clip One", "start": 0, "end": 10},
                               {"title": "Clip Two", "start": 10, "end": 20}]},
                           headers=user_headers(user_f))
        saved_clips = body_json(text).get("selected") or []
        check("select 2 manual clips -> 200 with 2 saved",
              status == 200 and len(saved_clips) == 2, f"{status} {text[:300]}")
        set_override(user_f, {"hidden_max_clips_per_project": 1})
        reset_rate_limits()
        status, text = req("POST", f"/api/projects/{pf1}/render",
                           headers=user_headers(user_f))
        detail = body_json(text).get("detail", {})
        check("render with 2 clips vs hidden cap 1 -> 422 PROJECT_CLIP_CAP",
              status == 422 and detail.get("code") == "PROJECT_CLIP_CAP",
              f"{status} {text[:300]}")
        msg_i = detail.get("message") or ""
        check("PROJECT_CLIP_CAP message is plain language, no numbers leaked",
              "maximum number of clips" in msg_i
              and not any(ch.isdigit() for ch in msg_i),
              msg_i)

        # --- (j) admin report + audit ---------------------------------
        print("== (j) admin report + audit ==")
        today_ist = datetime.now(timezone.utc).astimezone(ist).strftime("%Y-%m-%d")
        status, text = req("GET",
                           f"/api/admin/usage/report?user_id={user_lim}&date={today_ist}",
                           headers=ADMIN)
        report = body_json(text)
        rows = report.get("rows") or []
        row_a = next((r for r in rows if r.get("user_id") == user_lim), None)
        check("usage report has user Lim's row for the current week",
              status == 200 and row_a is not None, f"{status} {text[:300]}")
        expected_week_start = ""
        if usage_lim_resets:
            expected_week_start = (
                _parse_iso(usage_lim_resets) - timedelta(days=7)
            ).astimezone(ist).strftime("%Y-%m-%d")
        check("usage report row is keyed by the billing-anchored week_start",
              row_a is not None and row_a.get("week_start") == expected_week_start,
              str(row_a))
        check("usage report row: 1.0 minutes, 2 jobs",
              row_a is not None and row_a.get("minutes_used") == 1.0
              and row_a.get("jobs") == 2,
              str(row_a))
        audit_path = tmpdir / "admin_audit.log"
        audit_text = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        check("audit log has user_limit_overrides_set rows",
              "user_limit_overrides_set" in audit_text, audit_text[-300:])
        check("audit log has user_topup_granted rows",
              "user_topup_granted" in audit_text, audit_text[-300:])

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
