"""Benchmark + timing report for the ShortSage processing worker.

Run:  .venv/bin/python backend/tests/test_benchmark.py
Checks (stdlib only, own uvicorn on :8147, ADMIN_TOKEN=test123,
Supabase blanked, ALL data dirs temp — live backend/data/ is never
touched):
- Unit: stage recording (seconds + meta, unknown stage rejected),
  finish_job totals + server_seconds_per_video_minute, aggregate
  groups by project (video minutes counted once) and by
  transcription model, settings validation, capacity + cost maths,
  plan price-per-minute + green/red comparison.
- Live: upload -> analyse -> render a real short video through the
  real pipeline; every job's timing record has every stage it ran,
  with totals and CPU/RAM; a failed upload job is recorded too
  (status failed, ffprobe stage present); the Cost test API shows
  the same numbers (recomputed independently in the test); settings
  PATCH works and bad values are 422s; admin-only (401 without the
  cookie); unknown job id 404.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

PORT = 8147
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "Admin9!xQ47z"
USER = "benchmark@test.com"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_CONTACT_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_OFFERS_DATA_DIR",
    "SHORTSAGE_PAGES_DATA_DIR", "SHORTSAGE_PAYMENTS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RAZORPAY_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR", "SHORTSAGE_TURNSTILE_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USER_WATERMARK_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
]

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def _admin_credential_json():
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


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


def req(method, path, body=None, headers=None):
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", USER)
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def req_file(path, fields, filename, filepath, headers=None):
    import uuid as _uuid
    boundary = "----" + _uuid.uuid4().hex
    h = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", USER)
    body = b""
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    with open(filepath, "rb") as f:
        content = f.read()
    body += (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: video/mp4\r\n\r\n".encode() + content + f"\r\n--{boundary}--\r\n".encode()
    )
    r = urllib.request.Request(BASE + path, data=body, method="POST", headers=h)
    try:
        with urllib.request.urlopen(r, timeout=300) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def req_bytes(path, fields, filename, content, headers=None):
    import uuid as _uuid
    boundary = "----" + _uuid.uuid4().hex
    h = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", USER)
    body = b""
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    body += (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: video/mp4\r\n\r\n".encode() + content + f"\r\n--{boundary}--\r\n".encode()
    )
    r = urllib.request.Request(BASE + path, data=body, method="POST", headers=h)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def wait_job(job_id, want="done", timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/jobs/{job_id}/progress")
        job = body.get("job") or body
        if job.get("status") == want:
            return job
        if job.get("status") == "failed":
            return job
        time.sleep(2)
    return {}


def wait_project_ready(pid, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}")
        if body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


def main():
    global passed, failed
    from app import job_timings as jt
    from app import plans as plans_mod

    print("== unit: stage recording ==")
    unit_dir = tempfile.mkdtemp(prefix="bm_unit_")
    jt.DATA_DIR = jt.Path(unit_dir)
    jt.STORE_PATH = jt.DATA_DIR / "job_timings.json"
    with jt.stage_timer("job-1", "transcription") as t:
        time.sleep(0.02)
        t.set_meta(model="tiny", language="en")
    jt.record_stage("job-1", "audio_extraction", 0.4)
    jt.record_stage("job-1", "ai_highlight_selection", 0.3,
                    meta={"source": "local", "highlights": 3})
    jt.set_job_meta("job-1", transcription_model="tiny", language="en",
                    kind="analyze", project_id="proj-1")
    rec = jt.get_timing("job-1")
    stages = {s["stage"]: s for s in rec["stages"]}
    check("unit-stage-transcription",
          "transcription" in stages and stages["transcription"]["model"] == "tiny"
          and stages["transcription"]["language"] == "en"
          and stages["transcription"]["seconds"] >= 0.02,
          json.dumps(rec)[:400])
    check("unit-stage-meta",
          stages["ai_highlight_selection"]["source"] == "local"
          and stages["ai_highlight_selection"]["highlights"] == 3,
          json.dumps(stages))
    try:
        jt.record_stage("job-1", "bogus_stage", 1.0)
        check("unit-stage-unknown-rejected", False, "no error raised")
    except ValueError:
        check("unit-stage-unknown-rejected", True)

    print("== unit: finish_job totals ==")
    import app.progress as progress_mod
    progress_mod.JOBS["job-1"] = {"status": "done", "duration_sec": 600}
    finished = jt.finish_job("job-1")
    check("unit-finish-totals",
          finished["status"] == "done" and finished["video_minutes"] == 10.0
          and abs(finished["total_server_seconds"]
                  - (stages["transcription"]["seconds"] + 0.4 + 0.3)) < 0.01
          and abs(finished["server_seconds_per_video_minute"]
                  - finished["total_server_seconds"] / 10.0) < 0.001,
          json.dumps(finished)[:400])
    check("unit-finish-cpu-rss",
          finished["cpu_seconds"] is not None and finished["peak_rss_mb"] is not None,
          json.dumps(finished)[:300])

    print("== unit: aggregate groups by project ==")
    jt.record_stage("job-2", "clip_render", 2.0,
                    meta={"clip_id": "c1", "resolution": "360x640", "clip_length_sec": 30.0})
    jt.record_stage("job-2", "validation", 0.1)
    jt.record_stage("job-2", "upload", 0.05)
    jt.set_job_meta("job-2", kind="render", project_id="proj-1")
    progress_mod.JOBS["job-2"] = {"status": "done", "duration_sec": 600}
    jt.finish_job("job-2")
    agg = jt.aggregate()
    # One project (proj-1), 10 video minutes counted ONCE, total =
    # analyze 0.72ish + render 2.15 = ~2.87 server seconds.
    check("unit-aggregate-project-grouping",
          agg["projects_measured"] == 1 and agg["jobs_measured"] == 2
          and agg["video_minutes_measured"] == 10.0
          and abs(agg["avg_server_seconds_per_video_minute"]
                  - (finished["total_server_seconds"] + 2.15) / 10.0) < 0.01,
          json.dumps(agg))
    check("unit-aggregate-by-model",
          len(agg["by_model"]) == 1 and agg["by_model"][0]["model"] == "tiny"
          and agg["by_model"][0]["video_minutes"] == 10.0,
          json.dumps(agg["by_model"]))
    check("unit-aggregate-cpu-rss",
          agg["avg_cpu_percent"] is not None and agg["avg_peak_rss_mb"] is not None,
          json.dumps(agg))

    print("== unit: settings validation ==")
    check("unit-settings-defaults",
          jt.get_settings()["usable_percent"] == 50
          and jt.get_settings()["cost_currency"] == "INR",
          json.dumps(jt.get_settings()))
    for bad, name in (({"usable_percent": 0}, "usable-0"),
                      ({"usable_percent": 101}, "usable-101"),
                      ({"monthly_server_cost": -5}, "cost-negative"),
                      ({"cost_currency": "EUR"}, "currency-eur"),
                      ({"server_cores": -1}, "cores-negative"),
                      ({"unknown_key": 1}, "unknown-key")):
        try:
            jt.set_settings(bad)
            check(f"unit-settings-bad-{name}", False, "no error raised")
        except ValueError:
            check(f"unit-settings-bad-{name}", True)
    saved = jt.set_settings({"monthly_server_cost": 1000, "monthly_ai_cost": 500,
                             "server_cores": 4, "usable_percent": 50,
                             "cost_currency": "INR"})
    check("unit-settings-save",
          saved["monthly_server_cost"] == 1000 and saved["server_cores"] == 4,
          json.dumps(saved))

    print("== unit: capacity + cost maths ==")
    summary = jt.cost_summary()
    # cores 4 x 30d x 50% = 5,184,000 server-seconds; avg ~0.287 s/min
    expected_capacity = round(4 * 30 * 24 * 3600 * 0.5 / agg["avg_server_seconds_per_video_minute"], 1)
    check("unit-cost-capacity",
          summary["monthly_server_seconds"] == 5184000.0
          and summary["monthly_capacity_video_minutes"] == expected_capacity,
          json.dumps({k: summary[k] for k in ("monthly_server_seconds", "monthly_capacity_video_minutes")}))
    expected_cost = round(1500 / expected_capacity, 4)
    check("unit-cost-per-minute",
          summary["monthly_total_cost"] == 1500
          and summary["cost_per_processing_minute"] == expected_cost,
          json.dumps({k: summary[k] for k in ("monthly_total_cost", "cost_per_processing_minute")}))
    creator = next(p for p in summary["plans"] if p["slug"] == "creator")
    # Creator: 79900 paise/mo, weekly 90 -> monthly 390 min -> 2.0487/min
    check("unit-plan-price-per-minute",
          creator["price_per_minute"] == 2.0487
          and creator["threshold"] == round(2.0487 / 3, 4),
          json.dumps(creator))
    check("unit-plan-comparison-green",
          creator["status"] == "green", json.dumps(creator))
    free = next(p for p in summary["plans"] if p["slug"] == "starter")
    check("unit-plan-free-not-red",
          free["status"] == "free" and free["price_per_minute"] == 0.0,
          json.dumps(free))
    # A huge cost must flip the comparison to red (₹100M/month over
    # this capacity is ~₹5.5/min, well over Creator's ₹0.68 third).
    jt.set_settings({"monthly_server_cost": 100_000_000, "monthly_ai_cost": 0})
    red_summary = jt.cost_summary()
    creator_red = next(p for p in red_summary["plans"] if p["slug"] == "creator")
    check("unit-plan-comparison-red",
          creator_red["status"] == "red", json.dumps(creator_red))
    jt.set_settings({"monthly_server_cost": 1000, "monthly_ai_cost": 500})
    check("unit-plan-price-usd",
          jt.plan_price_per_minute(plans_mod.get_plan("creator"), "USD") == 0.0308,
          str(jt.plan_price_per_minute(plans_mod.get_plan("creator"), "USD")))
    check("unit-plan-price-business-none",
          jt.plan_price_per_minute(plans_mod.get_plan("enterprise"), "INR") is None)

    print("== api: fresh server on :8147 ==")
    tmpdir2 = tempfile.mkdtemp(prefix="bm_api_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = tmpdir2
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmpdir2, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = tmpdir2
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [os.path.join(BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            code, _ = req("GET", "/api/health")
            if code == 200:
                break
            time.sleep(1)
        check("api-health", code == 200, f"code={code}")
        check("admin-login-cookie", admin_login())

        # No jobs yet: the summary must say so, not invent numbers.
        code, empty = req("GET", "/api/admin/cost-test", headers=ADMIN)
        check("api-cost-test-empty",
              code == 200 and empty.get("avg_server_seconds_per_video_minute") is None
              and empty.get("monthly_capacity_video_minutes") is None
              and empty.get("cost_per_processing_minute") is None
              and empty.get("jobs_measured") == 0,
              f"{code} {json.dumps(empty)[:300]}")
        code, unauth = req("GET", "/api/admin/cost-test")
        check("api-cost-test-requires-admin", code == 401, f"{code} {json.dumps(unauth)[:200]}")
        code, notfound = req("GET", "/api/admin/job-timings/nope123", headers=ADMIN)
        check("api-job-timing-404", code == 404, f"{code} {json.dumps(notfound)[:200]}")
        code, bad = req("PATCH", "/api/admin/cost-test/settings",
                        body={"usable_percent": 0}, headers=ADMIN)
        check("api-settings-bad-422", code == 422, f"{code} {json.dumps(bad)[:200]}")

        # --- Live: upload -> analyse -> render one real short video. ---
        code, up = req_file("/api/upload", {"plan_slug": "creator"}, "test_en.mp4",
                            "tests/media/test_en.mp4")
        check("api-upload-202", code in (200, 202), f"{code} {json.dumps(up)[:200]}")
        pid = (up.get("project") or {}).get("id") or ""
        upload_job_id = (up.get("job") or {}).get("id", "")
        check("api-project-ready", wait_project_ready(pid), pid)
        code, an = req("POST", f"/api/projects/{pid}/analyze", body={})
        check("api-analyze-202", code in (200, 202), f"{code} {json.dumps(an)[:200]}")
        analyze_job_id = (an.get("job") or {}).get("id", "")
        job = wait_job(analyze_job_id, want="done", timeout=420) if analyze_job_id else {}
        check("api-analyze-done", job.get("status") == "done", json.dumps(job)[:200])
        code, body = req("POST", f"/api/projects/{pid}/render", body={})
        check("api-render-202", code in (200, 202), f"{code} {json.dumps(body)[:200]}")
        render_job_id = (body.get("job") or {}).get("id", "")
        job = wait_job(render_job_id, want="done", timeout=420) if render_job_id else {}
        check("api-render-done", job.get("status") == "done", json.dumps(job)[:200])

        # --- Every job has a timing record with every stage it ran. ---
        def timing_for(job_id):
            code, rec = req("GET", f"/api/admin/job-timings/{job_id}", headers=ADMIN)
            return code, rec

        code, up_rec = timing_for(upload_job_id)
        up_stages = {s["stage"] for s in (up_rec.get("stages") or [])}
        check("api-timing-upload-stages",
              code == 200 and {"download_upload", "ffprobe", "validation"} <= up_stages
              and up_rec.get("status") == "done"
              and up_rec.get("video_minutes") is not None
              and up_rec.get("total_server_seconds") is not None
              and up_rec.get("server_seconds_per_video_minute") is not None,
              f"{code} {json.dumps(up_rec)[:500]}")
        code, an_rec = timing_for(analyze_job_id)
        an_stages = {s["stage"]: s for s in (an_rec.get("stages") or [])}
        check("api-timing-analyze-stages",
              code == 200 and {"download_upload", "audio_extraction", "transcription",
                               "ai_highlight_selection"} <= set(an_stages)
              and an_rec.get("status") == "done"
              and an_stages.get("transcription", {}).get("model") == "tiny"
              and an_stages.get("transcription", {}).get("language") in ("en", "te", "hi")
              and an_rec.get("transcription_model") == "tiny",
              f"{code} {json.dumps(an_rec)[:600]}")
        code, re_rec = timing_for(render_job_id)
        re_stages = [s for s in (re_rec.get("stages") or [])]
        renders = [s for s in re_stages if s["stage"] == "clip_render"]
        check("api-timing-render-stages",
              code == 200 and len(renders) >= 1
              and all(r.get("resolution") and r.get("clip_length_sec") for r in renders)
              and any(s["stage"] == "validation" for s in re_stages)
              and any(s["stage"] == "upload" for s in re_stages)
              and re_rec.get("status") == "done",
              f"{code} {json.dumps(re_rec)[:600]}")
        check("api-timing-cpu-rss",
              all((r.get("cpu_seconds") is not None and r.get("peak_rss_mb") is not None)
                  for r in (up_rec, an_rec, re_rec)),
              json.dumps([(r.get("cpu_seconds"), r.get("peak_rss_mb"))
                          for r in (up_rec, an_rec, re_rec)]))
        # Regression: analyze/render records used to stay anonymous
        # (kind/project/user/video all null) because only the upload
        # job set them — finish_job now fills them from the live job.
        check("api-timing-records-have-meta",
              all(r.get("kind") in ("upload", "analyze", "render")
                  and r.get("project_id") == pid
                  and r.get("user_email") == USER
                  and r.get("video_name")
                  for r in (up_rec, an_rec, re_rec)),
              json.dumps([(r.get("kind"), r.get("project_id"), r.get("user_email"),
                           r.get("video_name")) for r in (up_rec, an_rec, re_rec)]))

        # --- Failed jobs are included. ---
        code, bad_up = req_bytes("/api/upload", {"plan_slug": "creator"}, "bad.mp4",
                                 b"this is not a video at all, just garbage bytes")
        check("api-bad-upload-202", code in (200, 202), f"{code} {json.dumps(bad_up)[:200]}")
        bad_job_id = (bad_up.get("job") or {}).get("id", "")
        bad_job = wait_job(bad_job_id, want="failed", timeout=180) if bad_job_id else {}
        check("api-bad-upload-failed", bad_job.get("status") == "failed", json.dumps(bad_job)[:200])
        # The timing record lags the live job status by a hair: the
        # worker marks the job failed in the progress store, then
        # finish_job() writes the timing record (uploads.py finally).
        # A single read here can still see "running" under load, so
        # poll the timing record until it settles on "failed".
        code, bad_rec = 0, {}
        for _ in range(30):
            code, bad_rec = timing_for(bad_job_id)
            if bad_rec.get("status") == "failed":
                break
            time.sleep(1)
        bad_stages = {s["stage"] for s in (bad_rec.get("stages") or [])}
        check("api-timing-failed-job-included",
              code == 200 and bad_rec.get("status") == "failed"
              and "ffprobe" in bad_stages
              and bad_rec.get("total_server_seconds") is not None,
              f"{code} {json.dumps(bad_rec)[:400]}")

        # --- The Cost test API shows the same numbers. ---
        code, summary = req("GET", "/api/admin/cost-test", headers=ADMIN)
        check("api-cost-test-has-jobs",
              code == 200 and summary.get("jobs_measured", 0) >= 3
              and summary.get("projects_measured", 0) >= 1
              and summary.get("avg_server_seconds_per_video_minute") is not None
              and any(m.get("model") == "tiny" for m in summary.get("by_model") or []),
              f"{code} {json.dumps(summary)[:500]}")
        # Recompute the overall average independently from the listed
        # jobs (grouped by project, video minutes counted once) and
        # compare with the summary's number.
        code, jobs_body = req("GET", "/api/admin/cost-test/jobs?limit=100", headers=ADMIN)
        jobs = jobs_body.get("jobs") or []
        by_project: dict[str, dict] = {}
        for r in jobs:
            key = r.get("project_id") or r["job_id"]
            bucket = by_project.setdefault(key, {"minutes": None, "seconds": 0.0})
            bucket["seconds"] += float(r.get("total_server_seconds") or 0)
            if r.get("video_minutes"):
                bucket["minutes"] = float(r["video_minutes"])
        tot_s = sum(b["seconds"] for b in by_project.values() if b["minutes"])
        tot_m = sum(b["minutes"] for b in by_project.values() if b["minutes"])
        expected_avg = round(tot_s / tot_m, 3) if tot_m else None
        check("api-cost-test-numbers-correct",
              expected_avg is not None
              and summary.get("avg_server_seconds_per_video_minute") == expected_avg,
              f"expected={expected_avg} got={summary.get('avg_server_seconds_per_video_minute')}")
        # Settings round-trip + cost maths through the API.
        code, saved = req("PATCH", "/api/admin/cost-test/settings",
                          body={"monthly_server_cost": 1200, "monthly_ai_cost": 300,
                                "server_cores": 4, "usable_percent": 50,
                                "cost_currency": "INR"}, headers=ADMIN)
        check("api-settings-patch",
              code == 200 and saved.get("settings", {}).get("monthly_server_cost") == 1200,
              f"{code} {json.dumps(saved)[:300]}")
        code, summary2 = req("GET", "/api/admin/cost-test", headers=ADMIN)
        capacity = summary2.get("monthly_capacity_video_minutes")
        expected_cost2 = round(1500 / capacity, 4) if capacity else None
        creator2 = next((p for p in summary2.get("plans") or [] if p["slug"] == "creator"), {})
        check("api-cost-maths-live",
              code == 200 and summary2.get("monthly_total_cost") == 1500
              and summary2.get("cost_per_processing_minute") == expected_cost2
              and creator2.get("status") in ("green", "red"),
              f"{code} {json.dumps(summary2)[:400]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\nBenchmark tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
