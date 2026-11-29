"""Opus-style features: virality score, face-centred crop, YouTube publish.

Run:  .venv/bin/python backend/tests/test_opus_features.py
Checks (stdlib only, own uvicorn on :8140, ADMIN_TOKEN=test123,
Supabase blanked):
- validate_highlights(): virality score parsed + clamped (150 -> 100,
  -5 -> 0, "abc" -> None, missing -> None), score_reason kept.
- ratios.build_ffmpeg_ratio_filter(): face centre moves the crop
  window (0.2 -> left, 0.5 -> old centre 657, 0.0 -> edge 0,
  1.0 -> far edge), default arg keeps the old behaviour.
- face_track.detect_face_center(): slides video -> no face, centre
  0.5, face_found False; missing file -> graceful fallback (never
  raises); real Episode 11 -> reports what it actually found.
- YouTube endpoints: status not connected, auth-url 501 without a
  client, bad client 422, publish unknown clip 404, publish without
  connection 501 (no real upload — no credentials exist).
- Live: upload test_en.mp4 -> analyse -> every AI highlight carries
  a score 0-100 (real Gemini call through the connected credential).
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

PORT = 8140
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


def req(method, path, body=None, headers=None):
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", "test@shortsage.dev")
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
    h.setdefault("X-User-Email", "test@shortsage.dev")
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


def wait_job(job_id, want="done", timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        # The job endpoint is /api/jobs/{id}/progress — there is NO
        # bare GET /api/jobs/{id} (that 404s and the wait burns its
        # whole timeout). The progress endpoint returns the job dict.
        code, body = req("GET", f"/api/jobs/{job_id}/progress")
        job = body.get("job") or body
        if job.get("status") == want:
            return job
        if job.get("status") == "failed":
            return job
        time.sleep(2)
    return {}


def wait_project_ready(pid, timeout=180, user="test@shortsage.dev"):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}",
                         headers={"X-User-Email": user})
        # GET /api/projects/{id} returns the project dict directly
        # (no "project" wrapper).
        if body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


def main():
    global passed, failed
    print("== unit: virality score ==")
    from app import ai_providers as ai_mod
    from app import face_track as ft_mod
    from app import ratios as ratios_mod

    check("score-clean-150", ai_mod._clean_score(150) == 100)
    check("score-clean-neg", ai_mod._clean_score(-5) == 0)
    check("score-clean-text", ai_mod._clean_score("abc") is None)
    check("score-clean-missing", ai_mod._clean_score(None) is None)
    check("score-clean-87", ai_mod._clean_score(87) == 87)
    cleaned = ai_mod.validate_highlights([
        {"start": 0, "end": 20, "title": "A", "reason": "r", "score": 150, "score_reason": "Hook"},
        {"start": 30, "end": 50, "title": "B", "reason": "r2"},
        {"start": 60, "end": 80, "title": "C", "reason": "r3", "score": "junk"},
    ], 100, 5)
    check("score-validate-clamp", cleaned[0]["score"] == 100 and cleaned[0]["score_reason"] == "Hook",
          json.dumps(cleaned))
    check("score-validate-missing-none", cleaned[1]["score"] is None and cleaned[2]["score"] is None,
          json.dumps(cleaned))

    print("== unit: face-centred crop ==")
    ratio = ratios_mod.get_ratio("9:16")
    f_default = ratios_mod.build_ffmpeg_ratio_filter(ratio, 1920, 1080)
    check("crop-default-centre", "crop=606:1080:657:0" in f_default, f_default)
    f_left = ratios_mod.build_ffmpeg_ratio_filter(ratio, 1920, 1080, center_x=0.2)
    check("crop-face-left", "crop=606:1080:81:0" in f_left, f_left)
    f_edge0 = ratios_mod.build_ffmpeg_ratio_filter(ratio, 1920, 1080, center_x=0.0)
    check("crop-face-edge-0", "crop=606:1080:0:0" in f_edge0, f_edge0)
    f_edge1 = ratios_mod.build_ffmpeg_ratio_filter(ratio, 1920, 1080, center_x=1.0)
    check("crop-face-edge-1", "crop=606:1080:1314:0" in f_edge1, f_edge1)
    f_bad = ratios_mod.build_ffmpeg_ratio_filter(ratio, 1920, 1080, center_x="junk")
    check("crop-face-bad-centre-falls-back", "crop=606:1080:657:0" in f_bad, f_bad)

    print("== unit: face detection ==")
    noface = ft_mod.detect_face_center("tests/media/test_en.mp4", 2, 10)
    check("face-slides-no-face", noface["face_found"] is False and noface["center_x"] == 0.5,
          json.dumps(noface))
    missing = ft_mod.detect_face_center("tests/media/nope.mp4", 0, 10)
    check("face-missing-file-graceful", missing["face_found"] is False and missing["center_x"] == 0.5,
          json.dumps(missing))
    ep11 = ft_mod.detect_face_center("data/demo/hmkr_ep11_480p.mp4", 30, 55)
    print(f"  (Episode 11 animated faces: {ep11})")
    check("face-ep11-reports-honestly",
          isinstance(ep11["center_x"], float) and 0.0 <= ep11["center_x"] <= 1.0
          and ep11["frames_checked"] > 0, json.dumps(ep11))

    print("== api: fresh server on :8140 ==")
    # Isolate YouTube state: the test server must NEVER see the live
    # owner connection (backend/data/youtube_oauth.json). A run on
    # 2026-11-22 uploaded a real PRIVATE video to HMKR FILMS because
    # the suite read the live data dir; the temp dir below makes the
    # "no connection" checks true again and an upload impossible.
    yt_tmpdir = tempfile.mkdtemp(prefix="shortsage_yt_")
    admin_tmpdir = tempfile.mkdtemp(prefix="opus_admin_")
    # Isolate the usage-limits stores (render_log.json, usage_ledger.json):
    # without this the server reads the LIVE backend/data/render_log.json,
    # and the render safety check keys off the caller's identity email —
    # the shared test@shortsage.dev (Starter, 600 render-sec/day) had
    # already used 685.6s today from other suites, so POST /render
    # failed 422 RENDER_TIME_BUDGET and every downstream check
    # (render-done, clip-carries-score/face, yt-publish-501 on an empty
    # clip_id -> 404) cascaded from it. Same pattern as
    # test_tiktok_publish.py.
    usage_tmpdir = tempfile.mkdtemp(prefix="opus_usage_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="",
               SHORTSAGE_YOUTUBE_DATA_DIR=yt_tmpdir,
               SHORTSAGE_USAGE_LIMITS_DATA_DIR=usage_tmpdir,
               SHORTSAGE_TOPUPS_DATA_DIR=usage_tmpdir,
               SHORTSAGE_CREDITS_DATA_DIR=usage_tmpdir)
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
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

        # --- YouTube publishing: honest states, no credentials. ---
        code, st = req("GET", "/api/publish/youtube/status")
        check("api-yt-status-not-connected", code == 200 and st.get("connected") is False
              and st.get("client_configured") is False, json.dumps(st))
        code, body = req("GET", "/api/publish/youtube/auth-url",
                         headers=ADMIN)
        check("api-yt-auth-url-501-no-client", code == 501, f"{code} {body}")
        code, body = req("POST", "/api/admin/publish/youtube/client",
                         body={"client_id": "", "client_secret": "x"},
                         headers=ADMIN)
        check("api-yt-client-bad-422", code == 422, f"{code} {body}")
        code, body = req("GET", "/api/publish/youtube/auth-url")
        check("api-yt-auth-url-401-no-token", code in (401, 403), f"{code} {body}")
        code, body = req("POST", "/api/clips/nope/publish/youtube", body={},
                         headers=ADMIN)
        check("api-yt-publish-unknown-404", code == 404, f"{code} {body}")
        code, body = req("POST", "/api/clips/nope/publish/youtube", body={})
        # No identity and no known clip: the clip lookup runs first, so
        # an unknown clip is 404 either way (nothing about the account
        # leaks). A REAL clip without any connection is 501, not 401 —
        # see api-yt-publish-501-not-connected below.
        check("api-yt-publish-unknown-404-no-token", code == 404, f"{code} {body}")

        # --- Live: virality scores on a real analysis. ---
        code, up = req_file("/api/upload",
                            {"plan_slug": "creator"}, "test_en.mp4", "tests/media/test_en.mp4",
                            headers={"X-User-Email": "opus@test.com"})
        check("api-upload-202", code in (200, 202), f"{code} {up}")
        pid = (up.get("project") or {}).get("id") or ""
        check("api-upload-has-project", bool(pid), json.dumps(up)[:200])
        if pid:
            # Poll as the uploader: project reads are owner-checked,
            # so the default test identity would 403 here.
            check("api-project-ready", wait_project_ready(pid, user="opus@test.com"), pid)
            code, an = req("POST", f"/api/projects/{pid}/analyze", body={},
                           headers={"X-User-Email": "opus@test.com"})
            check("api-analyze-202", code in (200, 202), f"{code} {an}")
            job = wait_job((an.get("job") or {}).get("id", ""), want="done")
            if job.get("status") == "failed" and "Transcription timed out" in (job.get("error") or ""):
                # Contended-VM flake, not an app bug: faster-whisper
                # decode of a 15 s clip exceeded the server's 120 s
                # transcription budget while other suites were running
                # (load >9). The app itself says "please retry", and
                # the failed job's weekly reserve was released, so
                # retry the analyze once.
                code, an2 = req("POST", f"/api/projects/{pid}/analyze", body={},
                                headers={"X-User-Email": "opus@test.com"})
                check("api-analyze-retry-202", code in (200, 202), f"{code} {an2}")
                job = wait_job((an2.get("job") or {}).get("id", ""), want="done")
            check("api-analyze-done", job.get("status") == "done",
                  f"status={job.get('status')} stage={job.get('stage')} "
                  f"error={job.get('error')} message={job.get('message')}")
            code, analysis = req("GET", f"/api/projects/{pid}/analysis",
                                 headers={"X-User-Email": "opus@test.com"})
            highlights = analysis.get("highlights") or []
            scored = [h for h in highlights if isinstance(h.get("score"), int)]
            check("api-highlights-have-scores", len(highlights) > 0 and len(scored) == len(highlights)
                  and all(0 <= h["score"] <= 100 for h in scored), json.dumps(highlights)[:400])
            check("api-highlights-start-order",
                  [h.get("start") for h in highlights] == sorted(h.get("start") for h in highlights),
                  json.dumps(highlights)[:400])
            # Render one clip: the record must carry the score + face fields.
            # Every step here runs as the uploader (opus@test.com): the
            # publish endpoint 403s a foreign clip, so the publish call
            # below must use the same identity that uploaded it.
            code, body = req("POST", f"/api/projects/{pid}/render", body={},
                             headers={"X-User-Email": "opus@test.com"})
            check("api-render-202", code in (200, 202), f"{code} {body}")
            job = wait_job((body.get("job") or {}).get("id", ""), want="done")
            check("api-render-done", job.get("status") == "done", json.dumps(job)[:200])
            code, clips = req("GET", f"/api/projects/{pid}/clips",
                              headers={"X-User-Email": "opus@test.com"})
            first = (clips.get("clips") or [{}])[0]
            check("api-clip-carries-score", isinstance(first.get("score"), int)
                  and 0 <= first["score"] <= 100, json.dumps(first)[:300])
            check("api-clip-carries-face", "face_found" in first and "face_center_x" in first,
                  json.dumps(first)[:300])
            # Publish a real (done) clip without a connection -> honest 501.
            # Same owner as the upload (opus@test.com): the ADMIN cookie
            # alone does not change the X-User-Email identity, and a
            # different caller gets 403 "belongs to another account".
            code, body = req("POST", f"/api/clips/{first.get('id')}/publish/youtube", body={},
                             headers={**ADMIN, "X-User-Email": "opus@test.com"})
            check("api-yt-publish-501-not-connected", code == 501, f"{code} {body}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\nOpus features tests: {passed} passed, {failed} failed")
    if failures:
        print("Failed:", ", ".join(failures))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
