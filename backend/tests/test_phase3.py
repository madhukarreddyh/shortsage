"""Phase 3 tests: audio extraction, local STT, AI highlight
validation, analysis job + API. Stdlib only; starts its own
uvicorn on port 8135 with ADMIN_TOKEN=test123 and Supabase keys
blanked (the local-dev identity fallback). Usage:
  python tests/test_phase3.py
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

# Media paths below are cwd-relative ("tests/media/..."), so run from
# the backend dir no matter where the suite was launched from
# (run_reruns.sh launches from the repo root; run_full_regression.sh
# from backend/). Without this the suite crashes on its first audio
# extraction with "No such file or directory".
os.chdir(os.path.join(os.path.dirname(__file__), ".."))

PORT = 8135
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
    """Log in as the test admin; carry the session cookie in ADMIN.
    Retries: the login bucket is shared via Redis, so a sibling suite
    can 429 a first attempt — wait a little and try again."""
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    for _ in range(4):
        r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                cookie = next((v for k, v in resp.headers.items() if k.lower() == "set-cookie"), "")
                if resp.status == 200 and cookie.startswith("shortsage-admin="):
                    ADMIN["Cookie"] = cookie.split(";", 1)[0]
                    return True
        except urllib.error.HTTPError as e:
            if e.code != 429:
                return False
        except Exception:
            return False
        time.sleep(15)
    return False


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


def req(method, path, body=None, headers=None, raw_headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", "test@shortsage.dev")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def upload_file(path, plan="starter"):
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
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", "/api/upload", body=body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                          "X-User-Email": "phase3@test.com"})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_stage=None, want_status=None, timeout=180):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, last = req("GET", f"/api/jobs/{job_id}/progress")
        if code == 200:
            if want_status and last.get("status") == want_status:
                return last
            if want_stage and last.get("stage") == want_stage and last.get("status") in ("queued", "done"):
                return last
        time.sleep(1)
    return last


def main():
    from app import ai_providers as ai_mod
    from app import audio as audio_mod
    from app import stt as stt_mod

    print("== unit: audio extraction ==")
    wav = audio_mod.extract_audio("tests/media/test_en.mp4")
    check("audio-16k-mono", wav.endswith(".wav") and os.path.getsize(wav) > 1000)
    dur = audio_mod.audio_duration(wav)
    check("audio-duration-15s", 10 < dur < 20, f"dur={dur}")
    os.unlink(wav)
    # A video with no audio track must fail honestly, not silently.
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=320x240:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "tests/media/noaudio.mp4"], check=True)
    try:
        audio_mod.extract_audio("tests/media/noaudio.mp4")
        check("audio-no-track-fails", False, "silent video extracted without error")
    except ValueError as e:
        check("audio-no-track-fails", "no audio" in str(e).lower(), str(e))

    print("== unit: highlight validation ==")
    # Clamp: negative start / past-the-end are pulled inside the video.
    v = ai_mod.validate_highlights(
        [{"start": -5, "end": 30, "title": "a"}], duration_sec=60, max_clips=5)
    check("validate-clamps", len(v) == 1 and v[0]["start"] == 0 and v[0]["end"] == 30, json.dumps(v))
    # Cap: 3 good clips, max 2 -> 2 kept, in start order.
    v = ai_mod.validate_highlights(
        [{"start": 0, "end": 10, "title": "a"}, {"start": 20, "end": 30, "title": "b"},
         {"start": 40, "end": 50, "title": "c"}], duration_sec=60, max_clips=2)
    check("validate-caps", len(v) == 2 and v[1]["title"] == "b", json.dumps(v))
    # Dedupe: two clips sharing >50% of the shorter one -> one kept.
    v = ai_mod.validate_highlights(
        [{"start": 10, "end": 30, "title": "a"}, {"start": 15, "end": 35, "title": "b"}],
        duration_sec=60, max_clips=5)
    check("validate-dedupes-overlap", len(v) == 1 and v[0]["title"] == "a", json.dumps(v))
    # Too short (<3s) and fully out of range are dropped.
    v = ai_mod.validate_highlights(
        [{"start": 10, "end": 11, "title": "short"}, {"start": 100, "end": 101, "title": "past"}],
        duration_sec=60, max_clips=5)
    check("validate-drops-bad", v == [], json.dumps(v))
    check("validate-empty", ai_mod.validate_highlights([], 60, 5) == [])
    check("validate-not-a-list", ai_mod.validate_highlights({"start": 1}, 60, 5) == [])
    check("validate-zero-duration", ai_mod.validate_highlights([{"start": 1, "end": 5}], 0, 5) == [])

    print("== unit: provider (configured via the connected credential) ==")
    check("provider-configured-connector", ai_mod.get_provider().configured() is True)
    try:
        # Fixture needs a real moment: the old "hi / welcome to the
        # show" transcript is intro-only, and gemini-3.5-flash-lite
        # follows the prompt's reject rules strictly (intros rejected;
        # clips must be >=15s) so it legitimately returns [] for it.
        # The product contract is that the FALLBACK CHAIN never
        # returns empty — not that the raw provider always does.
        hl = ai_mod.get_provider().suggest_highlights(
            [{"start": 0, "end": 5, "text": "The largest pizza in the world is six feet long and weighs twenty six pounds."},
             {"start": 5, "end": 12, "text": "We ordered it for a challenge, and Joey Chestnut agreed to eat the whole thing."},
             {"start": 12, "end": 20, "text": "The rule is simple, finish it in one hour or you lose the bet."},
             {"start": 20, "end": 30, "text": "Joey has won hundreds of eating contests, but this one scared even him."},
             {"start": 30, "end": 40, "text": "Halfway through, he slowed down, and the crowd started chanting his name."},
             {"start": 40, "end": 50, "text": "With five minutes left, he picked up the pace and the whole room went wild."},
             {"start": 50, "end": 60, "text": "He finished the last slice with thirty seconds to spare, and everyone cheered."}],
            60, 3)
    except ValueError as e:
        # A Gemini rate-limit (429) is an external flake, not an app
        # bug: record it as a failure and keep going, so one flaky
        # external call cannot abort the whole suite (STT + API below).
        check("provider-suggest-real", False, f"Gemini rate-limited: {e}")
        hl = None
    if hl is not None:
        check("provider-suggest-real", isinstance(hl, list) and len(hl) >= 1
              and all(0 <= h["start"] < h["end"] <= 60 for h in hl), str(hl)[:200])

    print("== unit: STT (English, tiny model) ==")
    wav = audio_mod.extract_audio("tests/media/test_en.mp4")
    r = stt_mod.transcribe(wav)
    os.unlink(wav)
    check("stt-language-en", r["language"] == "en", r["language"])
    text = r["text"].lower()
    check("stt-words", "welcome" in text and "video" in text, r["text"][:120])
    check("stt-segments-timestamped",
          len(r["segments"]) >= 2 and all(s["end"] > s["start"] for s in r["segments"]))
    check("stt-word-timestamps", any(s.get("words") for s in r["segments"]))

    print("== unit: transcription timeout + dedupe guards ==")
    # Scaled timeout (benchmark3 safeguards): load allowance 120 s +
    # video minutes x measured s/min x 1.5, floored at 120 s, capped at
    # 1800 s. small = 60 s/min (median of the benchmark3 PIPELINE runs
    # 30/59/71 — the direct 21 s/min rate killed a healthy decode),
    # tiny = 15 s/min default.
    from app import analysis as analysis_mod
    check("timeout-62s-small-213.0", round(analysis_mod.transcribe_timeout_sec(62, "small"), 2) == 213.0)
    check("timeout-62s-tiny-143.25", round(analysis_mod.transcribe_timeout_sec(62), 2) == 143.25)
    check("timeout-floor-120s", analysis_mod.transcribe_timeout_sec(0) == 120.0)
    check("timeout-cap-1800s", analysis_mod.transcribe_timeout_sec(3600, "small") == 1800.0)
    check("timeout-scales-with-length",
          analysis_mod.transcribe_timeout_sec(584.38, "small") < analysis_mod.transcribe_timeout_sec(584.38, "medium"))
    # A slow decode fails with a timeout ValueError instead of hanging.
    wav2 = audio_mod.extract_audio("tests/media/test_en.mp4")
    orig_decode = stt_mod._transcribe_with_model

    def _slow(model, path, language=None):
        time.sleep(2)
        return {"language": "en", "language_probability": 1.0, "segments": [], "text": ""}

    stt_mod._transcribe_with_model = _slow
    try:
        stt_mod.transcribe(wav2, timeout_sec=0.5)
        check("stt-timeout-raises", False, "no error raised")
    except ValueError as e:
        check("stt-timeout-raises", "timed out" in str(e).lower() and "retry" in str(e).lower(), str(e))
    finally:
        stt_mod._transcribe_with_model = orig_decode
        os.unlink(wav2)

    print("== api: fresh server on :8135 ==")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    admin_tmpdir = tempfile.mkdtemp(prefix="test_phase3_admin_")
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
                code, _ = req("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        check("admin-login-cookie", admin_login())
        # Admin AI settings: configured via the connected credential.
        code, body = req("GET", "/api/admin/ai", headers=ADMIN)
        check("api-ai-status", code == 200 and body.get("configured") is True, f"{code} {body}")
        code, _ = req("GET", "/api/admin/ai")
        check("api-ai-needs-token", code == 401, str(code))
        # Upload the English test video, wait for validation.
        code, up = upload_file("tests/media/test_en.mp4", plan="creator")
        check("api-upload-202", code == 202, f"{code} {up}")
        project_id = up["project"]["id"]
        upload_job = up["job"]["id"]
        st = wait_job(upload_job, want_status="done", timeout=120)
        check("api-upload-validated", st.get("status") == "done", json.dumps(st)[:200])
        # Analysis before ready: unknown project 404, unanalysed 404.
        code, _ = req("GET", "/api/projects/nope/analysis")
        check("api-analysis-unknown-404", code == 404, str(code))
        code, _ = req("GET", f"/api/projects/{project_id}/analysis",
                      headers={"X-User-Email": "phase3@test.com"})
        check("api-analysis-not-yet-404", code == 404, str(code))
        # Trigger analysis, poll to done.
        code, an = req("POST", f"/api/projects/{project_id}/analyze",
                       body={}, headers={"X-User-Email": "phase3@test.com"})
        check("api-analyze-202", code == 202 and an.get("job", {}).get("kind") == "analyze",
              f"{code} {an}")
        job_id = an["job"]["id"]
        # A second analyze while the first is still running reuses the
        # running job instead of starting a second transcription.
        code, an_dup = req("POST", f"/api/projects/{project_id}/analyze",
                           body={}, headers={"X-User-Email": "phase3@test.com"})
        check("api-analyze-dedupe-reuses", code == 202 and an_dup.get("job", {}).get("id") == job_id
              and an_dup.get("reused") is True, f"{code} {an_dup}")
        st = wait_job(job_id, want_status="done", timeout=240)
        check("api-analysis-job-done", st.get("status") == "done", json.dumps(st)[:300])
        # Read the analysis: transcript + honest no-AI status.
        code, analysis = req("GET", f"/api/projects/{project_id}/analysis",
                             headers={"X-User-Email": "phase3@test.com"})
        check("api-analysis-read", code == 200 and analysis.get("language") == "en",
              f"{code} {str(analysis)[:200]}")
        check("api-analysis-transcript", len(analysis.get("segments", [])) >= 2)
        # The 15s test video is intro-only, so the new model may
        # legitimately return [] and the chain falls through to the
        # local rule picker (ai_status "fallback") — that is the
        # honest status, and api-analysis-highlights-real below still
        # proves clips exist. Accept either configured or fallback.
        check("api-analysis-ai-status", analysis.get("ai_status") in ("configured", "fallback"),
              analysis.get("ai_status"))
        hl = analysis.get("highlights", [])
        check("api-analysis-highlights-real", isinstance(hl, list) and len(hl) >= 1
              and all(0 <= h["start"] < h["end"] <= 16 for h in hl), str(hl)[:200])
        # User picks their own clips: validated + capped at plan max (creator=5).
        clips = [{"start": 0, "end": 10, "title": "Intro"},
                 {"start": 100, "end": 200, "title": "Past the end"},
                 {"start": 5, "end": 6, "title": "Too short"}]
        code, body = req("PATCH", f"/api/projects/{project_id}/highlights", body={"selected": clips},
                         headers={"X-User-Email": "phase3@test.com"})
        sel = body.get("selected", [])
        check("api-highlights-saved", code == 200 and len(sel) == 1 and sel[0]["start"] == 0,
              f"{code} {body}")
        code, analysis = req("GET", f"/api/projects/{project_id}/analysis",
                             headers={"X-User-Email": "phase3@test.com"})
        check("api-highlights-persist", len(analysis.get("selected", [])) == 1)
        # All-garbage selection is rejected honestly.
        code, body = req("PATCH", f"/api/projects/{project_id}/highlights",
                         body={"selected": [{"start": 500, "end": 501, "title": "x"}]},
                         headers={"X-User-Email": "phase3@test.com"})
        check("api-highlights-garbage-422", code == 422, f"{code} {body}")
        # Analyse again (re-run) works from the analysed state.
        code, an2 = req("POST", f"/api/projects/{project_id}/analyze",
                        body={}, headers={"X-User-Email": "phase3@test.com"})
        check("api-analyze-rerun-202", code == 202, f"{code} {an2}")
        st = wait_job(an2["job"]["id"], want_status="done", timeout=240)
        check("api-analyze-rerun-done", st.get("status") == "done", json.dumps(st)[:200])
        # Analyse a project that is not ready yet: 422.
        code, up2 = upload_file("tests/media/noaudio.mp4", plan="creator")
        pid2 = up2["project"]["id"]
        code, _ = req("POST", f"/api/projects/{pid2}/analyze", body={},
                      headers={"X-User-Email": "phase3@test.com"})
        check("api-analyze-not-ready-422", code == 422, str(code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\nPhase 3 tests: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
