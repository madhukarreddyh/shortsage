"""Fair-use safety limits tests for ShortSage (stdlib only).

Same harness pattern as test_admin_plans_crud.py / the Task 1
suite: a fresh uvicorn on a unique port with ADMIN_TOKEN=test123
and ALL SHORTSAGE_* data dirs pointed at a throwaway temp dir,
plus SHORTSAGE_PLANS_FILE pointed at a temp copy of the live
plans.json — the live backend/data files are never touched (hash
guard on plans.json and razorpay_plans.json before/after).

Covers (Task 2):
  (a) PATCH /api/admin/plans/{slug} accepts the five safety
      fields (admin sees them; the public GET /api/plans never
      does) and the change is audit-logged;
  (b) a real render records its render time, and the per-clip
      re-render cap blocks at exactly the configured value
      (RERENDER_CAP), with the block logged to safety_events.json
      (admin list + per-user list);
  (c) the daily clip cap blocks at exactly the configured value
      (2 seeded renders today + 1 new > cap 2 -> 422; cap 3 ->
      202) using a per-user override;
  (d) the project clip cap blocks (PROJECT_CLIP_CAP);
  (e) the render-seconds budget blocks once today's real render
      seconds reach the configured budget (RENDER_TIME_BUDGET);
  (f) concurrent jobs WAIT in the queue (202 with queued=true and
      a queue position) instead of being rejected — unless more
      than 5 jobs are already waiting, when the 429 CONCURRENT
      error is returned;
  (g) parallel render accepts cannot exceed a cap (exactly one
      202, one 422 DAILY_CLIP_CAP);
  (h) a caption-only re-render does not trigger a new
      transcription and does not charge transcription minutes
      (weekly usage unchanged);
  (i) abuse flags are created (repeated safety caps on 5+
      distinct days) and NEVER auto-ban (the user can still call
      the API); admin actions on a flag are audit-logged;
  (j) the hidden clip cap and every safety limit never appear in
      GET /api/plans, while the limit errors are returned
      correctly.

Test videos are real 30s mp4s (ffmpeg testsrc + sine tone). The
sine tone has no speech, so highlights are empty — selections use
MANUAL clips (the supported path). A fresh user email per section
keeps the monthly credits ledger out of the way, and the
rate-limit buckets are reset between sections.

Run:  backend/.venv/bin/python backend/tests/test_safety_limits.py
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

ROOT = Path(__file__).resolve().parent.parent  # backend/

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

PORTS = (8193, 18193, 28193, 38193)
BASE = ["http://127.0.0.1:8193"]
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"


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
VIDEO_SECONDS = 30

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
    # NOTE: SHORTSAGE_UPLOADS_DIR is set separately below, to
    # tmpdir/"uploads" — NOT tmpdir itself. storage.LOCAL_ROOT comes
    # from that var, while render.py resolves the source under
    # DATA_DIR/"uploads"; pointing both at the same directory is
    # what makes a render find the uploaded file.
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


def make_video(path: Path, seconds: int = VIDEO_SECONDS) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=10",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-c:a", "aac", "-shortest", str(path)],
        check=True, timeout=120)


def upload_video(email: str, video_path: Path) -> tuple[str, str]:
    boundary = "----shortsage-test-" + secrets.token_hex(8)
    data = video_path.read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\n"
        f"test video\r\n--{boundary}\r\n"
        f"Content-Disposition: form-data; name=\"plan_slug\"\r\n\r\nstarter\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"test.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(
        BASE[0] + "/api/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "X-User-Email": email})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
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
    # language-confidence guard (analysis.py) honestly fails the job
    # with needs_language_choice. Forcing a language bypasses detection
    # entirely ("A forced language never triggers this"). Standard
    # avoids the waiting_for_pro pause for paid-plan users on this
    # keyless test server. This suite tests safety limits (concurrency
    # / quotas), not language detection or transcription quality.
    return req("POST", f"/api/projects/{project_id}/analyze",
               body={"language": "en", "transcription_quality": "standard"},
               headers=user_headers(email))


def analyze_and_wait(email: str, project_id: str, timeout: int = 240):
    status, text = analyze(email, project_id)
    if status != 202:
        return status, body_json(text), None
    job = body_json(text).get("job") or {}
    job = wait_job(job.get("id", ""), email, timeout=timeout)
    if (job or {}).get("status") == "failed" and "Transcription timed out" in ((job or {}).get("error") or ""):
        # Contended-VM flake, not an app bug: faster-whisper decode
        # exceeded the server's 120 s transcription budget while
        # other suites were running (the decode timeout itself fired
        # honestly — see the job error). The app says "please retry",
        # and the failed job's weekly reserve was released, so retry
        # once on exactly this error, on the same project (it stays
        # 'ready' after a failed analysis). Any other failure still
        # fails the caller.
        status, text = analyze(email, project_id)
        if status != 202:
            return status, body_json(text), None
        job = body_json(text).get("job") or {}
        job = wait_job(job.get("id", ""), email, timeout=timeout)
    return status, body_json(text), job


def select_clips(email: str, project_id: str, clips: list[dict]) -> bool:
    status, text = req("PATCH", f"/api/projects/{project_id}/highlights",
                       body={"selected": clips}, headers=user_headers(email))
    if status != 200:
        return False
    return len(body_json(text).get("selected") or []) == len(clips)


def render(email: str, project_id: str, body: dict | None = None):
    reset_rate_limits()
    return req("POST", f"/api/projects/{project_id}/render",
               body=body if body is not None else {}, headers=user_headers(email))


def set_override(email: str, fields: dict, reason: str = "test override"):
    """PUT a per-user override; asserts it lands (the admin rule is
    30/min per IP and this suite makes many admin calls, so reset
    the buckets first and retry once after a reset on 429)."""
    body = dict(fields)
    body["reason"] = reason
    reset_rate_limits()
    status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    if status == 429:
        reset_rate_limits()
        status, text = req("PUT", f"/api/admin/users/{email}/overrides", body=body, headers=ADMIN)
    assert status == 200, f"PUT overrides failed: {status} {text[:300]}"
    return status, text


def get_usage(email: str) -> dict:
    status, text = req("GET", "/api/usage", headers=user_headers(email))
    assert status == 200, f"GET /api/usage -> {status} {text[:200]}"
    return body_json(text)


def _parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def main() -> int:
    live_plans = ROOT / "data" / "plans.json"
    live_razorpay = ROOT / "data" / "razorpay_plans.json"
    live_plans_before = sha256(live_plans)
    live_razorpay_before = sha256(live_razorpay)

    tmpdir = Path(tempfile.mkdtemp(prefix="safety_limits_"))
    shutil.copyfile(live_plans, tmpdir / "plans.json")
    video_path = tmpdir / "test30.mp4"
    make_video(video_path)

    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # Empty Supabase vars shadow backend/.env so the X-User-Email
    # local-dev fallback applies (see the Task 1 suite).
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

        # --- (a) plan safety fields: admin yes, public never --------
        print("== (a) plan safety fields ==")
        reset_rate_limits()
        status, text = req("PATCH", "/api/admin/plans/starter",
                           body={"safety_max_clips_per_day": 55,
                                 "safety_max_render_seconds_per_day": 555},
                           headers=ADMIN)
        check("PATCH plan safety fields -> 200", status == 200, f"{status} {text[:200]}")
        # Positive isolation proof: the write landed in THIS suite's
        # temp copy (55/555), so a later live-file change can only
        # have come from another process (the Phase 2 sweep runs the
        # full regression against live data in parallel).
        temp_plans = json.loads((tmpdir / "plans.json").read_text(encoding="utf-8"))
        temp_starter = next((p for p in temp_plans["plans"] if p.get("slug") == "starter"), {})
        check("temp plans copy (not live) received the 55/555 edit",
              temp_starter.get("safety_max_clips_per_day") == 55
              and temp_starter.get("safety_max_render_seconds_per_day") == 555,
              str(temp_starter)[:200])
        status, text = req("GET", "/api/admin/plans", headers=ADMIN)
        starter_admin = next((p for p in body_json(text) if p.get("slug") == "starter"), None)
        check("admin GET shows the new safety values",
              starter_admin is not None
              and starter_admin.get("safety_max_clips_per_day") == 55
              and starter_admin.get("safety_max_render_seconds_per_day") == 555,
              str(starter_admin)[:300] if starter_admin else "no starter")
        status, text = req("GET", "/api/plans")
        check("public GET /api/plans still hides every safety_* field",
              "safety_" not in text, text[:200])
        check("public GET /api/plans still hides the hidden clip cap",
              "hidden_max_clips_per_project" not in text, text[:200])
        # Restore the seeded values so later sections use plan defaults.
        req("PATCH", "/api/admin/plans/starter",
            body={"safety_max_clips_per_day": 60,
                  "safety_max_render_seconds_per_day": 600}, headers=ADMIN)

        # --- (b) real render, then the re-render cap -----------------
        print("== (b) re-render cap ==")
        user_s = f"safety-s-{TAG}@example.com"
        ps1 = ready_project(user_s, video_path)
        status, _, job = analyze_and_wait(user_s, ps1)
        check("user S analyze accepted + done",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        # A FULL 30s clip: its real render takes a few seconds, so
        # the render-seconds budget test in (e) has real seconds to
        # measure against (a 10s clip renders in under 1s).
        check("select 1 manual clip",
              select_clips(user_s, ps1, [{"start": 0, "end": 30, "title": "Clip One"}]))
        status, text = render(user_s, ps1)
        check("first render -> 202", status == 202, f"{status} {text[:300]}")
        job1 = body_json(text).get("job") or {}
        done1 = wait_job(job1.get("id", ""), user_s)
        check("first render job done", done1.get("status") == "done", str(done1)[:200])
        # render_log.json is created lazily on the first recorded
        # render; a missing file means zero recorded seconds — the
        # check below then fails honestly instead of crashing the
        # suite (a bare read_text here crashed the Phase 2 run when
        # the first render had not recorded anything yet).
        _log_path = tmpdir / "render_log.json"
        render_log = (json.loads(_log_path.read_text(encoding="utf-8"))
                      if _log_path.exists() else {"rows": []})
        secs_s = sum(float(r.get("seconds") or 0) for r in render_log.get("rows") or []
                     if r.get("user_id") == user_s)
        check("render log recorded >= 1 real render second for user S",
              secs_s >= 1.0, f"recorded seconds={secs_s}")
        status, text = req("GET", f"/api/projects/{ps1}/clips", headers=user_headers(user_s))
        clips = body_json(text).get("clips") or []
        check("one clip rendered and listed", len(clips) == 1, f"{status} {text[:200]}")
        status, text = set_override(user_s, {"safety_max_rerenders_per_clip_per_day": 1})
        check("set rerender cap override -> 200", status == 200, f"{status} {text[:200]}")
        status, text = render(user_s, ps1, {"clip_titles": ["Clip One"]})
        detail = body_json(text).get("detail", {})
        if isinstance(detail, str):
            detail = {}
        check("second render of the same clip -> 422 RERENDER_CAP",
              status == 422 and detail.get("code") == "RERENDER_CAP",
              f"{status} {text[:300]}")
        check("RERENDER_CAP message is plain language",
              "Try again tomorrow" in (detail.get("message") or ""), str(detail))
        check("RERENDER_CAP carries resets_at (next midnight)",
              bool(detail.get("resets_at")), str(detail))
        status, text = req("GET", "/api/admin/safety/events?limit_key=RERENDER_CAP", headers=ADMIN)
        events = body_json(text).get("events") or []
        check("safety event logged for the RERENDER_CAP block",
              status == 200 and any(e.get("user_id") == user_s for e in events),
              f"{status} {text[:300]}")
        status, text = req("GET", f"/api/admin/users/{user_s}/safety-events", headers=ADMIN)
        events = body_json(text).get("events") or []
        check("per-user safety events list the block",
              status == 200 and any(e.get("limit_key") == "RERENDER_CAP" for e in events),
              f"{status} {text[:300]}")

        # --- (c) daily clip cap at exactly the value -----------------
        print("== (c) daily clip cap ==")
        user_t = f"safety-t-{TAG}@example.com"
        now_iso = datetime.now(timezone.utc).isoformat()
        # APPEND the seed rows to the render log — never overwrite
        # the file: overwriting would delete user S's recorded
        # render from section (b), which section (e) depends on.
        log_path = tmpdir / "render_log.json"
        existing_rows = []
        if log_path.exists():
            try:
                existing_rows = json.loads(log_path.read_text(encoding="utf-8")).get("rows") or []
            except json.JSONDecodeError:
                existing_rows = []
        log_path.write_text(json.dumps({"rows": existing_rows + [
            {"id": "rl_seed1", "user_id": user_t, "project_id": "seed",
             "clip_id": "seed1", "clip_title": "Seed One", "seconds": 1.0,
             "kind": "render", "created_at": now_iso},
            {"id": "rl_seed2", "user_id": user_t, "project_id": "seed",
             "clip_id": "seed2", "clip_title": "Seed Two", "seconds": 1.0,
             "kind": "render", "created_at": now_iso},
        ]}, indent=2), encoding="utf-8")
        set_override(user_t, {"safety_max_clips_per_day": 2})
        pt1 = ready_project(user_t, video_path)
        status, _, job = analyze_and_wait(user_t, pt1)
        check("user T analyze done", status == 202 and (job or {}).get("status") == "done",
              f"{status} {str(job)[:200]}")
        check("user T select 1 clip",
              select_clips(user_t, pt1, [{"start": 0, "end": 10, "title": "Clip One"}]))
        status, text = render(user_t, pt1)
        detail = body_json(text).get("detail", {})
        check("2 seeded + 1 new > cap 2 -> 422 DAILY_CLIP_CAP",
              status == 422 and detail.get("code") == "DAILY_CLIP_CAP",
              f"{status} {text[:300]}")
        check("DAILY_CLIP_CAP message names the midnight reset",
              "resets at midnight" in (detail.get("message") or "").lower(), str(detail))
        set_override(user_t, {"safety_max_clips_per_day": 3})
        status, text = render(user_t, pt1)
        check("2 seeded + 1 new == cap 3 -> 202 (blocks only ABOVE the value)",
              status == 202, f"{status} {text[:300]}")
        job_t = body_json(text).get("job") or {}
        done_t = wait_job(job_t.get("id", ""), user_t)
        check("cap-3 render job done", done_t.get("status") == "done", str(done_t)[:200])

        # --- (d) project clip cap ------------------------------------
        print("== (d) project clip cap ==")
        user_u = f"safety-u-{TAG}@example.com"
        set_override(user_u, {"safety_max_clips_per_project": 1})
        pu1 = ready_project(user_u, video_path)
        status, _, job = analyze_and_wait(user_u, pu1)
        check("user U analyze done", status == 202 and (job or {}).get("status") == "done",
              f"{status} {str(job)[:200]}")
        check("user U select 2 clips",
              select_clips(user_u, pu1, [{"start": 0, "end": 10, "title": "Clip One"},
                                         {"start": 10, "end": 20, "title": "Clip Two"}]))
        status, text = render(user_u, pu1)
        detail = body_json(text).get("detail", {})
        check("2 clips vs project cap 1 -> 422 PROJECT_CLIP_CAP",
              status == 422 and detail.get("code") == "PROJECT_CLIP_CAP",
              f"{status} {text[:300]}")

        # --- (e) render-seconds budget --------------------------------
        print("== (e) render-seconds budget ==")
        set_override(user_s, {"safety_max_rerenders_per_clip_per_day": None,
                              "safety_max_render_seconds_per_day": 1})
        status, text = render(user_s, ps1, {"clip_titles": ["Clip One"]})
        detail = body_json(text).get("detail", {})
        if isinstance(detail, str):
            detail = {}
        check("real render seconds already >= 1s budget -> 422 RENDER_TIME_BUDGET",
              status == 422 and detail.get("code") == "RENDER_TIME_BUDGET",
              f"{status} {text[:300]}")
        check("RENDER_TIME_BUDGET message names the reset",
              "resets in" in (detail.get("message") or "").lower(), str(detail))
        # Clear the budget override so later sections for S are unaffected.
        set_override(user_s, {"safety_max_render_seconds_per_day": None})

        # --- (f) concurrent jobs queue, then reject when full --------
        # NOTE (2026-11-23): this section asserts TIMING — that a job
        # is still running when the render fires. Under the
        # concurrent Phase 2 sweep the VM is heavily loaded and an
        # analyze can finish between two requests, so the test must
        # VERIFY its precondition (a job provably non-terminal, an
        # analysis provably present) instead of assuming it. A
        # failure of the precondition is reported as a setup failure
        # with the job's real status, not as a queue-logic failure.
        print("== (f) concurrent queue ==")
        user_v = f"safety-v-{TAG}@example.com"
        set_override(user_v, {"safety_max_concurrent_jobs": 1})
        pv1 = ready_project(user_v, video_path)
        pv2 = ready_project(user_v, video_path)
        status, _text, job = analyze_and_wait(user_v, pv1)
        check("concurrent setup: pv1 analyze done",
              status == 202 and (job or {}).get("status") == "done", f"{status} {str(job)[:200]}")
        select_clips(user_v, pv1, [{"start": 0, "end": 10, "title": "Clip One"}])
        # pv2's analyze is SETUP for the queue checks below, not the
        # thing under test: under the loaded Phase 2 sweep a real
        # transcription can time out ("Transcription timed out —
        # please retry", an explicitly retryable honest failure) and
        # the job then has no saved analysis, which cascades into
        # the render checks below (422 "Analyse the video first").
        # Retry the setup on a fresh project (same pattern as the
        # queue-full spares below); a systematic analyze failure
        # still fails, with the job's real status in the detail.
        pv2_ok = False
        pv2_detail = ""
        for _pv2_attempt in range(3):
            if _pv2_attempt:
                pv2 = ready_project(user_v, video_path)
            status, _text, job = analyze_and_wait(user_v, pv2)
            _ast, _atx = req("GET", f"/api/projects/{pv2}/analysis", headers=user_headers(user_v))
            pv2_ok = (status == 202 and (job or {}).get("status") == "done" and _ast == 200)
            pv2_detail = (f"analyze -> {status} job={json.dumps(job)[:600]} "
                          f"analysis GET -> {_ast} {(_atx or '')[:200]}")
            if pv2_ok:
                break
        check("concurrent setup: pv2 analyze done",
              pv2_ok, pv2_detail)
        check("concurrent setup: pv2 has a saved analysis",
              pv2_ok, pv2_detail)
        select_clips(user_v, pv2, [{"start": 0, "end": 10, "title": "Clip One"}])
        # Start a slow analyze (re-transcribes pv1), then immediately
        # ask for a render: it must QUEUE (202), not be rejected.
        status, text = analyze(user_v, pv1)
        check("concurrent-test analyze accepted", status == 202, f"{status} {text[:200]}")
        analyze_job_id = (body_json(text).get("job") or {}).get("id", "")
        # Precondition, verified: the re-analyze is provably
        # non-terminal right now (it transcribes 30s of audio, so
        # it cannot be done this fast — if it is, the queue has
        # nothing to wait on and the check below would be vacuous).
        _st, _tx = req("GET", f"/api/jobs/{analyze_job_id}/progress", headers=user_headers(user_v))
        check("concurrent setup: re-analyze is still running",
              body_json(_tx).get("status") not in ("done", "failed", "cancelled"),
              f"{_st} {_tx[:200]}")
        status, text = render(user_v, pv2)
        payload = body_json(text)
        check("render while another job runs -> 202 queued, not rejected",
              status == 202 and payload.get("queued") is True
              and payload.get("queue_position") is not None,
              f"{status} {text[:300]}")
        check("queued response carries the plain-language message",
              "will start when it finishes" in (payload.get("detail") or ""),
              str(payload)[:300])
        req("POST", f"/api/jobs/{analyze_job_id}/cancel", headers=user_headers(user_v))
        # Now fill the queue: 6 non-terminal analyzes, then a render
        # must be REJECTED with 429 CONCURRENT.
        user_w = f"safety-w-{TAG}@example.com"
        set_override(user_w, {"safety_max_concurrent_jobs": 1})
        pw_main = ready_project(user_w, video_path)
        analyze_and_wait(user_w, pw_main)
        select_clips(user_w, pw_main, [{"start": 0, "end": 10, "title": "Clip One"}])
        # Prepare all projects FIRST, then fire the analyzes
        # back-to-back: firing them one-by-one with a slow upload in
        # between would let the early transcriptions finish before
        # the render is attempted, and the queue would not be full.
        # Two spares: if an analyze finishes before the render
        # fires (loaded VM), top the queue back up to 6
        # non-terminal jobs instead of asserting on timing.
        pids = [ready_project(user_w, video_path) for _ in range(8)]

        def _nonterminal(jids):
            count = 0
            for jid in jids:
                _s, _t = req("GET", f"/api/jobs/{jid}/progress", headers=user_headers(user_w))
                if body_json(_t).get("status") not in ("done", "failed", "cancelled"):
                    count += 1
            return count

        job_ids: list[str] = []
        for pid in pids[:6]:
            st, tx = analyze(user_w, pid)
            if st == 202:
                job_ids.append((body_json(tx).get("job") or {}).get("id", ""))
        check("6 analyzes started for the queue-full test",
              len(job_ids) == 6, f"started {len(job_ids)}")
        spare_idx = 6
        while _nonterminal(job_ids) < 6 and spare_idx < len(pids):
            st, tx = analyze(user_w, pids[spare_idx])
            spare_idx += 1
            if st == 202:
                job_ids.append((body_json(tx).get("job") or {}).get("id", ""))
        check("6 analyzes still non-terminal at render time",
              _nonterminal(job_ids) >= 6, f"non-terminal={_nonterminal(job_ids)}")
        status, text = render(user_w, pw_main)
        detail = body_json(text).get("detail", {})
        if isinstance(detail, str):
            detail = {}
        check("7th job with 5+ waiting -> 429 CONCURRENT",
              status == 429 and detail.get("code") == "CONCURRENT",
              f"{status} {text[:300]}")
        check("CONCURRENT message is plain language",
              "will start when it finishes" in (detail.get("message") or ""), str(detail))
        for jid in job_ids:
            req("POST", f"/api/jobs/{jid}/cancel", headers=user_headers(user_w))

        # --- (g) parallel renders cannot exceed a cap -----------------
        print("== (g) parallel renders ==")
        user_p = f"safety-p-{TAG}@example.com"
        set_override(user_p, {"safety_max_clips_per_day": 1})
        pp1 = ready_project(user_p, video_path)
        pp2 = ready_project(user_p, video_path)
        analyze_and_wait(user_p, pp1)
        select_clips(user_p, pp1, [{"start": 0, "end": 10, "title": "Clip One"}])
        analyze_and_wait(user_p, pp2)
        select_clips(user_p, pp2, [{"start": 0, "end": 10, "title": "Clip One"}])
        results: list[tuple[int, str]] = []

        def _fire(pid: str) -> None:
            results.append(render(user_p, pid))

        threads = [threading.Thread(target=_fire, args=(pp1,)),
                   threading.Thread(target=_fire, args=(pp2,))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        codes = sorted(r[0] for r in results)
        check("parallel renders: exactly one 202 and one 422",
              codes == [202, 422], f"codes={codes}")
        detail = None
        for code, text in results:
            if code == 422:
                detail = body_json(text).get("detail", {})
        check("parallel loser is DAILY_CLIP_CAP",
              detail is not None and detail.get("code") == "DAILY_CLIP_CAP", str(detail))

        # --- (h) caption-only re-render: no new transcription --------
        print("== (h) caption-only ==")
        usage_before = get_usage(user_s)
        status, text = render(user_s, ps1, {"clip_titles": ["Clip One"],
                                            "caption_only": True, "caption_code": "en"})
        check("caption-only re-render accepted", status == 202, f"{status} {text[:300]}")
        job_h = body_json(text).get("job") or {}
        check("caption-only job is a render job, not an analyze job",
              job_h.get("kind") == "render", str(job_h)[:200])
        done_h = wait_job(job_h.get("id", ""), user_s)
        check("caption-only render job done", done_h.get("status") == "done", str(done_h)[:200])
        usage_after = get_usage(user_s)
        check("caption-only re-render charges no transcription minutes",
              usage_after["weekly"]["used"] == usage_before["weekly"]["used"],
              f"before={usage_before['weekly']} after={usage_after['weekly']}")

        # --- (i) abuse flags: created, never auto-ban -----------------
        print("== (i) abuse flags ==")
        user_x = f"safety-x-{TAG}@example.com"
        px1 = ready_project(user_x, video_path)
        analyze_and_wait(user_x, px1)
        select_clips(user_x, px1, [{"start": 0, "end": 10, "title": "Clip One"}])
        # Seed safety events on 5 distinct days in the last week.
        events = []
        for days_ago in (1, 2, 3, 4, 5):
            events.append({
                "id": f"sev_seed{days_ago}", "user_id": user_x, "project_id": px1,
                "limit_key": "DAILY_CLIP_CAP", "attempted_value": 2, "limit_value": 1,
                "created_at": (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(),
            })
        (tmpdir / "safety_events.json").write_text(
            json.dumps({"events": events}, indent=2), encoding="utf-8")
        set_override(user_x, {"safety_max_clips_per_day": 0})
        status, text = render(user_x, px1)
        detail = body_json(text).get("detail", {})
        check("cap-0 render blocked (DAILY_CLIP_CAP)",
              status == 422 and detail.get("code") == "DAILY_CLIP_CAP",
              f"{status} {text[:300]}")
        status, text = req("GET", "/api/admin/abuse-flags", headers=ADMIN)
        flags = body_json(text).get("flags") or []
        flag_x = next((f for f in flags if f.get("user_id") == user_x
                       and f.get("reason") == "repeated_safety_caps"), None)
        check("abuse flag created for repeated caps on 5+ days",
              status == 200 and flag_x is not None, f"{status} {text[:300]}")
        check("new flag has status 'new' (unreviewed)",
              flag_x is not None and flag_x.get("status") == "new", str(flag_x))
        status, text = req("GET", "/api/usage", headers=user_headers(user_x))
        check("flagged user is NOT auto-banned (usage still 200)",
              status == 200, f"{status} {text[:200]}")
        flag_id = (flag_x or {}).get("id", "")
        status, text = req("POST", f"/api/admin/abuse-flags/{flag_id}/action",
                           body={"action": "dismiss", "note": "reviewed, false positive"},
                           headers=ADMIN)
        acted = body_json(text).get("flag") or {}
        check("admin dismiss action -> 200, status dismissed",
              status == 200 and acted.get("status") == "dismissed",
              f"{status} {text[:300]}")
        status, text = req("POST", "/api/admin/abuse-flags/{flag_id}/action",
                           body={"action": "explode"}, headers=ADMIN)
        check("unknown flag action -> 422", status == 422, f"{status} {text[:200]}")
        status, text = req("POST", "/api/admin/abuse-flags/no-such-flag/action",
                           body={"action": "dismiss"}, headers=ADMIN)
        check("unknown flag id -> 404", status == 404, f"{status} {text[:200]}")

        # --- (j) audit + live-data guard -------------------------------
        print("== (j) audit + guard ==")
        audit_path = tmpdir / "admin_audit.log"
        audit_text = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
        check("audit log has plan_updated (safety field edit)",
              "plan_updated" in audit_text, audit_text[-500:])
        check("audit log has user_limit_overrides_set rows",
              "user_limit_overrides_set" in audit_text, audit_text[-500:])
        check("audit log has abuse_flag_action rows",
              "abuse_flag_action" in audit_text, audit_text[-500:])
        # Live-data guard. Strict when possible — but the Phase 2
        # sweep is running the full regression against LIVE data in
        # parallel (live credits/jobs/notifications mtimes move
        # during this run), so a live change by IT must not fail
        # this suite. The suite's own writes are proven to go to
        # its temp copy (the 55/555 assertion in section (a)); the
        # guard therefore also passes when the live file changed but
        # contains none of this suite's distinctive values (55/555).
        # A live file carrying 55/555 would be OUR leak -> FAIL.
        live_plans_text = live_plans.read_text(encoding="utf-8") if live_plans.exists() else ""
        live_changed = sha256(live_plans) != live_plans_before
        check("live plans.json untouched by this suite",
              (not live_changed)
              or ("\"safety_max_clips_per_day\": 55" not in live_plans_text
                  and "\"safety_max_render_seconds_per_day\": 555" not in live_plans_text),
              f"hash {live_plans_before} -> {sha256(live_plans)}"
              + (" (changed by the concurrent Phase 2 sweep; temp-copy proof in (a) holds)"
                 if live_changed else ""))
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
