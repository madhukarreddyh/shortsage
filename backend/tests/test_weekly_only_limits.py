"""Weekly-only limit tests for ShortSage (stdlib only).

Covers the 2026-11-23 weekly-only simplification (daily and
monthly minute limits and the wallet/monthly-grant system removed;
the ONLY minute limit is the weekly limit, 7 days from the user's
billing/renewal date — NEVER Monday):

  (a) in-process: the billing-anchored week — a user whose month
      starts on the 5th has weeks 5th-12th, 12th-19th, 19th-26th,
      26th to the next billing date; Monday the 9th sits INSIDE
      the 5th-12th week, never a week start; the last week
      truncates at period_end; a timezone change recomputes the
      anchor in the new timezone (IST vs America/New_York give
      different reset instants for the same billing date).
  (b) in-process: no daily limit is enforced — a Free user can
      reserve 15 minutes at once (above the OLD daily limit of
      10); a job that fits the weekly limit but exceeds the
      remaining minutes is blocked with WEEKLY_LIMIT naming the
      actual reset date/time; GET /api/usage shape has no "daily"
      block.
  (c) in-process: a hidden safety limit still works — the daily
      clip cap (a fair-use safety limit, NOT a minute limit)
      still blocks a render when the override is 0.
  (d) HTTP: GET /api/usage returns weekly-only {used, limit,
      resets_at} + top-up minutes with expiry dates + storage,
      and the reset is the billing-anchored date (a Thursday for
      the seeded Nov-5 billing date, never Monday); GET /api/plans
      shows no daily/monthly/clips-per-video field or wording.
  (e) HTTP: a video longer than the remaining weekly minutes is
      blocked with WEEKLY_LIMIT carrying the right reset time
      (matching GET /api/usage) and the right action; a video
      longer than the WHOLE weekly limit is blocked with
      VIDEO_EXCEEDS_WEEKLY_LIMIT naming the video length, the
      weekly limit and the fix.
  (f) HTTP: top-up minutes are used only after the weekly
      minutes, oldest expiry first (plan first, then bucket A,
      bucket B untouched).
  (g) HTTP: two parallel jobs cannot overspend the weekly limit
      (exactly one 202, one 422).
  (h) HTTP: a cancelled job releases its minutes (usage back to
      0); a finished job charges exactly the video minutes.
  (i) HTTP: the admin cannot save weekly_minutes below
      max_video_minutes (PATCH and POST, clear error), and a
      valid save is accepted.
  (j) HTTP: the admin usage report is by (user, week).

Test videos are real mp4s (ffmpeg testsrc + sine tone). A 30s
video is 0.5 minutes, a 60s video is 1 minute — small enough
that transcription finishes in seconds, so the whole suite runs
in a few minutes.

Same harness pattern as test_limit_values.py: a fresh uvicorn on
a unique port with ADMIN_TOKEN=test123 and ALL SHORTSAGE_* data
dirs pointed at a throwaway temp dir, plus SHORTSAGE_PLANS_FILE
pointed at a temp copy of the live plans.json and
SHORTSAGE_TOPUPS_DATA_DIR set (the topups module must never
write buckets to the live backend/data/).

Run:  source scripts/dev_env.sh
      backend/.venv/bin/python backend/tests/test_weekly_only_limits.py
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
_UNIT_TMP = Path(tempfile.mkdtemp(prefix="weekly_only_unit_"))
os.environ["SHORTSAGE_USAGE_LIMITS_DATA_DIR"] = str(_UNIT_TMP)
os.environ["SHORTSAGE_SUBSCRIPTIONS_DATA_DIR"] = str(_UNIT_TMP)
os.environ["SHORTSAGE_TOPUPS_DATA_DIR"] = str(_UNIT_TMP)
sys.path.insert(0, str(ROOT))
from app.usage_limits import (  # noqa: E402
    LimitError,
    billing_week_window,
    check_and_reserve,
    check_render_safety,
    get_usage as _unit_get_usage,
    release_reserve,
    set_overrides as _unit_set_overrides,
    set_timezone,
)
from app import subscriptions as _unit_subscriptions  # noqa: E402

PORTS = (8197, 18197, 28197, 38197)
BASE = ["http://127.0.0.1:8197"]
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
    # Force language "en" + Standard quality on purpose: the suite's
    # test videos are ffmpeg testsrc + a 440 Hz sine tone — NO SPEECH —
    # so Whisper detects "en" at ~0.27 confidence and the benchmark3
    # language-confidence guard honestly fails the job with
    # needs_language_choice (same as test_safety_limits). Forcing a
    # language bypasses detection entirely, and Standard avoids the
    # waiting_for_pro pause for paid-plan users on this keyless test
    # server. This suite tests weekly limits, not transcription.
    return req("POST", f"/api/projects/{project_id}/analyze",
               body={"language": "en", "transcription_quality": "standard"},
               headers=user_headers(email))


def analyze_and_wait(email: str, project_id: str, timeout: int = 240):
    status, text = analyze(email, project_id)
    if status != 202:
        return status, body_json(text), None
    job = body_json(text).get("job") or {}
    return status, body_json(text), wait_job(job.get("id", ""), email, timeout=timeout)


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


def grant_bucket(email: str, minutes: float, source: str, expiry_days: int,
                 reason: str = "test bucket") -> dict:
    reset_rate_limits()
    status, text = req("POST", f"/api/admin/users/{email}/grant-minutes",
                       body={"minutes": minutes, "source": source,
                             "expiry_days": expiry_days, "reason": reason},
                       headers=ADMIN)
    assert status == 200, f"grant-minutes failed: {status} {text[:300]}"
    return body_json(text)


def user_buckets(email: str) -> list[dict]:
    return get_usage(email).get("buckets") or []


def bucket_remaining(email: str, bucket_id: str) -> float | None:
    for b in user_buckets(email):
        if b.get("id") == bucket_id:
            return float(b.get("minutes_remaining") or 0)
    return None


def _seed_subscription(tmpdir: Path, email: str,
                       start: str = ANCHOR_START, end: str = ANCHOR_END) -> None:
    """Pre-seed a subscription record with a known billing date
    (default 5 Nov 2026, a Thursday) so the HTTP usage endpoint
    can prove the reset is billing-anchored, not Monday. Merges
    into an existing subscriptions.json instead of overwriting it."""
    path = tmpdir / "subscriptions.json"
    store = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"users": {}}
    store.setdefault("users", {})[email] = {
        "plan_slug": "creator", "status": "active", "billing": "monthly",
        "period_start": start, "period_end": end,
        "gateway": None, "gateway_ref": None,
        "updated_at": "2026-11-23T00:00:00+00:00", "history": []}
    path.write_text(json.dumps(store, indent=2), encoding="utf-8")


def main() -> int:
    # --- (a) in-process: the billing-anchored week ------------------
    print("== (a) billing-anchored week (in-process) ==")
    user_a = f"weekly-a-{TAG}@example.com"
    _seed_subscription(_UNIT_TMP, user_a)
    set_timezone(user_a, "Asia/Kolkata")
    ist = ZoneInfo("Asia/Kolkata")
    ny = ZoneInfo("America/New_York")
    monday_nov9 = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)
    start, end = billing_week_window(user_a, "Asia/Kolkata", monday_nov9)
    check("Monday 9 Nov sits inside the 5-12 Nov week (not a week start)",
          start.astimezone(ist).date().isoformat() == "2026-11-05"
          and end.astimezone(ist).date().isoformat() == "2026-11-12",
          f"week={start.astimezone(ist)} .. {end.astimezone(ist)}")
    check("the week start is a Thursday, never Monday",
          start.astimezone(ist).weekday() == 3,
          f"weekday={start.astimezone(ist).strftime('%A')}")
    late_nov = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    start_l, end_l = billing_week_window(user_a, "Asia/Kolkata", late_nov)
    check("last week truncates at the next billing date (26 Nov - 1 Dec)",
          start_l.astimezone(ist).date().isoformat() == "2026-11-26"
          and end_l.astimezone(ist).date().isoformat() == "2026-12-01",
          f"week={start_l.astimezone(ist)} .. {end_l.astimezone(ist)}")
    start_ny, end_ny = billing_week_window(user_a, "America/New_York", monday_nov9)
    check("timezone change recomputes the anchor (NY week is 5-12 Nov local)",
          start_ny.astimezone(ny).date().isoformat() == "2026-11-05"
          and end_ny.astimezone(ny).date().isoformat() == "2026-11-12",
          f"week={start_ny.astimezone(ny)} .. {end_ny.astimezone(ny)}")
    check("the reset instant moves with the timezone (IST != NY)",
          end != end_ny, f"IST reset={end} NY reset={end_ny}")
    # DST: the week is built in LOCAL time, so the spring-forward
    # week is still exactly 7 local days (start and end both 00:00
    # local, 7 calendar days apart) even though the UTC span is
    # 6 days 23 hours.
    user_dst = f"weekly-dst-{TAG}@example.com"
    _seed_subscription(_UNIT_TMP, user_dst,
                       start="2026-03-01T10:00:00+00:00",
                       end="2026-04-01T00:00:00+00:00")
    spring = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
    start_s, end_s = billing_week_window(user_dst, "America/New_York", spring)
    check("DST spring-forward week is still 7 local days (8-15 Mar)",
          start_s.astimezone(ny).date().isoformat() == "2026-03-08"
          and end_s.astimezone(ny).date().isoformat() == "2026-03-15"
          and start_s.astimezone(ny).hour == 0 and end_s.astimezone(ny).hour == 0,
          f"week={start_s.astimezone(ny)} .. {end_s.astimezone(ny)}")

    # --- (b) in-process: no daily limit, WEEKLY_LIMIT ---------------
    print("== (b) no daily limit enforced (in-process) ==")
    user_b = f"weekly-b-{TAG}@example.com"
    usage_b = _unit_get_usage(user_b)
    check("GET /api/usage shape (in-process) has no 'daily' block",
          "daily" not in usage_b, str(sorted(usage_b.keys())))
    check("Free user weekly limit is 20 (in-process)",
          usage_b.get("weekly", {}).get("limit") == 20, str(usage_b.get("weekly")))
    check("Free user weekly used starts at 0",
          usage_b.get("weekly", {}).get("used") == 0, str(usage_b.get("weekly")))
    reserve = None
    try:
        reserve = check_and_reserve(user_b, f"fake-proj-{TAG}", 15.0)
        check("a Free user can reserve 15 minutes at once (above the OLD daily limit of 10)",
              reserve is not None and reserve.get("minutes") == 15.0, str(reserve))
    except LimitError as e:
        check("a Free user can reserve 15 minutes at once (above the OLD daily limit of 10)",
              False, f"blocked with {e.code}: {e.message}")
    if reserve is not None:
        try:
            check_and_reserve(user_b, f"fake-proj2-{TAG}", 10.0)
            check("10 more minutes (fits weekly 20, exceeds remaining 5) is blocked",
                  False, "no error raised")
        except LimitError as e:
            check("10 more minutes is blocked with WEEKLY_LIMIT",
                  e.code == "WEEKLY_LIMIT", f"code={e.code} msg={e.message}")
            _reset_label = ""
            if e.resets_at:
                # The app formats the day without zero-padding ("1 Dec").
                _reset_dt = datetime.fromisoformat(e.resets_at).astimezone(
                    ZoneInfo("Asia/Kolkata"))
                _reset_label = f"{_reset_dt.day} {_reset_dt.strftime('%b')}"
            check("WEEKLY_LIMIT names the actual reset date/time",
                  "Resets" in e.message and _reset_label in e.message,
                  f"msg={e.message} resets_at={e.resets_at}")
            check("WEEKLY_LIMIT carries a resets_at instant",
                  e.resets_at is not None, str(e.resets_at))
            check("WEEKLY_LIMIT action is upgrade for a Free user (not top-up eligible)",
                  e.action == "upgrade", f"action={e.action}")
        finally:
            release_reserve(reserve["reserve_id"])
        check("releasing the reserve frees the minutes again",
              _unit_get_usage(user_b).get("weekly", {}).get("used") == 0,
              str(_unit_get_usage(user_b).get("weekly")))

    # --- (c) in-process: a hidden safety limit still works ----------
    print("== (c) hidden safety limit still works (in-process) ==")
    user_c = f"weekly-c-{TAG}@example.com"
    _unit_set_overrides(user_c, {"safety_max_clips_per_day": 0},
                        "test safety cap", "test")
    try:
        check_render_safety(user_c, None, [{"title": "Clip One"}])
        check("daily clip cap 0 blocks a render", False, "no error raised")
    except LimitError as e:
        check("daily clip cap 0 blocks a render with DAILY_CLIP_CAP",
              e.code == "DAILY_CLIP_CAP", f"code={e.code} msg={e.message}")

    live_plans = ROOT / "data" / "plans.json"
    live_razorpay = ROOT / "data" / "razorpay_plans.json"
    live_plans_before = sha256(live_plans)
    live_razorpay_before = sha256(live_razorpay)
    live_buckets = ROOT / "data" / "minute_buckets.json"
    live_buckets_before = sha256(live_buckets)
    live_orders = ROOT / "data" / "topup_orders.json"
    live_orders_before = sha256(live_orders)

    tmpdir = Path(tempfile.mkdtemp(prefix="weekly_only_"))
    live_data = json.loads(live_plans.read_text(encoding="utf-8"))

    video30 = tmpdir / "test30.mp4"
    video60 = tmpdir / "test60.mp4"
    print("(generating 30s and 60s test videos)")
    make_video(video30, 30)
    make_video(video60, 60)
    check("30s test video probes at 30s", video_duration(video30) == 30.0,
          f"duration={video_duration(video30)}")
    check("60s test video probes at 60s", video_duration(video60) == 60.0,
          f"duration={video_duration(video60)}")

    shutil.copyfile(live_plans, tmpdir / "plans.json")

    # The billing-anchored user for the HTTP reset check (section d).
    user_d = f"weekly-d-{TAG}@example.com"
    _seed_subscription(tmpdir, user_d)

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

        # --- (d) usage + plans show weekly only, reset is billing-anchored
        print("== (d) usage/plans show weekly only, reset is billing-anchored ==")
        usage_d = get_usage(user_d)
        check("GET /api/usage has no 'daily' block",
              "daily" not in usage_d, str(sorted(usage_d.keys())))
        check("GET /api/usage weekly block has used/limit/resets_at",
              set(usage_d.get("weekly", {}).keys()) >= {"used", "limit", "resets_at"},
              str(usage_d.get("weekly")))
        check("Creator usage weekly limit is 90",
              usage_d.get("weekly", {}).get("limit") == 90, str(usage_d.get("weekly")))
        resets_d = usage_d.get("weekly", {}).get("resets_at") or ""
        resets_dt = datetime.fromisoformat(resets_d) if resets_d else None
        # Expected reset, computed from the seeded billing period
        # (ANCHOR_START 5 Nov, ANCHOR_END 1 Dec) the same way the app
        # computes it (usage_limits.billing_week_window): 7-day weeks
        # from the anchor's local date, truncated at period_end when
        # it falls inside the week. The old check hard-coded
        # "Thu 26 Nov" — true only while the run date fell inside the
        # 19-26 Nov week; once "now" passed 26 Nov 00:00 IST the
        # current week is the truncated 26 Nov-1 Dec week and the
        # reset is 1 Dec 00:00 UTC (30 Nov 18:30 UTC). The product
        # was right; the hard-coded date went stale.
        anchor_local = datetime.fromisoformat(ANCHOR_START).astimezone(ist).replace(
            hour=0, minute=0, second=0, microsecond=0)
        pend_local = datetime.fromisoformat(ANCHOR_END).astimezone(ist).replace(
            hour=0, minute=0, second=0, microsecond=0)
        today_ist = datetime.now(timezone.utc).astimezone(ist).date()
        _days = (today_ist - anchor_local.date()).days
        _k = 0 if _days < 0 else _days // 7
        _week_start = anchor_local + timedelta(days=7 * _k)
        _week_end = _week_start + timedelta(days=7)
        expected_end = min(_week_end, pend_local).astimezone(timezone.utc)
        check("billing-anchored reset (not Monday)",
              resets_dt is not None
              and resets_dt == expected_end
              and resets_dt.astimezone(ist).weekday() != 0,
              f"resets_at={resets_d} expected={expected_end.isoformat()}")
        check("usage carries top-up minutes with expiry dates and storage",
              "topup_minutes" in usage_d and "extra_minutes" in usage_d
              and "buckets" in usage_d and "storage" in usage_d,
              str(sorted(usage_d.keys())))
        status, text = req("GET", "/api/plans")
        public = body_json(text)
        by_slug = {p.get("slug"): p for p in public if isinstance(p, dict)}
        check("GET /api/plans 200 with the 4 plans",
              status == 200 and len(public) == 4, f"{status} {text[:200]}")
        forbidden = ("daily_minutes", "processing_minutes_per_month",
                     "max_clips_per_video", "max_clips_per_month")
        check("no plan exposes a daily/monthly/clips-per-video field",
              all(all(f not in p for f in forbidden) for p in public),
              str([sorted(p.keys()) for p in public]))
        check("no plan feature mentions per-day, per-month or clips",
              all("per day" not in " ".join(p.get("features") or []).lower()
                  and "per month" not in " ".join(p.get("features") or []).lower()
                  and "clip" not in " ".join(p.get("features") or []).lower()
                  for p in public),
              str([p.get("features") for p in public]))
        check("plan features show weekly minutes (Creator 90 / week)",
              "90 processing minutes / week" in (by_slug.get("creator", {}).get("features") or []),
              str(by_slug.get("creator", {}).get("features")))
        check("free plan shows 20 processing minutes / week",
              "20 processing minutes / week" in (by_slug.get("starter", {}).get("features") or []),
              str(by_slug.get("starter", {}).get("features")))

        # --- (e) blocked with the right reset time --------------------
        print("== (e) blocked with the right reset time ==")
        user_e = f"weekly-e-{TAG}@example.com"
        set_override(user_e, {"weekly_minutes": 1.0})
        pe1 = ready_project(user_e, video30)
        status, _text, job = analyze_and_wait(user_e, pe1)
        check("first 30s video uses 0.5 of the 1.0 weekly limit",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        usage_e = get_usage(user_e)
        check("usage shows 0.5 used of 1.0 this week",
              usage_e.get("weekly", {}).get("used") == 0.5
              and usage_e.get("weekly", {}).get("limit") == 1.0,
              str(usage_e.get("weekly")))
        pe2 = ready_project(user_e, video60)
        status, text = analyze(user_e, pe2)
        detail = body_json(text).get("detail", {})
        check("60s video (1 min > 0.5 remaining) -> 422 WEEKLY_LIMIT",
              status == 422 and detail.get("code") == "WEEKLY_LIMIT",
              f"{status} {text[:300]}")
        msg_e = detail.get("message") or ""
        check("WEEKLY_LIMIT message names the actual reset date/time",
              "Resets" in msg_e and "in " in msg_e, msg_e)
        check("WEEKLY_LIMIT resets_at matches GET /api/usage",
              detail.get("resets_at") == usage_e.get("weekly", {}).get("resets_at"),
              f"detail={detail.get('resets_at')} usage={usage_e.get('weekly', {}).get('resets_at')}")
        check("WEEKLY_LIMIT action is upgrade for a Free user",
              detail.get("action") == "upgrade", str(detail))
        # Video longer than the WHOLE weekly limit.
        user_e2 = f"weekly-e2-{TAG}@example.com"
        make_paid(user_e2)
        set_override(user_e2, {"weekly_minutes": 0.5})
        pe3 = ready_project(user_e2, video60)
        status, text = analyze(user_e2, pe3)
        detail2 = body_json(text).get("detail", {})
        check("60s video vs a 0.5 weekly limit -> 422 VIDEO_EXCEEDS_WEEKLY_LIMIT",
              status == 422 and detail2.get("code") == "VIDEO_EXCEEDS_WEEKLY_LIMIT",
              f"{status} {text[:300]}")
        msg_e2 = detail2.get("message") or ""
        check("exceeds-weekly message names the video length and the weekly limit",
              "1 minutes" in msg_e2 and "weekly limit of 0 minutes" in msg_e2, msg_e2)
        check("exceeds-weekly message suggests top-up (user is eligible)",
              "Buy top-up minutes" in msg_e2, msg_e2)
        check("exceeds-weekly action is topup",
              detail2.get("action") == "topup", str(detail2))
        check("exceeds-weekly carries no resets_at (waiting will not fix it)",
              detail2.get("resets_at") is None, str(detail2))

        # --- (f) top-up used only after weekly, oldest first --------
        print("== (f) top-up after weekly, oldest first ==")
        user_f = f"weekly-f-{TAG}@example.com"
        make_paid(user_f)
        set_override(user_f, {"weekly_minutes": 0.5})
        bucket_a = grant_bucket(user_f, 0.5, "promo", 1, "test bucket A (expires soon)")
        bucket_b = grant_bucket(user_f, 5, "promo", 30, "test bucket B (expires later)")
        pf1 = ready_project(user_f, video30)
        status, _text, job = analyze_and_wait(user_f, pf1)
        check("analyze 1 done (weekly covers 0.5)",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        check("plan-first: both buckets untouched after analyze 1",
              bucket_remaining(user_f, bucket_a["id"]) == 0.5
              and bucket_remaining(user_f, bucket_b["id"]) == 5, "")
        pf2 = ready_project(user_f, video30)
        status, _text, job = analyze_and_wait(user_f, pf2)
        check("analyze 2 done (bucket covers the excess)",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        check("oldest-expiring bucket drained first (A 0, B untouched)",
              bucket_remaining(user_f, bucket_a["id"]) == 0
              and bucket_remaining(user_f, bucket_b["id"]) == 5, "")

        # --- (g) two parallel jobs cannot overspend -------------------
        print("== (g) parallel jobs cannot overspend ==")
        user_g = f"weekly-g-{TAG}@example.com"
        make_paid(user_g)
        set_override(user_g, {"weekly_minutes": 0.5})
        pg1 = ready_project(user_g, video30)
        pg2 = ready_project(user_g, video30)
        results: list = []

        def _fire(pid):
            results.append(analyze(user_g, pid))

        threads = [threading.Thread(target=_fire, args=(pid,)) for pid in (pg1, pg2)]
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
              get_usage(user_g).get("weekly", {}).get("used") in (0.0, 0.5),
              str(get_usage(user_g).get("weekly")))

        # --- (h) cancelled releases, finished charges -----------------
        print("== (h) cancelled releases, finished charges ==")
        user_h = f"weekly-h-{TAG}@example.com"
        make_paid(user_h)
        set_override(user_h, {"weekly_minutes": 1.0})
        ph1 = ready_project(user_h, video30)
        status, text = analyze(user_h, ph1)
        job_h = body_json(text).get("job") or {}
        job_id = job_h.get("id", "")
        check("analyze accepted (202)", status == 202, f"{status} {text[:300]}")
        st_c, _tx_c = req("POST", f"/api/jobs/{job_id}/cancel", headers=user_headers(user_h))
        check("cancel -> 200", st_c == 200, f"{st_c} {_tx_c[:200]}")
        terminal = ""
        for _ in range(12):
            job_now = wait_job(job_id, user_h, timeout=10)
            terminal = job_now.get("status", "")
            if terminal in ("cancelled", "done", "failed"):
                break
            time.sleep(2)
        check("job reaches a terminal state after cancel",
              terminal in ("cancelled", "done"), f"status={terminal}")
        if terminal == "cancelled":
            released = False
            for _ in range(30):
                if get_usage(user_h).get("weekly", {}).get("used") == 0:
                    released = True
                    break
                time.sleep(2)
            check("cancelled job releases its minutes (weekly used back to 0)",
                  released, str(get_usage(user_h).get("weekly")))
        elif terminal == "done":
            # The 30s transcription finished before the cancel
            # landed — the 0.5 minutes are charged, not released.
            check("job finished before the cancel: charged exactly 0.5 minutes",
                  get_usage(user_h).get("weekly", {}).get("used") == 0.5,
                  str(get_usage(user_h).get("weekly")))
        # A finished job charges exactly the video minutes (separate
        # user, so a fast finish in the cancel test above cannot
        # steal this user's allowance).
        user_h2 = f"weekly-h2-{TAG}@example.com"
        make_paid(user_h2)
        set_override(user_h2, {"weekly_minutes": 1.0})
        ph2 = ready_project(user_h2, video60)
        status, _text, job2 = analyze_and_wait(user_h2, ph2)
        check("60s video analyzes to done",
              status == 202 and (job2 or {}).get("status") == "done",
              f"{status} {str(job2)[:200]}")
        check("finished 60s job charged exactly 1.0 weekly minute",
              get_usage(user_h2).get("weekly", {}).get("used") == 1.0,
              str(get_usage(user_h2).get("weekly")))

        # --- (i) admin cannot save weekly < max_video -----------------
        print("== (i) plan validation (weekly >= max_video) ==")
        status, text = req("PATCH", "/api/admin/plans/creator",
                           body={"weekly_minutes": 10}, headers=ADMIN)
        check("PATCH creator weekly 10 < max_video 30 -> 422",
              status == 422, f"{status} {text[:300]}")
        check("weekly-vs-max_video error is the clear message",
              "Weekly limit must be at least the maximum video length." in text,
              text[:300])
        status, text = req("PATCH", "/api/admin/plans/creator",
                           body={"weekly_minutes": 90}, headers=ADMIN)
        check("PATCH creator with the valid weekly value -> 200",
              status == 200, f"{status} {text[:300]}")
        status, text = req("POST", "/api/admin/plans",
                           body={"slug": "test-bad-weekly", "name": "Test Bad Weekly",
                                 "processing_minutes_per_month": 100,
                                 "max_clips_per_month": 10, "storage_gb": 2,
                                 "max_video_minutes": 30, "weekly_minutes": 10},
                           headers=ADMIN)
        check("POST a new plan with weekly < max_video -> 422",
              status == 422, f"{status} {text[:300]}")
        status, text = req("POST", "/api/admin/plans",
                           body={"slug": "test-good-weekly", "name": "Test Good Weekly",
                                 "price_monthly_inr_paise": 100,
                                 "processing_minutes_per_month": 100,
                                 "max_clips_per_month": 10, "storage_gb": 2,
                                 "max_video_minutes": 10, "weekly_minutes": 20},
                           headers=ADMIN)
        check("POST a new plan with valid weekly limits -> 201",
              status == 201, f"{status} {text[:300]}")
        if status == 201:
            status, text = req("DELETE", "/api/admin/plans/test-good-weekly",
                               headers=ADMIN)
            check("DELETE the test plan -> 200", status == 200, f"{status} {text[:200]}")

        # --- (j) admin usage report is by (user, week) ----------------
        print("== (j) admin usage report by user and week ==")
        status, text = req("GET", f"/api/admin/usage/report?user_id={user_h2}",
                           headers=ADMIN)
        report = body_json(text)
        rows = report.get("rows") or []
        check("usage report returns rows for the user",
              status == 200 and len(rows) >= 1, f"{status} {text[:300]}")
        check("usage report rows are keyed by week_start (not a day)",
              all("week_start" in r for r in rows), str(rows)[:300])
        check("usage report row counts the finished 60s job (1.0 min)",
              any(r.get("minutes_used") == 1.0 for r in rows), str(rows)[:300])

        # --- live-data guard -------------------------------------------
        print("== live-data guard ==")
        check("live plans.json untouched by this suite",
              sha256(live_plans) == live_plans_before,
              f"hash {live_plans_before} -> {sha256(live_plans)}")
        check("live razorpay_plans.json hash identical before/after",
              sha256(live_razorpay) == live_razorpay_before,
              f"{live_razorpay_before} -> {sha256(live_razorpay)}")
        check("live minute_buckets.json untouched by this suite",
              sha256(live_buckets) == live_buckets_before,
              f"hash {live_buckets_before} -> {sha256(live_buckets)}")
        check("live topup_orders.json untouched by this suite",
              sha256(live_orders) == live_orders_before,
              f"hash {live_orders_before} -> {sha256(live_orders)}")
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
