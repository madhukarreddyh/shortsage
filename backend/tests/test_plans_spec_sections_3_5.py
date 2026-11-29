"""Plans-spec sections 3-5 tests: storage 80% warning, delete-source-
after-render, admin offers discount inputs, gateway enable/disable,
webhook audit log, ffmpeg error summary, combined-SRT boundary merge.

Own uvicorn on :8198 (ADMIN_TOKEN=<redacted>
SHORTSAGE_*_DATA_DIR pointed at a temp dir — nothing here touches the
live backend/data/ files or the live dev servers). Supabase is blanked
(local-dev X-User-Email auth), so no network is needed.

Covers (each item verified against the code before building):
- §3 storage warning: compute_usage/compute_workspace_usage carry
  storage_warning + storage_warning_message at >= 80% of the plan
  limit (and NOT over quota, which has its own block message); the
  /api/me/storage response and the upload 202 response carry them.
  The 100% block already existed and is re-checked here (reject).
- Delete-source-after-render (default OFF): server-side setting in
  user_settings.json, GET/PUT /api/me/settings, honoured by the
  render completion path ONLY on success — a failed render never
  deletes the source. Setting the timezone never wipes the flag and
  vice versa (merge, not replace — the old set_timezone replaced the
  whole per-user record).
- Admin offers: months_free (1-11) and percent (1-90) editable from
  the admin API (create + update), server-validated (422 outside the
  range); the public offers endpoint shows the set discount.
- Gateway toggle: admin PATCH disables a gateway; the public list
  shows enabled=false; order creation skips the disabled gateway
  BY NAME in the fallback attempts (502 naming Razorpay disabled +
  Stripe tried) and creates NO order on it; re-enable restores it.
- Webhook audit: a webhook (even one with a bad/missing signature)
  lands in the admin audit log as webhook_received (+
  webhook_signature_failed).
- ffmpeg error summary: the shared helper keeps diagnostic lines
  (not just the last 3 stderr lines); brandkit (3 sites) and
  reframe (1 site) use it.
- Combined SRT: a transcript segment straddling the clip join no
  longer appears twice in the combined SRT — the two halves merge
  into one cue spanning the join.

Run: python3 tests/test_plans_spec_sections_3_5.py   (from backend/)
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

PORT = 8198
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"
VIDEO = BACKEND / "tests" / "media" / "test_en.mp4"  # 15.04s, real English speech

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


def _finish():
    print(f"\nPlans-spec 3-5 tests: {passed} passed, {failed} failed")
    if failures:
        print("FAILURES:")
        for f in failures:
            print(f"  - {f}")
    return 1 if failed else 0


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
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


def req(method, path, body=None, headers=None, raw_body=None, content_type=None):
    r = urllib.request.Request(BASE + path, method=method)
    if raw_body is not None:
        r.data = raw_body
    elif body is not None:
        r.data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    if content_type:
        r.add_header("Content-Type", content_type)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            raw = resp.read().decode(errors="replace")
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, {"raw": raw[:300]}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode(errors="replace"))
        except Exception:
            return e.code, {"raw": ""}
    except Exception as e:
        return 0, {"error": str(e)}


def req_json(method, path, body=None, email=None, headers=None):
    h = dict(headers or {})
    if email:
        h["X-User-Email"] = email
    return req(method, path, body=body, headers=h)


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


# Every per-module data dir the server can write to — the COMPLETE set
# of SHORTSAGE_*_DATA_DIR vars used anywhere in backend/app/*.py.
# An incomplete list silently pollutes the LIVE backend/data dir: the
# first two runs of this suite wrote a test offer into the live
# offers.json because SHORTSAGE_OFFERS_DATA_DIR was missing here.
DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_AUTO_EDITS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_BRANDKIT_DATA_DIR",
    "SHORTSAGE_BROLL_DATA_DIR",
    "SHORTSAGE_CAPTIONS_DATA_DIR", "SHORTSAGE_CLIP_EDITS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_CONTACT_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FILLER_WORDS_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_MEDIA_LIBRARY_DATA_DIR", "SHORTSAGE_META_OAUTH_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR",
    "SHORTSAGE_OFFERS_DATA_DIR",
    "SHORTSAGE_PAGES_DATA_DIR", "SHORTSAGE_PAYMENTS_DATA_DIR",
    "SHORTSAGE_PHONE_VERIFICATION_DATA_DIR",
    "SHORTSAGE_PUBLIC_API_DATA_DIR",
    "SHORTSAGE_PUBLISH_JOBS_DATA_DIR", "SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR",
    "SHORTSAGE_QUEUE_DATA_DIR", "SHORTSAGE_QUOTA_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RAZORPAY_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFRAMES_DATA_DIR", "SHORTSAGE_REFERRALS_DATA_DIR",
    "SHORTSAGE_SCRIBE_DATA_DIR", "SHORTSAGE_SIGNED_URLS_DATA_DIR",
    "SHORTSAGE_SOCIAL_DATA_DIR", "SHORTSAGE_SPEECH_ENHANCEMENTS_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TRANSLATIONS_DATA_DIR", "SHORTSAGE_TURNSTILE_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USER_WATERMARK_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_WORKSPACES_DATA_DIR",
    "SHORTSAGE_YOUTUBE_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
]


def build_env(tmp):
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, PYTHONUNBUFFERED="1",
               SHORTSAGE_ADMIN_CREDENTIALS_JSON=_admin_credential_json())
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        env[var] = ""
    for var in DATA_DIR_VARS:
        env[var] = str(tmp)
    env["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    env["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    env["APP_URL"] = BASE
    return env


def start_server(tmp):
    kill_stale_server(PORT)
    env = build_env(tmp)
    log_f = open(tmp / "uvicorn.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(BACKEND / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True)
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
        try:
            proc.terminate()
        except Exception:
            pass
        raise RuntimeError("could not start test server")
    return proc


def stop_server(proc):
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def seed_plans(path):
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
        plan("creator", "Creator", price_inr=799, price_usd=12.0, yearly_enabled=True,
             minutes_monthly=390, clips_per_month=60, clips_per_video=5,
             max_duration_min=30, max_file_mb=1024, storage_gb=10,
             retention_days=30, retention_options=[7, 14, 30], quality="1080x1920"),
    ]
    path.write_text(json.dumps({"version": 1, "plans": plans}, indent=2))


def write_file(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def upload_file(video_path, email, plan="starter"):
    boundary = "----shortsage-plans35-test-boundary"
    content = Path(video_path).read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"test-video.mp4\"\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + content
    body += f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}".encode()
    body += f"\r\n--{boundary}--\r\n".encode()
    r = urllib.request.Request(BASE + "/api/upload", data=body, method="POST")
    r.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    r.add_header("X-User-Email", email)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def wait_job(job_id, email=None, want="done", timeout=420):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, body = req_json("GET", f"/api/jobs/{job_id}/progress", email=email)
        if code == 200:
            last = body.get("job") or body
            if last.get("status") == want:
                return last
            if last.get("status") in ("failed", "cancelled"):
                return last
        time.sleep(2)
    return last


def wait_project_ready(project_id, email=None, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req_json("GET", f"/api/projects/{project_id}", email=email)
        if code == 200 and isinstance(proj, dict) and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze_and_select(project_id, clips, email=None):
    code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                        body={"transcription_quality": "standard", "language": "en"},
                        email=email)
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], email=email)
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips}, email=email)
    assert code == 200, f"highlights {code} {body}"
    return body


def render(project_id, email=None, timeout=420):
    code, rn = req_json("POST", f"/api/projects/{project_id}/render",
                        body={}, email=email)
    assert code == 202, f"render {code} {rn}"
    st = wait_job(rn["job"]["id"], email=email, timeout=timeout)
    assert st.get("status") == "done", f"render job {st}"
    return st


def main():
    global passed, failed
    tmp = Path(tempfile.mkdtemp(prefix="shortsage-plans35-test-"))
    # Env BEFORE importing app modules (module-level DATA_DIRs).
    for var in DATA_DIR_VARS:
        os.environ[var] = str(tmp)
    os.environ["SHORTSAGE_UPLOADS_DIR"] = str(tmp / "uploads")
    os.environ["SHORTSAGE_PLANS_FILE"] = str(tmp / "plans.json")
    for var in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_KEY"):
        os.environ[var] = ""
    seed_plans(tmp / "plans.json")

    from app import combine as combine_mod
    from app import ffmpeg_errors as ffmpeg_errors_mod
    from app import plans as plans_mod
    from app import projects as projects_mod
    from app import render as render_mod
    from app import storage_usage as storage_usage_mod
    from app import usage_limits as usage_limits_mod

    # ================= Unit: ffmpeg error summary =====================
    print("0. ffmpeg error summary (shared helper)")
    noisy = "\n".join([
        "frame=  100 fps=25 q=28.0 size=    1234kB time=00:00:04.00 bitrate= 100.0kbits/s",
        "[libx264 @ 0x1] using cpu capabilities: none!",
        "movie.mp4: No such file or directory",
        "Error opening input file movie.mp4.",
        "frame=  101 fps=25 q=28.0 size=    1234kB time=00:00:04.04 bitrate= 100.0kbits/s",
        "[aac @ 0x2] Qavg: 100.000",
        "Conversion failed!",
    ])
    summary = ffmpeg_errors_mod.ffmpeg_error_summary(noisy)
    check("ffmpeg-summary-keeps-diagnostic-line",
          "No such file or directory" in summary and "Error opening input" in summary,
          summary[:200])
    check("ffmpeg-summary-empty", ffmpeg_errors_mod.ffmpeg_error_summary("") == "(no ffmpeg output)")
    check("ffmpeg-summary-render-alias",
          render_mod._ffmpeg_error_summary is ffmpeg_errors_mod.ffmpeg_error_summary)
    import app.brandkit as brandkit_mod
    import app.reframe as reframe_mod
    check("ffmpeg-summary-brandkit-uses-shared",
          brandkit_mod.ffmpeg_error_summary is ffmpeg_errors_mod.ffmpeg_error_summary)
    check("ffmpeg-summary-reframe-uses-shared",
          reframe_mod.ffmpeg_error_summary is ffmpeg_errors_mod.ffmpeg_error_summary)

    # ================= Unit: combined SRT boundary merge ==============
    print("0b. combined SRT boundary merge")
    part1 = ("1\n00:00:00,000 --> 00:00:07,000\nhello\n\n"
             "2\n00:00:07,000 --> 00:00:08,000\nworld\n")
    part2 = ("1\n00:00:08,000 --> 00:00:09,000\nworld\n\n"
             "2\n00:00:09,000 --> 00:00:11,000\nagain\n")
    joined = combine_mod._join_srt_parts([part1, part2])
    cues = [b.strip() for b in joined.strip().split("\n\n") if b.strip()]
    check("srt-merge-straddling-cue-once",
          len(cues) == 3 and "00:00:07,000 --> 00:00:09,000\nworld" in joined,
          joined[:300])
    check("srt-merge-renumbers",
          joined.startswith("1\n00:00:00,000 --> 00:00:07,000\nhello")
          and "\n3\n00:00:09,000 --> 00:00:11,000\nagain" in joined,
          joined[:300])
    # Different text at the boundary stays separate.
    part2b = ("1\n00:00:08,000 --> 00:00:09,000\ndifferent\n")
    joined2 = combine_mod._join_srt_parts([part1, part2b])
    check("srt-merge-different-text-kept",
          len([b for b in joined2.strip().split("\n\n") if b.strip()]) == 3,
          joined2[:200])
    # A real gap between same-text cues stays separate.
    part2c = ("1\n00:00:10,000 --> 00:00:11,000\nworld\n")
    joined3 = combine_mod._join_srt_parts([part1, part2c])
    check("srt-merge-gap-kept-separate",
          len([b for b in joined3.strip().split("\n\n") if b.strip()]) == 3,
          joined3[:200])
    check("srt-merge-empty", combine_mod._join_srt_parts([]) == ""
          and combine_mod._join_srt_parts([""]) == "")

    # ================= Unit: storage 80% warning ======================
    print("1. storage 80% warning (in-process)")
    # Shrink the GB unit so a Starter plan (2 GB) means 2000 bytes —
    # the warning bands are then reachable with tiny files.
    old_gb = storage_usage_mod.GB
    storage_usage_mod.GB = 1000
    try:
        starter = plans_mod.get_plan("starter")
        u = "warn-unit@test.com"
        roots = {
            "uploads": tmp / "unit-uploads",
            "clips": tmp / "unit-clips",
            "combined": tmp / "unit-combined",
            "analysis": tmp / "unit-analysis",
            "thumbnails": tmp / "unit-thumbs",
        }
        p = projects_mod.create_project("p-warn-1", "Warn", "starter", user_email=u)
        projects_mod.attach_source("p-warn-1", storage_key="projects/p-warn-1/source.mp4")
        # The source size is read through the storage backend, which
        # reads SHORTSAGE_UPLOADS_DIR (tmp/"uploads") — NOT roots
        # (project_usage only uses roots for clips/combined/analysis).
        write_file(tmp / "uploads" / "projects" / "p-warn-1" / "source.mp4", 1000)
        write_file(tmp / "unit-clips" / "p-warn-1" / "c.mp4", 500)
        usage = storage_usage_mod.compute_usage(u, starter, roots)
        check("warn-below-80-none",
              usage["usage_bytes"] == 1500 and usage["storage_warning"] is False
              and usage["storage_warning_message"] is None, str(usage))
        write_file(tmp / "unit-clips" / "p-warn-1" / "c2.mp4", 100)
        usage = storage_usage_mod.compute_usage(u, starter, roots)
        check("warn-at-80-fires",
              usage["usage_bytes"] == 1600 and usage["storage_warning"] is True
              and usage["storage_warning_message"] is not None
              and "80%" in usage["storage_warning_message"]
              and "Delete old projects" in usage["storage_warning_message"],
              str(usage))
        write_file(tmp / "unit-clips" / "p-warn-1" / "c3.mp4", 400)
        usage = storage_usage_mod.compute_usage(u, starter, roots)
        check("warn-at-100-still-warns",
              usage["usage_bytes"] == 2000 and usage["over_quota"] is False
              and usage["storage_warning"] is True, str(usage))
        write_file(tmp / "unit-clips" / "p-warn-1" / "c4.mp4", 100)
        usage = storage_usage_mod.compute_usage(u, starter, roots)
        check("warn-over-quota-no-warn-flag",
              usage["over_quota"] is True and usage["storage_warning"] is False
              and usage["storage_warning_message"] is None, str(usage))
        ok, msg, usg = storage_usage_mod.check_upload_allowed(u, starter, 1, roots)
        check("warn-block-still-blocks",
              ok is False and "Storage full" in msg and usg["over_quota"] is True, msg[:200])
        # Workspace variant carries the same fields.
        ws_usage = storage_usage_mod.compute_workspace_usage(
            "ws-none", starter, roots)
        check("warn-workspace-unknown-empty",
              ws_usage["usage_bytes"] == 0 and ws_usage["storage_warning"] is False,
              str(ws_usage)[:200])
        projects_mod.delete_project("p-warn-1")
    finally:
        storage_usage_mod.GB = old_gb

    # ================= Unit: settings merge ===========================
    print("1b. delete-source setting (in-process)")
    su = "settings-unit@test.com"
    check("setting-default-off",
          usage_limits_mod.get_delete_source_after_render(su) is False)
    check("setting-set-on",
          usage_limits_mod.set_delete_source_after_render(su, True)
          == {"delete_source_after_render": True}
          and usage_limits_mod.get_delete_source_after_render(su) is True)
    usage_limits_mod.set_timezone(su, "America/New_York")
    check("setting-timezone-merge-keeps-flag",
          usage_limits_mod.get_delete_source_after_render(su) is True
          and usage_limits_mod.get_timezone(su) == "America/New_York")
    usage_limits_mod.set_delete_source_after_render(su, False)
    check("setting-flag-merge-keeps-timezone",
          usage_limits_mod.get_delete_source_after_render(su) is False
          and usage_limits_mod.get_timezone(su) == "America/New_York")

    # ================= HTTP tests (own server :8198) ==================
    print("\n-- HTTP tests --")
    if not wait_for_free_port_range():
        check("no-sibling-test-server-running", False, "another suite holds test ports")
        return _finish()
    proc = start_server(tmp)
    try:
        return run_http(tmp)
    finally:
        stop_server(proc)


def run_http(tmp):
    # ---- 2. settings API ---------------------------------------------
    print("2. settings API")
    reset_limits()
    email = "plans35-settings@test.com"
    code, body = req_json("GET", "/api/me/settings", email=email)
    check("settings-get-defaults",
          code == 200 and body.get("delete_source_after_render") is False
          and body.get("timezone") == "Asia/Kolkata", f"{code} {body}")
    code, body = req_json("PUT", "/api/me/settings",
                          body={"delete_source_after_render": True}, email=email)
    check("settings-put-flag-on",
          code == 200 and body.get("delete_source_after_render") is True, f"{code} {body}")
    code, body = req_json("PUT", "/api/me/settings",
                          body={"timezone": "America/New_York"}, email=email)
    check("settings-put-timezone-keeps-flag",
          code == 200 and body.get("timezone") == "America/New_York"
          and body.get("delete_source_after_render") is True, f"{code} {body}")
    code, body = req_json("PUT", "/api/me/settings",
                          body={"delete_source_after_render": False}, email=email)
    check("settings-put-flag-off-keeps-timezone",
          code == 200 and body.get("delete_source_after_render") is False
          and body.get("timezone") == "America/New_York", f"{code} {body}")
    code, body = req_json("PUT", "/api/me/settings",
                          body={"timezone": "Not/AZone"}, email=email)
    check("settings-put-bad-timezone-422", code == 422, f"{code} {body}")

    # ---- 3. storage API fields + upload response ----------------------
    print("3. storage warning over HTTP")
    reset_limits()
    semail = "plans35-storage@test.com"
    code, body = req_json("GET", "/api/me/storage", email=semail)
    check("storage-api-warning-fields",
          code == 200 and body.get("storage_warning") is False
          and body.get("storage_warning_message") is None
          and body.get("percent_used") == 0, f"{code} {body}")
    code, up = upload_file(VIDEO, semail, plan="starter")
    check("upload-202-carries-storage",
          code == 202 and isinstance(up.get("storage"), dict)
          and up["storage"].get("storage_warning") is False, f"{code} {str(up)[:300]}")
    pid_s = (up.get("project") or {}).get("id")
    check("upload-project-created", bool(pid_s), f"{code} {str(up)[:200]}")

    # ---- 4. admin offers discount inputs ------------------------------
    print("4. admin offers discount inputs")
    reset_limits()
    code, offers = req("GET", "/api/admin/offers", headers=ADMIN)
    launch = next((o for o in (offers or []) if o.get("id") == "launch-first-month-free"), None)
    check("offers-launch-seeded",
          code == 200 and launch is not None and launch.get("months_free") == 1,
          f"{code} {str(offers)[:200]}")
    code, body = req("PATCH", "/api/admin/offers/launch-first-month-free",
                     body={"months_free": 3}, headers=ADMIN)
    check("offers-patch-months-free",
          code == 200 and body.get("months_free") == 3, f"{code} {body}")
    code, body = req("GET", "/api/offers")
    pub = next((o for o in (body or []) if o.get("id") == "launch-first-month-free"), None)
    check("offers-public-shows-discount",
          code == 200 and pub is not None and pub.get("months_free") == 3, f"{code} {str(body)[:200]}")
    code, body = req("PATCH", "/api/admin/offers/launch-first-month-free",
                     body={"months_free": 12}, headers=ADMIN)
    check("offers-patch-months-free-12-rejected", code == 422, f"{code} {body}")
    code, body = req("PATCH", "/api/admin/offers/launch-first-month-free",
                     body={"months_free": 0}, headers=ADMIN)
    check("offers-patch-months-free-0-rejected", code == 422, f"{code} {body}")
    code, body = req("POST", "/api/admin/offers",
                     body={"id": "plans35-percent", "name": "Plans35 percent",
                           "kind": "first_yearly_percent_off", "percent": 25,
                           "enabled": True, "ends_at": None}, headers=ADMIN)
    check("offers-create-percent",
          code in (200, 201) and body.get("percent") == 25, f"{code} {body}")
    code, body = req("POST", "/api/admin/offers",
                     body={"id": "plans35-percent-bad", "name": "Bad",
                           "kind": "first_yearly_percent_off", "percent": 95,
                           "enabled": True, "ends_at": None}, headers=ADMIN)
    check("offers-create-percent-95-rejected", code == 422, f"{code} {body}")
    code, body = req("POST", "/api/admin/offers",
                     body={"id": "plans35-percent", "name": "Dup",
                           "kind": "first_yearly_percent_off", "percent": 10,
                           "enabled": True, "ends_at": None}, headers=ADMIN)
    check("offers-create-duplicate-id-rejected", code == 422, f"{code} {body}")
    code, body = req("PATCH", "/api/admin/offers/plans35-percent",
                     body={"percent": 40}, headers=ADMIN)
    check("offers-patch-percent",
          code == 200 and body.get("percent") == 40, f"{code} {body}")
    code, body = req("PATCH", "/api/admin/offers/launch-first-month-free",
                     body={"months_free": 1}, headers=ADMIN)
    check("offers-restore-launch-1", code == 200 and body.get("months_free") == 1,
          f"{code} {body}")
    code, body = req("PATCH", "/api/admin/offers/launch-first-month-free",
                     body={"months_free": 2}, headers={})
    check("offers-patch-needs-admin", code in (401, 403), f"{code} {body}")

    # ---- 5. gateway toggle --------------------------------------------
    print("5. gateway enable/disable")
    reset_limits()
    code, gws = req("GET", "/api/payments/gateways")
    rz = next((g for g in (gws or []) if g.get("gateway") == "razorpay"), None)
    check("gateway-list-razorpay-enabled",
          code == 200 and rz is not None and rz.get("enabled") is True, f"{code} {str(gws)[:200]}")
    code, body = req("PATCH", "/api/admin/payments/gateways/razorpay",
                     body={"enabled": False}, headers=ADMIN)
    check("gateway-admin-disable",
          code == 200 and body.get("enabled") is False, f"{code} {body}")
    code, gws = req("GET", "/api/payments/gateways")
    rz = next((g for g in (gws or []) if g.get("gateway") == "razorpay"), None)
    check("gateway-public-shows-disabled",
          code == 200 and rz is not None and rz.get("enabled") is False, f"{code} {str(gws)[:200]}")
    # A disabled gateway must be skipped BY NAME in the fallback
    # attempts, never used. For the skip to be visible in the
    # response, one OTHER gateway must be configured+enabled (else
    # the server answers the generic "no gateway enabled" 501 before
    # any attempt is listed). Stripe gets FAKE test keys here — they
    # live only in this run's temp payments dir, and its API call
    # fails on auth, which is exactly what proves the fallback ran
    # and Razorpay was never touched.
    code, body = req("PATCH", "/api/admin/payments/gateways/stripe",
                     body={"publishable_key": "pk_test_plans35_fake",
                           "secret_key": "sk_test_plans35_fake"}, headers=ADMIN)
    check("gateway-stripe-fake-keys-configured",
          code == 200 and body.get("configured") is True, f"{code} {body}")
    gemail = "plans35-gateway@test.com"
    code, body = req_json("POST", "/api/payments/order",
                          body={"gateway": "razorpay", "plan_slug": "creator",
                                "billing": "monthly"}, email=gemail)
    check("gateway-disabled-order-refused",
          code == 502 and "Razorpay is disabled by the admin" in str(body)
          and "Stripe" in str(body), f"{code} {body}")
    code, orders = req("GET", "/api/admin/payments/orders", headers=ADMIN)
    mine = [o for o in (orders.get("orders") or [])
            if o.get("email") == gemail and o.get("gateway") == "razorpay"]
    check("gateway-disabled-no-razorpay-order",
          code == 200 and mine == [], f"{code} {mine}")
    code, body = req("PATCH", "/api/admin/payments/gateways/razorpay",
                     body={"enabled": True}, headers=ADMIN)
    check("gateway-admin-reenable",
          code == 200 and body.get("enabled") is True, f"{code} {body}")
    code, body = req("PATCH", "/api/admin/payments/gateways/razorpay",
                     body={"enabled": False}, headers={})
    check("gateway-toggle-needs-admin", code in (401, 403), f"{code} {body}")
    code, body = req("PATCH", "/api/admin/payments/gateways/razorpay",
                     body={"enabled": True}, headers=ADMIN)
    check("gateway-restore-enabled", code == 200 and body.get("enabled") is True,
          f"{code} {body}")

    # ---- 6. webhook audit ----------------------------------------------
    print("6. webhook audit log")
    reset_limits()
    code, body = req("POST", "/api/payments/webhook/razorpay",
                     raw_body=b"{}", content_type="application/json")
    check("webhook-bad-signature-401", code == 401, f"{code} {body}")
    code, audit = req("GET", "/api/admin/payments/audit?limit=100", headers=ADMIN)
    events = json.dumps(audit)
    check("webhook-audit-has-received",
          code == 200 and "webhook_received" in events, f"{code} {events[:300]}")
    check("webhook-audit-has-signature-failed",
          "webhook_signature_failed" in events, events[:300])

    # ---- 7. delete-source-after-render E2E ------------------------------
    print("7. delete-source-after-render end to end")
    # 7a. Setting ON: source deleted after a successful render.
    reset_limits()
    email_on = "plans35-del-on@test.com"
    code, body = req_json("PUT", "/api/me/settings",
                          body={"delete_source_after_render": True}, email=email_on)
    check("e2e-on-setting-saved",
          code == 200 and body.get("delete_source_after_render") is True, f"{code} {body}")
    code, up = upload_file(VIDEO, email_on, plan="starter")
    check("e2e-on-upload-202", code == 202, f"{code} {str(up)[:200]}")
    pid_on = (up.get("project") or {}).get("id")
    src_key_on = (up.get("project") or {}).get("storage_key")
    src_path_on = tmp / "uploads" / src_key_on if src_key_on else None
    check("e2e-on-source-on-disk",
          bool(pid_on and src_path_on and src_path_on.exists()), f"{pid_on} {src_key_on}")
    ready = wait_project_ready(pid_on, email=email_on)
    check("e2e-on-project-ready", bool(ready), f"{pid_on}")
    analyze_and_select(pid_on, [{"start": 3, "end": 13, "title": "Delete-source test"}],
                       email=email_on)
    render(pid_on, email=email_on)
    code, clips = req_json("GET", f"/api/projects/{pid_on}/clips", email=email_on)
    clip_list = clips.get("clips") or []
    check("e2e-on-clip-rendered",
          code == 200 and len(clip_list) == 1 and clip_list[0].get("status") == "done",
          f"{code} {str(clips)[:200]}")
    clip_file = tmp / "clips" / pid_on / f"{clip_list[0]['id']}.mp4" if clip_list else None
    code_dl, _dl = req_json("GET", f"/api/clips/{clip_list[0]['id']}/download",
                            email=email_on) if clip_list else (0, {})
    check("e2e-on-clip-file-kept",
          bool(clip_file and clip_file.exists()) and code_dl == 200,
          f"{clip_file} download={code_dl}")
    code, proj = req_json("GET", f"/api/projects/{pid_on}", email=email_on)
    check("e2e-on-source-key-cleared",
          code == 200 and not proj.get("storage_key") and proj.get("source_deleted") is True,
          f"{code} {str(proj)[:300]}")
    check("e2e-on-source-file-deleted",
          bool(src_path_on) and not src_path_on.exists(), str(src_path_on))
    # Re-render now fails honestly (no source) — the endpoint accepts
    # the job (202) and the job itself fails with the honest error.
    code, rn = req_json("POST", f"/api/projects/{pid_on}/render", body={}, email=email_on)
    check("e2e-on-rerender-after-delete-accepted", code == 202, f"{code} {rn}")
    st = wait_job(rn["job"]["id"], email=email_on, want="done", timeout=120)
    check("e2e-on-rerender-after-delete-fails-honestly",
          st.get("status") == "failed" and "no stored source" in str(st.get("error", "")).lower(),
          f"{st}")

    # 7b. Setting OFF (default): source kept after a successful render.
    reset_limits()
    email_off = "plans35-del-off@test.com"
    code, up = upload_file(VIDEO, email_off, plan="starter")
    check("e2e-off-upload-202", code == 202, f"{code} {str(up)[:200]}")
    pid_off = (up.get("project") or {}).get("id")
    src_key_off = (up.get("project") or {}).get("storage_key")
    src_path_off = tmp / "uploads" / src_key_off if src_key_off else None
    wait_project_ready(pid_off, email=email_off)
    analyze_and_select(pid_off, [{"start": 3, "end": 13, "title": "Keep-source test"}],
                       email=email_off)
    render(pid_off, email=email_off)
    check("e2e-off-source-kept",
          bool(src_path_off and src_path_off.exists()), str(src_path_off))
    code, proj = req_json("GET", f"/api/projects/{pid_off}", email=email_off)
    check("e2e-off-source-key-kept",
          code == 200 and bool(proj.get("storage_key")) and not proj.get("source_deleted"),
          f"{code} {str(proj)[:200]}")

    # 7c. Setting ON but the render FAILS: source is never deleted.
    reset_limits()
    email_fail = "plans35-del-fail@test.com"
    code, body = req_json("PUT", "/api/me/settings",
                          body={"delete_source_after_render": True}, email=email_fail)
    check("e2e-fail-setting-saved",
          code == 200 and body.get("delete_source_after_render") is True, f"{code} {body}")
    code, up = upload_file(VIDEO, email_fail, plan="starter")
    check("e2e-fail-upload-202", code == 202, f"{code} {str(up)[:200]}")
    pid_fail = (up.get("project") or {}).get("id")
    src_key_fail = (up.get("project") or {}).get("storage_key")
    src_path_fail = tmp / "uploads" / src_key_fail if src_key_fail else None
    wait_project_ready(pid_fail, email=email_fail)
    analyze_and_select(pid_fail, [{"start": 3, "end": 13, "title": "Fail test"}],
                       email=email_fail)
    # Corrupt the stored source after analysis: ffmpeg will fail.
    if src_path_fail and src_path_fail.exists():
        src_path_fail.write_bytes(b"this is not a video file at all")
    code, rn = req_json("POST", f"/api/projects/{pid_fail}/render",
                        body={}, email=email_fail)
    check("e2e-fail-render-accepted", code == 202, f"{code} {rn}")
    st = wait_job(rn["job"]["id"], email=email_fail, want="done", timeout=420)
    check("e2e-fail-render-failed",
          st.get("status") == "failed", f"{st}")
    check("e2e-fail-source-still-on-disk",
          bool(src_path_fail and src_path_fail.exists()), str(src_path_fail))
    code, proj = req_json("GET", f"/api/projects/{pid_fail}", email=email_fail)
    check("e2e-fail-source-key-kept",
          code == 200 and bool(proj.get("storage_key")) and not proj.get("source_deleted"),
          f"{code} {str(proj)[:200]}")

    return _finish()


if __name__ == "__main__":
    sys.exit(main())
