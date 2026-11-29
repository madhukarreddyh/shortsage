"""Safeguards tests (benchmark3 follow-up): language-confidence guard,
forced language, persistent weights check, serial-queue position, scaled
transcription timeout. Stdlib only; starts its own uvicorn on port 8139
with every SHORTSAGE_*_DATA_DIR pointed at an isolated temp dir — never
touches live backend/data/ (same pattern as test_phase3.py + the
benchmark run_pipeline.py). Usage:
  .venv/bin/python tests/test_safeguards.py
Exits 0 only when every check passes. Prints a line per check.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

_BACKEND = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, _BACKEND)

# Isolated dirs FIRST — every app module reads its data-dir env at import.
TMPDIR = tempfile.mkdtemp(prefix="test_safeguards_")
SERVER_TMPDIR = tempfile.mkdtemp(prefix="test_safeguards_server_")
os.environ["SHORTSAGE_UPLOADS_DIR"] = os.path.join(TMPDIR, "uploads")
os.environ["SHORTSAGE_STT_MODEL"] = "tiny"

PORT = 8139
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test-admin-token-for-safeguards"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "admin-test-password"
USER = "safeguards@test.com"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_BRANDKIT_DATA_DIR",
    "SHORTSAGE_BROLL_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CLIP_EDITS_DATA_DIR", "SHORTSAGE_CONNECTIONS_DATA_DIR",
    "SHORTSAGE_CONTACT_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FILLER_WORDS_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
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

# Point EVERY data dir at the isolated tmpdir in-process too (job
# timings, usage limits, notifications, … all write files on the
# analysis paths exercised below — none may touch live backend/data/).
for _var in _DATA_DIR_VARS:
    os.environ[_var] = TMPDIR
os.environ["SHORTSAGE_DATA_DIR"] = TMPDIR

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


def _admin_credential_json() -> str:
    salt = os.urandom(16)
    return json.dumps({
        "email": ADMIN_EMAIL, "salt": salt.hex(),
        "password_hash": hashlib.pbkdf2_hmac("sha256", ADMIN_PASSWORD.encode(), salt, 200_000).hex(),
    })


def admin_login() -> bool:
    data = json.dumps({"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).encode()
    for _ in range(4):
        r = urllib.request.Request(BASE + "/api/admin/login", data=data, method="POST",
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                cookie = resp.headers.get("Set-Cookie", "")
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


def req(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", USER)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def upload_file(path, plan="creator"):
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
                          "X-User-Email": USER})
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def wait_job(job_id, want_status=None, timeout=180):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, last = req("GET", f"/api/jobs/{job_id}/progress")
        if code == 200 and want_status and last.get("status") == want_status:
            return last
        time.sleep(1)
    return last


def unit_tests():
    from app import analysis as analysis_mod
    from app import audio as audio_mod
    from app import progress as progress_mod
    from app import projects as projects_mod
    from app import queue as queue_mod
    from app import storage as storage_mod
    from app import stt as stt_mod
    from app import transcription_settings as ts_mod

    print("== unit: settings defaults + scaled timeout ==")
    settings = ts_mod.get_settings()
    check("settings-default-threshold-0.80",
          settings["language_confidence_threshold"] == 0.80, str(settings))
    check("settings-default-allowance-120",
          settings["model_load_allowance_sec"] == 120.0, str(settings))
    check("settings-default-cap-1800",
          settings["transcription_timeout_max_sec"] == 1800.0, str(settings))
    # Pipeline rates (benchmark3): small 60 = median of the 30/59/71 s/min
    # pipeline runs; medium 90 = direct 60 x 1.5 contention allowance.
    check("settings-default-spm-small-60",
          settings["seconds_per_minute"]["small"] == 60.0, str(settings))
    check("settings-default-spm-medium-90",
          settings["seconds_per_minute"]["medium"] == 90.0, str(settings))
    # timeout = 120 + minutes * spm * 1.5, floored 120, capped 1800.
    check("timeout-62s-small-213.0",
          round(ts_mod.compute_transcription_timeout(62, "small"), 2) == 213.0)
    check("timeout-584s-small-996.6",
          round(ts_mod.compute_transcription_timeout(584.38, "small"), 1) == 996.6)
    check("timeout-584s-medium-1434.9",
          round(ts_mod.compute_transcription_timeout(584.38, "medium"), 1) == 1434.9)
    check("timeout-short-vs-long",
          ts_mod.compute_transcription_timeout(60, "small")
          < ts_mod.compute_transcription_timeout(584.38, "small"))
    check("timeout-small-vs-medium",
          ts_mod.compute_transcription_timeout(584.38, "small")
          < ts_mod.compute_transcription_timeout(584.38, "medium"))
    check("timeout-floor-120s", ts_mod.compute_transcription_timeout(0, "small") == 120.0)
    check("timeout-cap-1800s", ts_mod.compute_transcription_timeout(3600, "small") == 1800.0)
    check("timeout-analysis-wrapper",
          round(analysis_mod.transcribe_timeout_sec(62, "small"), 2) == 213.0)
    # Admin override changes the computed timeout (settings are live).
    updated = ts_mod.set_settings({"seconds_per_minute": {"small": 42.0}})
    check("settings-override-spm",
          ts_mod.compute_transcription_timeout(60, "small") == 120 + 1.0 * 42.0 * 1.5,
          str(updated))
    ts_mod.set_settings({"seconds_per_minute": {"small": 60.0}})
    check("settings-override-restored",
          ts_mod.get_settings()["seconds_per_minute"]["small"] == 60.0)
    try:
        ts_mod.set_settings({"language_confidence_threshold": 1.5})
        check("settings-rejects-threshold-1.5", False, "no error raised")
    except ValueError:
        check("settings-rejects-threshold-1.5", True)
    try:
        ts_mod.set_settings({"nope": 1})
        check("settings-rejects-unknown-key", False, "no error raised")
    except ValueError:
        check("settings-rejects-unknown-key", True)

    print("== unit: language validation + confidence guard ==")
    check("validate-en", ts_mod.validate_language("en") == "en")
    check("validate-case-insensitive", ts_mod.validate_language("EN") == "en")
    check("validate-none-passthrough", ts_mod.validate_language(None) is None)
    try:
        ts_mod.validate_language("xx")
        check("validate-xx-rejected", False, "no error raised")
    except ValueError as e:
        # The message names the bad code and points at the supported list
        # (rewritten by the force-language-to-100 step to reference the
        # /api/transcription/languages endpoint instead of example codes
        # like 'en' — the old "en" in message assertion is stale).
        check("validate-xx-rejected", "xx" in str(e) and "100" in str(e), str(e))
    # Regression case from benchmark3: small/en detected cy at 0.595.
    guard = stt_mod.language_confidence_check(
        {"language": "cy", "language_probability": 0.595}, 0.80)
    check("guard-flags-cy-0.595", guard["needs_language_choice"] is True, str(guard))
    guard = stt_mod.language_confidence_check(
        {"language": "en", "language_probability": 0.828}, 0.80)
    check("guard-passes-en-0.828", guard["needs_language_choice"] is False, str(guard))
    guard = stt_mod.language_confidence_check(
        {"language": "cy", "language_probability": 0.5, "language_forced": True}, 0.80)
    check("guard-skipped-when-forced", guard["needs_language_choice"] is False, str(guard))

    print("== unit: forced language reaches faster-whisper ==")
    wav = audio_mod.extract_audio("tests/media/test_en.mp4")
    seen: dict = {}

    class _FakeInfo:
        language = "en"
        language_probability = 0.99

    class _FakeModel:
        def transcribe(self, path, **kwargs):
            seen.update(kwargs)
            return iter([]), _FakeInfo()

    r = stt_mod._transcribe_with_model(_FakeModel(), wav, language="en")
    check("forced-language-passed", seen.get("language") == "en", str(seen))
    check("forced-language-result-flag",
          r["language_forced"] is True and r["language_detection"] == "forced", str(r))
    seen.clear()
    r = stt_mod._transcribe_with_model(_FakeModel(), wav)
    check("detect-language-not-passed", "language" not in seen, str(seen))
    check("detect-result-flag",
          r["language_forced"] is False and r["language_detection"] == "detected", str(r))
    os.unlink(wav)
    # A slow decode still fails with a timeout ValueError, never hangs.
    # Warm the model load first: with a cold cache the 0.5 s budget
    # would be spent on the load, not the decode (the load timeout is
    # a different honest error — test_phase3 warms it the same way by
    # transcribing once before this check).
    wav2 = audio_mod.extract_audio("tests/media/test_en.mp4")
    stt_mod._load_model_bounded("tiny", timeout_sec=120)
    orig_decode = stt_mod._transcribe_with_model

    def _slow(model, path, language=None):
        time.sleep(2)
        return {"language": "en", "language_probability": 1.0, "segments": [], "text": ""}

    stt_mod._transcribe_with_model = _slow
    try:
        stt_mod.transcribe(wav2, timeout_sec=0.5)
        check("stt-timeout-raises", False, "no error raised")
    except ValueError as e:
        check("stt-timeout-raises", "timed out" in str(e).lower(), str(e))
    finally:
        stt_mod._transcribe_with_model = orig_decode
        os.unlink(wav2)

    print("== unit: weights resolve from the persistent home cache ==")
    weights = stt_mod.check_model_weights()
    check("weights-hf-home-is-persistent",
          weights["hf_home"] == str(os.path.expanduser("~/.cache/huggingface")),
          weights["hf_home"])
    check("weights-tiny-present", weights["models"]["tiny"]["present"] is True)
    check("weights-small-present", weights["models"]["small"]["present"] is True)
    check("weights-medium-present", weights["models"]["medium"]["present"] is True)
    # Large-v3 + turbo were wiped with /var/bench-hf and are NOT in the
    # home cache — the check must say so honestly, not pretend otherwise.
    check("weights-large-v3-missing-reported",
          weights["models"]["large-v3"]["present"] is False, str(weights["models"]["large-v3"]))
    check("weights-turbo-missing-reported",
          weights["models"]["turbo"]["present"] is False, str(weights["models"]["turbo"]))
    empty_home = tempfile.mkdtemp(prefix="test_safeguards_empty_hf_")
    os.environ["SHORTSAGE_HF_HOME"] = empty_home
    try:
        wiped = stt_mod.check_model_weights()
        check("weights-simulated-var-wipe",
              wiped["hf_home"] == empty_home
              and all(not m["present"] for m in wiped["models"].values()),
              str(wiped["hf_home"]))
        check("weights-wipe-resolves-to-override",
              stt_mod.resolve_hf_home().as_posix() == empty_home)
    finally:
        del os.environ["SHORTSAGE_HF_HOME"]
    check("weights-home-cache-restored",
          stt_mod.resolve_hf_home().as_posix().endswith(".cache/huggingface"))

    print("== unit: serial queue position is visible ==")
    release = threading.Event()
    release_b = threading.Event()
    job_events: dict[str, threading.Event] = {}
    handled: list[str] = []

    def _handler(job_id: str) -> None:
        handled.append(job_id)
        job_events.get(job_id, release).wait(timeout=30)

    queue_mod.register_handler(_handler)
    job_a = progress_mod.create_job("video A", user_email=USER, kind="analyze")
    job_b = progress_mod.create_job("video B", user_email=USER, kind="analyze")
    job_events[job_a["id"]] = release
    job_events[job_b["id"]] = release_b
    queue_mod.enqueue(job_a["id"])
    queue_mod.enqueue(job_b["id"])
    deadline = time.time() + 15
    pos_b = None
    pos_a = None
    while time.time() < deadline:
        pos_a = progress_mod.get_job(job_a["id"]).get("queue_position")
        pos_b = progress_mod.get_job(job_b["id"]).get("queue_position")
        if pos_a == 0 and pos_b == 2:
            break
        time.sleep(0.2)
    check("queue-first-running-position-0", pos_a == 0, f"pos_a={pos_a}")
    check("queue-second-visible-position-2", pos_b == 2, f"pos_b={pos_b}")
    check("queue-second-not-started", job_b["id"] not in handled, str(handled))
    release.set()
    # B must become active (position 0) while still blocked on its own
    # event — otherwise it finishes between polls and reads as None.
    deadline = time.time() + 15
    pos_b2 = None
    while time.time() < deadline:
        snap = progress_mod.get_job(job_b["id"])
        pos_b2 = snap.get("queue_position")
        if pos_b2 == 0:
            break
        time.sleep(0.2)
    check("queue-second-runs-after-first", pos_b2 == 0 and job_b["id"] in handled,
          f"pos_b2={pos_b2} handled={handled}")
    release_b.set()

    print("== unit: low-confidence detection is flagged, not run through ==")
    project_id = "safeguard-guard-test"
    projects_mod.create_project(project_id, "guard test", "creator", user_email=USER)
    key = storage_mod.get_storage().save_file(
        f"projects/{project_id}/source.mp4", "tests/media/test_en.mp4")
    projects_mod.attach_source(project_id, storage_key=key, duration_sec=15.04,
                               size_bytes=os.path.getsize("tests/media/test_en.mp4"))
    projects_mod.set_status(project_id, "ready")
    job = progress_mod.create_job("guard test", user_email=USER, project_id=project_id,
                                  duration_sec=15.04, demo=False, kind="analyze")
    queue_mod.enqueue(job["id"])
    # The queue worker would run the real handler — stop it from doing so
    # by draining: the handler is our blocking _handler above, which
    # returns once `release` is set (it already is). Wait for the queue
    # to pick the job up, then run the analysis inline instead: simpler
    # to call the inner worker directly with a faked transcribe.
    fake_calls: dict = {}

    def _fake_transcribe(wav_path, model_name="tiny", timeout_sec=None, language=None):
        fake_calls["language"] = language
        fake_calls["timeout_sec"] = timeout_sec
        return {"language": "cy", "language_probability": 0.595,
                "language_forced": bool(language), "segments": [
                    {"start": 0.0, "end": 1.0, "text": "hello world", "words": []}],
                "text": "hello world", "model": model_name}

    orig_transcribe = stt_mod.transcribe
    stt_mod.transcribe = _fake_transcribe  # type: ignore[method-assign]
    try:
        analysis_mod._process_analysis_job_inner(job["id"])
    finally:
        stt_mod.transcribe = orig_transcribe
    snap = progress_mod.get_job(job["id"])
    saved = analysis_mod.load_analysis(project_id)
    check("guard-job-failed-honestly", snap.get("status") == "failed", str(snap)[:200])
    check("guard-error-names-language",
          snap.get("error") and "cy" in snap["error"] and "confidence" in snap["error"],
          str(snap.get("error")))
    check("guard-analysis-flagged",
          saved is not None and saved.get("needs_language_choice") is True, str(saved)[:200])
    check("guard-no-highlights-made",
          saved is not None and saved.get("highlights") == [], str(saved)[:200])
    check("guard-transcript-kept",
          saved is not None and "hello world" in saved.get("text", ""), str(saved)[:200])
    check("guard-project-stays-ready",
          projects_mod.get_project(project_id).get("status") == "ready")
    check("guard-timeout-was-scaled",
          fake_calls.get("timeout_sec") is not None
          and round(fake_calls["timeout_sec"], 2) == round(
              ts_mod.compute_transcription_timeout(15.04, "tiny"), 2),
          str(fake_calls))

    print("== unit: forced language corrects a flagged detection ==")
    job2 = progress_mod.create_job("guard retest", user_email=USER, project_id=project_id,
                                   duration_sec=15.04, demo=False, kind="analyze")
    progress_mod.set_job_fields(job2["id"], forced_language="en")
    orig_ai = None
    try:
        from app import ai_providers as ai_mod

        orig_ai = ai_mod.suggest_highlights_with_fallback
        ai_mod.suggest_highlights_with_fallback = lambda *a, **k: ([], "local", None)
    except Exception:
        pass

    def _fake_transcribe_en(wav_path, model_name="tiny", timeout_sec=None, language=None):
        fake_calls["language"] = language
        return {"language": "en", "language_probability": 0.99,
                "language_forced": bool(language), "segments": [
                    {"start": 0.0, "end": 1.0, "text": "hello world", "words": []}],
                "text": "hello world", "model": model_name}

    stt_mod.transcribe = _fake_transcribe_en  # type: ignore[method-assign]
    try:
        analysis_mod._process_analysis_job_inner(job2["id"])
    finally:
        stt_mod.transcribe = orig_transcribe
        if orig_ai is not None:
            ai_mod.suggest_highlights_with_fallback = orig_ai
    snap2 = progress_mod.get_job(job2["id"])
    saved2 = analysis_mod.load_analysis(project_id)
    check("forced-rerun-got-language-en", fake_calls.get("language") == "en", str(fake_calls))
    check("forced-rerun-completes", snap2.get("status") == "done", str(snap2)[:200])
    check("forced-rerun-flag-cleared",
          saved2 is not None and saved2.get("needs_language_choice") is False
          and saved2.get("language_forced") is True, str(saved2)[:200])


def api_tests():
    print("== api: fresh server on :8139 ==")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = SERVER_TMPDIR
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(SERVER_TMPDIR, "uploads")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [os.path.join(_BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=_BACKEND, env=env,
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
        check("api-admin-login-cookie", admin_login())
        code, body = req("GET", "/api/admin/transcription/settings", headers=ADMIN)
        check("api-settings-defaults", code == 200
              and body.get("language_confidence_threshold") == 0.8
              and body.get("transcription_timeout_max_sec") == 1800.0, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/transcription/settings",
                         body={"language_confidence_threshold": 0.9}, headers=ADMIN)
        check("api-settings-patch", code == 200
              and body.get("settings", {}).get("language_confidence_threshold") == 0.9,
              f"{code} {body}")
        code, body = req("GET", "/api/admin/transcription/settings", headers=ADMIN)
        check("api-settings-patch-sticks", code == 200
              and body.get("language_confidence_threshold") == 0.9, f"{code} {body}")
        code, body = req("PATCH", "/api/admin/transcription/settings",
                         body={"language_confidence_threshold": 1.5}, headers=ADMIN)
        check("api-settings-rejects-1.5", code == 422, f"{code} {body}")
        code, _ = req("PATCH", "/api/admin/transcription/settings",
                      body={"language_confidence_threshold": 0.8}, headers=ADMIN)
        check("api-settings-restored", code == 200, str(code))
        code, body = req("GET", "/api/admin/transcription/settings")
        check("api-settings-needs-admin", code == 401, str(code))
        code, body = req("GET", "/api/admin/stt/models", headers=ADMIN)
        check("api-models-endpoint", code == 200
              and body.get("models", {}).get("tiny", {}).get("present") is True
              and body.get("models", {}).get("turbo", {}).get("present") is False
              and ".cache/huggingface" in body.get("hf_home", ""), f"{code} {body}"[:300])
        # Upload + validate, then analyze with an unknown language.
        code, up = upload_file("tests/media/test_en.mp4", plan="creator")
        check("api-upload-202", code == 202, f"{code} {up}")
        project_id = up["project"]["id"]
        st = wait_job(up["job"]["id"], want_status="done", timeout=120)
        check("api-upload-validated", st.get("status") == "done", json.dumps(st)[:200])
        duration = up["project"].get("duration_sec") or 15.04
        code, an = req("POST", f"/api/projects/{project_id}/analyze",
                       body={"language": "xx"}, headers={"X-User-Email": USER})
        check("api-analyze-unknown-language-422", code == 422, f"{code} {an}")
        code, an = req("POST", f"/api/projects/{project_id}/analyze",
                       body={"language": "en"}, headers={"X-User-Email": USER})
        check("api-analyze-forced-en-202", code == 202
              and an.get("job", {}).get("forced_language") == "en", f"{code} {an}"[:300])
        check("api-analyze-returns-scaled-timeout",
              isinstance(an.get("transcription_timeout_sec"), (int, float))
              and an["transcription_timeout_sec"] > 120, f"{an}")
        job_id = an["job"]["id"]
        code, snap = req("GET", f"/api/jobs/{job_id}/progress")
        check("api-progress-has-queue-position",
              code == 200 and "queue_position" in snap, f"{code} {snap}"[:200])
        st = wait_job(job_id, want_status="done", timeout=240)
        check("api-forced-analysis-done", st.get("status") == "done", json.dumps(st)[:300])
        code, saved = req("GET", f"/api/projects/{project_id}/analysis")
        check("api-analysis-language-en-forced", code == 200
              and saved.get("language") == "en"
              and saved.get("language_forced") is True
              and saved.get("needs_language_choice") is False, f"{code} {saved}"[:300])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


def main():
    unit_tests()
    api_tests()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
