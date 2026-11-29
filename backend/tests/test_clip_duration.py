"""Clip-duration selector (max 180s) + best-accuracy recommendation tests.

Stdlib only; starts its own uvicorn on port 8153 with
ADMIN_TOKEN=<redacted> and Supabase blanked:
  python tests/test_clip_duration.py
Exits 0 only when every check passes. Prints a line per check.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PORT = 8153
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
USER = "test@shortsage.dev"

passed = 0
failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        print(f"FAIL {name}" + (f" — {extra}" if extra else ""))


def req(method, path, body=None, headers=None, identity=True):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if identity and not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", USER)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def req_json(method, path, body=None, headers=None, identity=True):
    code, raw = req(method, path, body, headers, identity=identity)
    try:
        return code, json.loads(raw or b"{}")
    except Exception:
        return code, {}


def upload_file(path, plan="creator", email="duration@test.com"):
    import http.client
    import mimetypes
    import uuid

    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\n{plan}\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=180)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": email})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status=None, timeout=300):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, last = req_json("GET", f"/api/jobs/{job_id}/progress")
        if code == 200 and (want_status is None or last.get("status") == want_status):
            return last
        if code == 200 and last.get("status") == "failed":
            return last
        time.sleep(2)
    return last


def start_render(project_id, body=None):
    """POST /render, retrying while the app honestly 429s CONCURRENT —
    another heavy job for this user (analysis or an earlier render)
    is still draining on a loaded VM. The guard is per-user
    (usage_limits.py), so a retry a few seconds later is the correct
    client behaviour; any other status is returned as-is so the
    caller's check still sees the real answer."""
    last = (0, {})
    # Gentle on purpose: 18 tries x 10 s. A tight loop burns the
    # render rate limit (60/hour/user) and turns a transient
    # CONCURRENT into a 55-minute rate-limit block — that is what
    # the first version of this helper did to test_clip_duration.
    for _ in range(18):
        code, rn = req_json("POST", f"/api/projects/{project_id}/render",
                            body=body or {})
        last = (code, rn)
        if code == 202:
            return code, rn
        detail = rn.get("detail") if isinstance(rn, dict) else None
        if code == 429 and isinstance(detail, dict) and detail.get("code") == "CONCURRENT":
            time.sleep(10)
            continue
        return code, rn
    return last

def wait_project_ready(project_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req_json("GET", f"/api/projects/{project_id}")
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def main():
    from app import ai_providers as ai_mod
    from app import clip_duration as cd_mod
    from app import clips_editor as editor_mod

    print("== unit: duration validation ==")
    for good in (15, 30, 60, 90, 120, 180):
        check(f"validate-allowed-{good}", cd_mod.validate_max_clip_sec(good) == good)
    for bad in (45, 0, 200, -30, "60", None, 60.5, True):
        try:
            cd_mod.validate_max_clip_sec(bad)
            check(f"validate-rejects-{bad!r}", False, "accepted")
        except ValueError:
            check(f"validate-rejects-{bad!r}", True)
    check("effective-default", cd_mod.effective_max_clip_sec(None, None) == 60)
    check("effective-project-wins",
          cd_mod.effective_max_clip_sec({"max_clip_sec": 120}, {"max_clip_sec": 90}) == 120)
    check("effective-analysis-fallback",
          cd_mod.effective_max_clip_sec({}, {"max_clip_sec": 90}) == 90)
    check("effective-invalid-falls-through",
          cd_mod.effective_max_clip_sec({"max_clip_sec": 45}, {"max_clip_sec": 120}) == 120)

    print("== unit: validate_highlights clamps to the chosen max ==")
    v = ai_mod.validate_highlights(
        [{"start": 0, "end": 150, "title": "long one"}], 300.0, 5, 60.0)
    check("validate-clamps-60", len(v) == 1 and v[0]["end"] == 60.0
          and v[0]["title"] == "long one" and v[0].get("clamped") is True, json.dumps(v))
    v = ai_mod.validate_highlights(
        [{"start": 0, "end": 60, "title": "exact"}], 300.0, 5, 60.0)
    check("validate-keeps-at-max", len(v) == 1 and v[0]["end"] == 60.0
          and not v[0].get("clamped"), json.dumps(v))
    v = ai_mod.validate_highlights(
        [{"start": 0, "end": 150, "title": "long one"}], 300.0, 5)
    check("validate-default-still-120", len(v) == 1 and v[0]["end"] == 120.0, json.dumps(v))
    v = ai_mod.validate_highlights(
        [{"start": 10, "end": 190, "title": "long one"}], 300.0, 5, 180.0)
    check("validate-clamps-180", len(v) == 1 and v[0]["end"] == 190.0, json.dumps(v))

    print("== unit: AI prompt carries the chosen max ==")
    prompt = ai_mod._HIGHLIGHT_PROMPT.format(duration=300, max_clips=5, max_clip=30, transcript="x")
    check("prompt-max-30", "15 to 30 seconds" in prompt, prompt[:200])
    prompt = ai_mod._HIGHLIGHT_PROMPT.format(duration=300, max_clips=5, max_clip=180, transcript="x")
    check("prompt-max-180", "15 to 180 seconds" in prompt, prompt[:200])

    print("== unit: local picker respects the max ==")
    segs12 = [{"start": float(i * 12), "end": float(i * 12 + 11),
               "text": "The secret is simple, never start boring, always open strong!"} for i in range(8)]
    picks = ai_mod.local_highlights(segs12, 100.0, 5, 30.0)
    check("local-max-30", bool(picks) and all(p["end"] - p["start"] <= 30.0 for p in picks),
          json.dumps(picks)[:300])
    segs48 = [{"start": float(i * 50), "end": float(i * 50 + 48),
               "text": " ".join(["word"] * 120)} for i in range(6)]
    picks = ai_mod.local_highlights(segs48, 300.0, 5, 180.0)
    check("local-max-180", bool(picks) and all(p["end"] - p["start"] <= 180.0 for p in picks)
          and any(p["end"] - p["start"] > 60.0 for p in picks), json.dumps(picks)[:300])

    print("== unit: recommendation changes with transcript shape ==")
    punchy = [{"start": float(i * 5), "end": float(i * 5 + 4),
               "text": "The secret? Never do this! Stop now, watch this trick, it works every time!"}
              for i in range(12)]
    rec, reason = cd_mod.recommend_max_clip_sec(punchy, 300.0)
    check("recommend-punchy-30", rec == 30, f"{rec} {reason}")
    check("recommend-punchy-reason", bool(reason) and "4s" in reason, reason)
    rec, reason = cd_mod.recommend_max_clip_sec(segs48, 300.0)
    check("recommend-monologue-180", rec == 180, f"{rec} {reason}")
    medium = [{"start": float(i * 13), "end": float(i * 13 + 12),
               "text": " ".join(["Welcome back everyone today I will show you how to turn a long video into short viral clips easily and quickly"] * 2)}
              for i in range(6)]
    rec, reason = cd_mod.recommend_max_clip_sec(medium, 300.0)
    check("recommend-medium-60", rec == 60, f"{rec} {reason}")
    rec, reason = cd_mod.recommend_max_clip_sec([], 300.0)
    check("recommend-empty-60", rec == 60 and bool(reason), reason)
    check("recommend-in-allowed", rec in cd_mod.ALLOWED_CLIP_DURATIONS)

    print("== unit: trim cap is 180 ==")
    try:
        editor_mod.validate_trim(0, 200, 300)
        check("trim-cap-180-rejects-200", False, "accepted a 200s trim")
    except ValueError as e:
        check("trim-cap-180-rejects-200", "180" in str(e), str(e))
    try:
        editor_mod.validate_trim(0, 150, 300)
        check("trim-cap-180-allows-150", True)
    except ValueError as e:
        check("trim-cap-180-allows-150", False, str(e))
    check("trim-max-const", editor_mod.MAX_CLIP_SEC == 180.0, str(editor_mod.MAX_CLIP_SEC))

    print("== api: fresh server on :8153 ==")
    admin_tmpdir = tempfile.mkdtemp(prefix="clipdur_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            try:
                code, _ = req_json("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        check("admin-login-cookie", admin_login())
        code, _ = req_json("POST", "/api/admin/rate-limits/reset",
                           body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))
        # WEEKLY-ONLY (2026-11-23): the monthly credits grant is
        # disabled by design — POST /api/admin/credits/grant is a 422
        # telling the admin to grant Extra minutes via
        # POST /api/admin/users/{id}/grant-minutes instead (same
        # pattern as test_phase4). Grant the shared user Extra
        # minutes so the analyze below has headroom even if the
        # weekly allowance ran dry across suites.
        code, body = req_json("POST", "/api/admin/credits/grant",
                           body={"email": USER, "minutes": 0, "clips": 100,
                                 "reason": "test suite top-up"},
                           headers=ADMIN)
        check("api-credits-topup-weekly-disabled", code == 422
              and "weekly-only" in str(body.get("detail", "")), f"{code} {body}")
        code, _ = req_json("POST", f"/api/admin/users/{USER}/grant-minutes",
                           body={"minutes": 60, "source": "promo", "expiry_days": 90,
                                 "reason": "test suite top-up"},
                           headers=ADMIN)
        check("api-grant-minutes-topup", code == 200, str(code))
        code, body = req_json("POST", f"/api/admin/users/{USER}/plan",
                              body={"plan_slug": "creator", "billing": "monthly"},
                              headers=ADMIN)
        check("api-set-creator-plan", code == 200, f"{code} {body}")

        # Duration endpoint guards (no project needed for the 401).
        code, _ = req_json("PATCH", "/api/projects/nope/clip-duration",
                           body={"max_clip_sec": 60}, identity=False)
        check("api-duration-no-identity-401", code == 401, str(code))
        code, body = req_json("PATCH", "/api/projects/nope/clip-duration",
                              body={"max_clip_sec": 60})
        check("api-duration-unknown-404", code == 404, f"{code} {body}")

        # A ~120s video: loop the 15s test clip 8x so a saved clip
        # can genuinely exceed a lowered max (a 15s video cannot).
        # Upload as USER (test@shortsage.dev), the same identity
        # every other call in this suite uses: render enforces
        # project ownership (_check_clip_owner — a signed-in user
        # renders only their own projects), so uploading as a
        # different user (the old duration@test.com default) 403s
        # at render time.
        looped = "/tmp/duration_loop.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-stream_loop", "7",
                        "-i", "tests/media/test_en.mp4", "-c", "copy", looped],
                       check=True, timeout=60)
        code, up = upload_file(looped, plan="creator", email=USER)
        check("api-upload-202", code == 202, f"{code} {up}")
        pid = up["project"]["id"]
        wait_project_ready(pid)

        for bad in (45, 0, 200):
            code, body = req_json("PATCH", f"/api/projects/{pid}/clip-duration",
                                  body={"max_clip_sec": bad})
            check(f"api-duration-bad-{bad}-422", code == 422, f"{code} {body}")
        code, body = req_json("PATCH", f"/api/projects/{pid}/clip-duration",
                              body={"max_clip_sec": 90})
        check("api-duration-set-90", code == 200 and body.get("max_clip_sec") == 90,
              f"{code} {body}")

        # Analyse at 90s: the record carries the max + recommendation.
        # Standard quality + forced English on purpose: the shared test
        # user defaults to Pro on a paid plan, and a Pro job pauses as
        # waiting_for_pro on this keyless test server (non-terminal).
        code, an = req_json("POST", f"/api/projects/{pid}/analyze",
                            body={"transcription_quality": "standard", "language": "en"})
        check("api-analyze-202", code == 202, f"{code} {an}")
        # Transcribing this 120s loop takes >300s on this 1.5-CPU VM
        # even alone (the first 300s wait expired mid-transcription
        # in the alone run; the same job finished during the second
        # wait) — the app-side transcribe timeout is 480s for this
        # length, so wait up to 600s. wait_job returns early on
        # "failed", so a genuinely failed job does not hang here.
        st = wait_job(an["job"]["id"], want_status="done", timeout=600)
        check("api-analyze-done", st.get("status") == "done", json.dumps(st)[:300])
        code, analysis = req_json("GET", f"/api/projects/{pid}/analysis")
        check("api-analysis-max-90", code == 200 and analysis.get("max_clip_sec") == 90,
              f"{code} {json.dumps(analysis)[:200]}")
        check("api-analysis-recommendation",
              analysis.get("recommended_max_clip_sec") in cd_mod.ALLOWED_CLIP_DURATIONS
              and isinstance(analysis.get("recommended_reason"), str)
              and len(analysis.get("recommended_reason") or "") > 10,
              json.dumps({k: analysis.get(k) for k in ("recommended_max_clip_sec", "recommended_reason")}))
        check("api-highlights-within-90",
              all(float(h["end"]) - float(h["start"]) <= 90.0 for h in analysis.get("highlights", [])),
              json.dumps(analysis.get("highlights", []))[:300])

        # Re-analyse at 30s: highlights are re-picked within the new max.
        code, _ = req_json("PATCH", f"/api/projects/{pid}/clip-duration",
                           body={"max_clip_sec": 30})
        check("api-duration-set-30", code == 200, str(code))
        code, an = req_json("POST", f"/api/projects/{pid}/analyze",
                            body={"transcription_quality": "standard", "language": "en"})
        check("api-reanalyze-202", code == 202, f"{code} {an}")
        st = wait_job(an["job"]["id"], want_status="done", timeout=600)
        check("api-reanalyze-done", st.get("status") == "done", json.dumps(st)[:300])
        code, analysis = req_json("GET", f"/api/projects/{pid}/analysis")
        check("api-reanalysis-max-30", code == 200 and analysis.get("max_clip_sec") == 30,
              f"{code} {json.dumps(analysis)[:200]}")
        check("api-highlights-within-30",
              all(float(h["end"]) - float(h["start"]) <= 30.0 for h in analysis.get("highlights", [])),
              json.dumps(analysis.get("highlights", []))[:300])

        # Render refuses a saved clip longer than the current max.
        code, _ = req_json("PATCH", f"/api/projects/{pid}/clip-duration",
                           body={"max_clip_sec": 120})
        check("api-duration-set-120", code == 200, str(code))
        code, body = req_json("PATCH", f"/api/projects/{pid}/highlights",
                              body={"selected": [{"start": 0, "end": 100, "title": "Long one"}]})
        check("api-save-long-clip-120", code == 200
              and len(body.get("selected", [])) == 1
              and float(body["selected"][0]["end"]) - float(body["selected"][0]["start"]) == 100.0,
              f"{code} {body}")
        code, _ = req_json("PATCH", f"/api/projects/{pid}/clip-duration",
                           body={"max_clip_sec": 30})
        check("api-duration-lowered-30", code == 200, str(code))
        code, body = start_render(pid, {})
        check("api-render-over-max-422", code == 422 and "30s" in json.dumps(body),
              f"{code} {body}")
        code, _ = req_json("PATCH", f"/api/projects/{pid}/clip-duration",
                           body={"max_clip_sec": 120})
        code, rn = start_render(pid, {})
        check("api-render-at-max-202", code == 202, f"{code} {rn}")
        st = wait_job(rn["job"]["id"], want_status="done") if code == 202 else {}
        check("api-render-done", st.get("status") == "done", json.dumps(st)[:300])
        code, clips_body = req_json("GET", f"/api/projects/{pid}/clips")
        clips = clips_body.get("clips", [])
        check("api-one-clip-rendered", code == 200 and len(clips) == 1
              and abs(float(clips[0].get("duration_sec") or 0) - 100.0) < 1.0,
              json.dumps(clips_body)[:300])
        if clips:
            probe = ffprobe(f"data/clips/{pid}/{clips[0]['id']}.mp4")
            streams = {s.get("codec_type"): s for s in probe.get("streams", [])}
            check("api-clip-dims-true-size",
                  streams.get("video", {}).get("width") == 360
                  and streams.get("video", {}).get("height") == 640,
                  json.dumps(probe)[:300])
            # Trim still works under the new 180s cap.
            code, body = req_json("POST", f"/api/clips/{clips[0]['id']}/trim",
                                  body={"start": 10, "end": 40})
            check("api-trim-under-180-202", code == 202, f"{code} {body}")
        # Back to free Starter so the shared user is left clean.
        code, _ = req_json("POST", f"/api/admin/users/{USER}/cancel",
                           headers=ADMIN)
        check("api-cancel-to-starter", code == 200, str(code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        try:
            os.unlink("/tmp/duration_loop.mp4")
        except OSError:
            pass

    print(f"\n== clip-duration: {passed} passed, {failed} failed ==")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
