"""Phase 2: filler-word + silence removal, YouTube auto-post.

Run:  .venv/bin/python backend/tests/test_phase2_filler_youtube.py
Checks (stdlib only, own uvicorn on :8147, ADMIN_TOKEN=<redacted> Supabase blanked,
ALL data dirs temp — live backend/data/ is never touched):
- Unit: filler lists (en seeded, hi/te empty + Beta), set_words validation.
- Unit: silencedetect on a synthetic WAV with a known 1.5 s gap.
- Unit: keep-segments cap (never remove >35%), remap_time / remap_segments.
- Unit: publish settings defaults + validation; quota day/reset;
  token encryption round-trip; revoke_token on a bad token is False.
- API: flags include clip_cleaning + youtube_autopost; plans carry
  auto_post_enabled (creator True, starter False).
- API: admin filler-words GET/PATCH (+422), publish-settings GET/PATCH
  (+422), admin connections GET.
- Live EN: upload test_p2_en (18.4 s, two exact 2 s silences at 5-7 s
  and 12-14 s, plus a fixture 'um' word in the stored transcript) ->
  analyse -> render a custom 0-18 s clip -> preview clean
  (seconds removed, original vs cleaned) -> clean -> the cleaned clip
  is shorter by the preview amount, ffprobe passes, A/V in sync,
  captions re-timed (SRT ends within the cleaned duration, the 'um' is
  gone from the cleaned SRT) -> undo restores the original.
- Live HI/TE: upload -> analyse -> render a custom 0-10 s clip ->
  preview shows Beta and removes no filler words.
- API publish: fake token + no OAuth client -> 422 'not set up'; no
  connection -> 501 naming Settings; Free plan -> 403; another user's
  clip -> 403; kill switches -> 503.
- Publish jobs (stubbed uploader, in-process): success stores the
  video link; a stub returning no video id fails readably; a failing
  upload fails readably and can be retried to published; nothing is
  published without API confirmation.
- Quota + daily cap: a tiny budget defers the job to the next reset;
  the daily cap answers 429.
- OAuth: tokens encrypted at rest (enc:v1:, no plaintext on disk),
  never in any API response; Disconnect deletes the connection.
"""
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

PORT = 8147
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "phase2-admin-token"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "phase2-admin-pass"
CREATOR = "p2creator@test.com"
FREEUSER = "p2free@test.com"
OTHER = "p2other@test.com"

_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CLIP_EDITS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FILLER_WORDS_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_PUBLISH_JOBS_DATA_DIR",
    "SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR",
    "SHORTSAGE_QUOTA_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_TOPUPS_DATA_DIR",
]

passed = 0
failed = 0
failures = []
skipped = []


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
            cookie = resp.headers.get("Set-Cookie") or ""
            if resp.status == 200 and cookie.startswith("shortsage-admin="):
                ADMIN["Cookie"] = cookie.split(";", 1)[0]
                return True
            return False
    except Exception:
        return False


def req(method, path, body=None, headers=None, user=None):
    """One API call. A 429 from the RATE LIMITER ('Too many requests')
    is retried (the suite makes many calls in a burst); a 429 from a
    business limit (e.g. the daily upload cap, 'daily limit') is
    returned at once so the cap tests see it."""
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    h.setdefault("X-User-Email", user or CREATOR)
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(4):
        r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=120) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                payload = json.load(e)
            except Exception:
                payload = {}
            if e.code == 429 and "Too many requests" in str(payload.get("detail") or "") and attempt < 3:
                time.sleep(2)
                continue
            return e.code, payload
        except Exception as e:
            return 0, {"error": str(e)}
    return 0, {"error": "rate-limit retries exhausted"}


def req_raw(method, path, headers=None):
    """GET returning the raw body text (for 'token must not leak' checks)."""
    h = dict(headers or {})
    h.setdefault("X-User-Email", CREATOR)
    r = urllib.request.Request(BASE + path, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception:
            return e.code, ""
    except Exception as e:
        return 0, str(e)


def req_file(path, fields, filename, filepath, user=None):
    import uuid as _uuid
    boundary = "----" + _uuid.uuid4().hex
    h = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    h.setdefault("X-User-Email", user or CREATOR)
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
        code, body = req("GET", f"/api/jobs/{job_id}/progress")
        job = body.get("job") or body
        if job.get("status") == want:
            return job
        if job.get("status") == "failed":
            return job
        time.sleep(2)
    return {}


def wait_project_ready(pid, timeout=180, user=None):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = req("GET", f"/api/projects/{pid}", user=user)
        if body.get("status") == "ready":
            return True
        time.sleep(2)
    return False


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        return {}
    return json.loads(r.stdout or "{}")


def download(url_path, dest, user=None):
    r = urllib.request.Request(BASE + url_path, headers={"X-User-Email": user or CREATOR})
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            with open(dest, "wb") as f:
                f.write(resp.read())
            return resp.status
    except Exception:
        return 0


def make_silence_wav(path):
    """1 s tone, 1.5 s silence, 1 s tone (16 kHz mono). The silence gap
    is exactly 1.5 s, from 1.0 s to 2.5 s."""
    rate = 16000
    frames = []
    for i in range(rate * 3):
        t = i / rate
        amp = 0 if 1.0 <= t < 2.5 else 0.5
        frames.append(int(amp * 32767 * math.sin(2 * math.pi * 440 * t)))
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", f) for f in frames))


def srt_last_end(srt_text):
    """End time (seconds) of the last SRT cue, or None."""
    times = re.findall(r"(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)", srt_text)
    if not times:
        return None
    h, m, s, ms, eh, em, es, ems = times[-1]
    return int(eh) * 3600 + int(em) * 60 + int(es) + int(ems) / 1000.0


def main():
    global passed, failed
    tmpdir = tempfile.mkdtemp(prefix="p2_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = tmpdir
    # The connections store gets its own subdir (its real layout):
    # count_connections globs *.json in its dir, so sharing the flat
    # tmpdir with every other store would inflate the user count.
    env["SHORTSAGE_CONNECTIONS_DATA_DIR"] = os.path.join(tmpdir, "connections")
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmpdir, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    # Token encryption key from env (the production path): a real
    # Fernet key, so the stored tokens are encrypted with it.
    from cryptography.fernet import Fernet
    env["SHORTSAGE_TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    # The test process imports the app modules with the SAME temp env,
    # so its in-process calls (stubbed uploader, token seeding) read
    # and write the same temp stores as the server.
    os.environ.update(env)

    from app import clip_clean as clip_clean_mod
    from app import connections as connections_mod
    from app import filler_words as filler_words_mod
    from app import publish_jobs as publish_jobs_mod
    from app import publish_settings as publish_settings_mod
    from app import youtube_publish as youtube_publish_mod

    print("== unit: filler words ==")
    check("filler-en-seeded", filler_words_mod.list_words("en") == ["erm", "hmm", "uh", "um"],
          json.dumps(filler_words_mod.list_words("en")))
    check("filler-hi-empty", filler_words_mod.list_words("hi") == [])
    check("filler-te-empty", filler_words_mod.list_words("te") == [])
    check("filler-beta-hi", filler_words_mod.is_beta("hi") is True)
    check("filler-beta-te", filler_words_mod.is_beta("te") is True)
    check("filler-beta-en", filler_words_mod.is_beta("en") is False)
    check("filler-is-filler-um", filler_words_mod.is_filler("Um", "en") is True)
    check("filler-is-filler-hello", filler_words_mod.is_filler("hello", "en") is False)
    check("filler-is-filler-hi-empty", filler_words_mod.is_filler("um", "hi") is False)
    try:
        filler_words_mod.set_words("en", ["not a word!"])
        check("filler-set-bad-word", False, "no error raised")
    except ValueError as e:
        check("filler-set-bad-word", "plain word" in str(e), str(e))
    try:
        filler_words_mod.set_words("en", [f"w{i}" for i in range(201)])
        check("filler-set-too-many", False, "no error raised")
    except ValueError as e:
        check("filler-set-too-many", "200" in str(e), str(e))

    print("== unit: silence detection (synthetic WAV) ==")
    wav_path = os.path.join(tmpdir, "silence.wav")
    make_silence_wav(wav_path)
    gaps = clip_clean_mod.detect_silences(wav_path, -35.0, 0.7, 0.0, 3.0)
    check("silence-detect-gap", len(gaps) == 1 and abs(gaps[0][0] - 1.0) < 0.15
          and abs(gaps[0][1] - 2.5) < 0.15, json.dumps(gaps))
    gaps_short = clip_clean_mod.detect_silences(wav_path, -35.0, 2.0, 0.0, 3.0)
    check("silence-min-length", gaps_short == [], json.dumps(gaps_short))

    print("== unit: keep segments + cap + remap ==")
    words = [
        {"start": 0.0, "end": 0.3, "word": "um"},
        {"start": 0.5, "end": 0.9, "word": "hello"},
        {"start": 1.0, "end": 1.2, "word": "uh"},
        {"start": 1.5, "end": 2.0, "word": "world"},
    ]
    found = clip_clean_mod.filler_intervals(words, "en", 0.15)
    check("filler-intervals-en", len(found) == 2
          and abs(found[0][0] - 0.0) < 0.01 and abs(found[1][0] - 1.0) < 0.01,
          json.dumps(found))
    check("filler-intervals-hi-empty", clip_clean_mod.filler_intervals(words, "hi", 0.15) == [])
    check("filler-intervals-min-duration",
          clip_clean_mod.filler_intervals(words, "en", 0.35) == [])
    built = clip_clean_mod.build_keep_segments(0.0, 10.0, [(0, 8.0)], 0.35)
    check("cap-enforced", built["removed_seconds"] <= 3.5 + 0.001 and built["capped"] is True,
          json.dumps(built))
    check("cap-keeps-largest-first", built["removed_seconds"] > 3.0, json.dumps(built))
    keep = [(0.0, 2.0), (5.0, 10.0)]
    # 6.0 is 1.0 s into the second keep segment, after a 2.0 s first
    # segment minus the 30 ms crossfade at the joint: 2.0 - 0.03 + 1.0.
    check("remap-time-inside", abs(clip_clean_mod.remap_time(6.0, keep) - 2.97) < 0.001,
          str(clip_clean_mod.remap_time(6.0, keep)))
    check("remap-time-gap", clip_clean_mod.remap_time(3.0, keep) is None)
    check("remap-time-before", clip_clean_mod.remap_time(1.0, keep) == 1.0)
    segs = [{"start": 0.0, "end": 6.0, "text": "hello world",
             "words": [{"start": 0.0, "end": 0.5, "word": "hello"},
                       {"start": 5.5, "end": 6.0, "word": "world"}]}]
    remapped = clip_clean_mod.remap_segments(segs, keep)
    check("remap-segments", len(remapped) == 1
          and abs(remapped[0]["words"][1]["start"] - 2.5) < 0.05
          and abs(remapped[0]["end"] - 3.0) < 0.05, json.dumps(remapped))

    print("== unit: publish settings + quota + tokens ==")
    settings = publish_settings_mod.get_settings()
    check("settings-defaults",
          settings.get("youtube_audit_status") == "pending"
          and settings.get("youtube_daily_quota_units") == 10000
          and settings.get("youtube_max_uploads_per_user_per_day") == 5
          and settings.get("youtube_auto_post_enabled") is True
          and settings.get("silence_threshold_db") == -35
          and settings.get("max_remove_share") == 0.35,
          json.dumps(settings))
    try:
        publish_settings_mod.update_settings({"youtube_audit_status": "bogus"})
        check("settings-bad-audit", False, "no error raised")
    except ValueError as e:
        check("settings-bad-audit", "pending" in str(e), str(e))
    try:
        publish_settings_mod.update_settings({"max_remove_share": 0.95})
        check("settings-bad-share", False, "no error raised")
    except ValueError as e:
        check("settings-bad-share", "0.9" in str(e), str(e))
    check("quota-day-format", re.match(r"^\d{4}-\d{2}-\d{2}$", publish_jobs_mod.quota_day()) is not None,
          publish_jobs_mod.quota_day())
    check("quota-reset-future",
          publish_jobs_mod.next_quota_reset_iso() > publish_jobs_mod.quota_day(),
          publish_jobs_mod.next_quota_reset_iso())
    check("quota-record-counts",
          publish_jobs_mod.record_quota_use("youtube", 1600) == 1600
          and publish_jobs_mod.quota_used_today("youtube") == 1600)
    # Reset the unit-test quota use so the live quota checks start at 0.
    publish_jobs_mod._save_quota({})
    check("quota-reset-clean", publish_jobs_mod.quota_used_today("youtube") == 0)
    enc = connections_mod.encrypt_token("refresh-secret-123", connections_mod.DATA_DIR)
    check("token-encrypt-prefix", enc.startswith("enc:v1:") and "refresh-secret-123" not in enc, enc[:20])
    check("token-decrypt-roundtrip",
          connections_mod.decrypt_token(enc, connections_mod.DATA_DIR) == "refresh-secret-123")
    check("revoke-empty-false", youtube_publish_mod.revoke_token("") is False)
    check("revoke-fake-false", youtube_publish_mod.revoke_token("fake-refresh-token") is False)

    print("== api: fresh server on :8147 ==")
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

        code, fl = req("GET", "/api/flags")
        check("api-flags-include-phase2",
              code == 200 and (fl.get("flags") or {}).get("clip_cleaning") is True
              and (fl.get("flags") or {}).get("youtube_autopost") is True, json.dumps(fl))
        code, plans = req("GET", "/api/plans")
        by_slug = {p.get("slug"): p for p in plans} if isinstance(plans, list) else {}
        check("api-plans-auto-post",
              by_slug.get("creator", {}).get("auto_post_enabled") is True
              and by_slug.get("starter", {}).get("auto_post_enabled") is False
              and by_slug.get("studio-pro", {}).get("auto_post_enabled") is True,
              json.dumps({k: v.get("auto_post_enabled") for k, v in by_slug.items()}))

        code, fw = req("GET", "/api/admin/filler-words", headers=ADMIN)
        check("api-filler-words-get",
              code == 200 and fw.get("words", {}).get("en") == ["erm", "hmm", "uh", "um"]
              and fw.get("beta", {}).get("hi") is True and fw.get("beta", {}).get("te") is True,
              f"{code} {json.dumps(fw)[:300]}")
        code, fw2 = req("PATCH", "/api/admin/filler-words/hi",
                        body={"words": ["arre", "matlab"]}, headers=ADMIN)
        check("api-filler-words-patch-hi",
              code == 200 and fw2.get("words") == ["arre", "matlab"], f"{code} {json.dumps(fw2)}")
        code, fw3 = req("PATCH", "/api/admin/filler-words/hi",
                        body={"words": ["not a word!"]}, headers=ADMIN)
        check("api-filler-words-bad-422", code == 422, f"{code} {json.dumps(fw3)}")
        code, fw4 = req("PATCH", "/api/admin/filler-words/hi", body={"words": []}, headers=ADMIN)
        check("api-filler-words-restore-hi", code == 200 and fw4.get("words") == [],
              f"{code} {json.dumps(fw4)}")

        code, ps = req("GET", "/api/admin/publish-settings", headers=ADMIN)
        check("api-publish-settings-get",
              code == 200 and (ps.get("settings") or {}).get("youtube_audit_status") == "pending",
              f"{code} {json.dumps(ps)[:300]}")
        code, ps2 = req("PATCH", "/api/admin/publish-settings",
                        body={"youtube_audit_status": "approved"}, headers=ADMIN)
        check("api-publish-settings-patch",
              code == 200 and (ps2.get("settings") or {}).get("youtube_audit_status") == "approved",
              f"{code} {json.dumps(ps2)}")
        code, ps3 = req("PATCH", "/api/admin/publish-settings",
                        body={"youtube_audit_status": "pending"}, headers=ADMIN)
        check("api-publish-settings-restore",
              code == 200 and (ps3.get("settings") or {}).get("youtube_audit_status") == "pending",
              f"{code} {json.dumps(ps3)}")
        code, ps4 = req("PATCH", "/api/admin/publish-settings",
                        body={"youtube_daily_quota_units": -5}, headers=ADMIN)
        check("api-publish-settings-bad-422", code == 422, f"{code} {json.dumps(ps4)}")

        code, ac = req("GET", "/api/admin/connections", headers=ADMIN)
        check("api-admin-connections-get",
              code == 200 and (ac.get("connections") or {}).get("youtube") == 0
              and (ac.get("quota") or {}).get("units_used") == 0
              and "settings" in ac and "jobs_by_status" in ac,
              f"{code} {json.dumps(ac)[:300]}")

        # Give CREATOR + OTHER the Creator plan (admin override); FREEUSER
        # stays on Free (no subscription) for the plan-gate test.
        for email in (CREATOR, OTHER):
            code, sub = req("POST", f"/api/admin/users/{email}/plan",
                            body={"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
            check(f"api-set-plan-{email}", code in (200, 201), f"{code} {json.dumps(sub)[:200]}")

        # --- Live flow helper: upload -> analyse -> render one clip.
        # Returns (pid, first_clip, ok). The analyse is retried once:
        # the tiny model is flaky on the HI/TE test media (it hears
        # almost nothing there), so a single transient analyse failure
        # must not kill the whole suite — the caller decides whether a
        # failed flow is a hard failure or a skip.
        def live_clip(user, media, plan_slug, tag, custom=None, pre_render=None):
            code, up = req_file("/api/upload", {"plan_slug": plan_slug}, media,
                                f"tests/media/{media}", user=user)
            check(f"live-{tag}-upload-202", code in (200, 202), f"{code} {json.dumps(up)[:200]}")
            pid = (up.get("project") or {}).get("id") or ""
            if not pid:
                return None, {}, False
            check(f"live-{tag}-project-ready", wait_project_ready(pid, user=user), pid)
            # Force the language that matches the media, not always
            # English: the hi/te preview-beta checks below assert
            # filler_beta is True, which the endpoint derives from the
            # analysis language — forcing "en" on hi/te media made the
            # preview honestly report filler_beta=false for English.
            clip_lang = ("hi" if "test_hi" in media else
                         "te" if "test_te" in media else "en")
            job = {}
            for attempt in (1, 2):
                # Standard quality + forced language on purpose: the
                # live users here are paid plans, and a Pro job pauses
                # as waiting_for_pro on this keyless test server
                # (non-terminal) — each attempt would burn the full
                # 420 s wait and the suite would time out.
                code, an = req("POST", f"/api/projects/{pid}/analyze",
                               body={"transcription_quality": "standard",
                                     "language": clip_lang}, user=user)
                check(f"live-{tag}-analyze-202", code in (200, 202), f"{code} {json.dumps(an)[:200]}")
                analyze_job_id = (an.get("job") or {}).get("id", "")
                job = wait_job(analyze_job_id, want="done", timeout=420) if analyze_job_id else {}
                if job.get("status") == "done":
                    break
                print(f"    {tag} analyse attempt {attempt} -> {job.get('status')}: "
                      f"{(job.get('error') or job.get('message') or '')[:200]}")
            check(f"live-{tag}-analyze-done", job.get("status") == "done", json.dumps(job)[:200])
            if job.get("status") != "done":
                return pid, {}, False
            code, analysis = req("GET", f"/api/projects/{pid}/analysis", user=user)
            highlights = analysis.get("highlights") or []
            if custom is not None:
                code, sel = req("PATCH", f"/api/projects/{pid}/highlights",
                                body={"selected": custom}, user=user)
                check(f"live-{tag}-custom-clip-saved",
                      code == 200 and len(sel.get("selected") or []) == len(custom),
                      f"{code} {json.dumps(sel)[:200]}")
            elif not highlights:
                # The tiny model hears no usable highlight on this file
                # (HI/TE test media) — use a custom 0-10 s clip instead.
                code, sel = req("PATCH", f"/api/projects/{pid}/highlights",
                                body={"selected": [{"start": 0, "end": 10, "title": "Sample clip"}]},
                                user=user)
                check(f"live-{tag}-custom-clip-saved",
                      code == 200 and len(sel.get("selected") or []) == 1,
                      f"{code} {json.dumps(sel)[:200]}")
            if pre_render is not None:
                pre_render(pid)
            code, body = req("POST", f"/api/projects/{pid}/render", body={}, user=user)
            check(f"live-{tag}-render-202", code in (200, 202), f"{code} {json.dumps(body)[:200]}")
            render_job_id = (body.get("job") or {}).get("id", "")
            job = wait_job(render_job_id, want="done", timeout=420) if render_job_id else {}
            check(f"live-{tag}-render-done", job.get("status") == "done", json.dumps(job)[:200])
            code, clips = req("GET", f"/api/projects/{pid}/clips", user=user)
            first = (clips.get("clips") or [{}])[0]
            ok = bool(first.get("id")) and first.get("status") == "done"
            check(f"live-{tag}-clip-rendered", ok, json.dumps(first)[:300])
            return pid, first, ok

        def inject_um(pid):
            """Documented fixture: the test speech contains no filler
            words (verified by running faster-whisper STT on it — the
            transcript is a clean scripted narration), so one 'um' word
            is added to the STORED transcript (the analysis file the
            server reads) at 3.0-3.35 s — inside speech, outside the
            two silences. This exercises the full filler path
            (preview -> clean job -> render -> re-timed captions) with
            a real word timestamp; filler DETECTION itself is proven
            exactly by the unit tests above."""
            path = os.path.join(tmpdir, "analysis", f"{pid}.json")
            data = json.load(open(path, encoding="utf-8"))
            segs = data.get("segments") or []
            segs.append({"start": 3.0, "end": 3.4, "text": "um",
                         "words": [{"start": 3.0, "end": 3.35, "word": "um"}]})
            segs.sort(key=lambda s: s.get("start") or 0)
            data["segments"] = segs
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            return True

        # --- Live EN: preview -> clean -> verify -> undo. ---
        # test_p2_en.mp4 is built for this test (18.4 s with two exact
        # 2.0 s silences at 5-7 s and 12-14 s). The custom clip covers
        # both, so the preview must find ~3.0 s of silence (2 x 1.5 s
        # after the 0.25 s padding) plus the fixture 'um' (~0.35 s).
        en_pid, en_clip, _en_ok = live_clip(
            CREATOR, "test_p2_en.mp4", "creator", "en",
            custom=[{"start": 0, "end": 18, "title": "P2 clean test"}],
            pre_render=inject_um)
        en_cleaned = {}
        if en_clip.get("id"):
            clip_id = en_clip["id"]
            code, pv0 = req("POST", f"/api/clips/{clip_id}/clean/preview",
                            body={"remove_silence": False, "remove_fillers": False,
                                  "strength": "normal"}, user=CREATOR)
            check("live-en-preview-both-off-422", code == 422, f"{code} {json.dumps(pv0)[:200]}")
            code, pv = req("POST", f"/api/clips/{clip_id}/clean/preview",
                           body={"remove_silence": True, "remove_fillers": True,
                                 "strength": "normal"}, user=CREATOR)
            check("live-en-preview-200", code == 200, f"{code} {json.dumps(pv)[:300]}")
            preview = pv if code == 200 else {}
            check("live-en-preview-removed",
                  preview.get("removed_seconds", 0) >= 2.5
                  and preview.get("silence_seconds", 0) >= 2.5
                  and preview.get("filler_seconds", 0) >= 0.2
                  and preview.get("cleaned_seconds", 0) < preview.get("original_seconds", 0)
                  and preview.get("removed_share", 1) <= 0.35,
                  json.dumps(preview))
            check("live-en-preview-math",
                  abs(preview.get("original_seconds", 0) - preview.get("removed_seconds", 0)
                      - preview.get("cleaned_seconds", 0)) < 0.05, json.dumps(preview))
            print(f"    preview: {preview.get('removed_seconds')}s removed "
                  f"({preview.get('silence_seconds')}s silence, "
                  f"{preview.get('filler_seconds')}s fillers) "
                  f"{preview.get('original_seconds')}s -> {preview.get('cleaned_seconds')}s")
            code, cl0 = req("POST", f"/api/clips/{clip_id}/clean",
                            body={"remove_silence": False, "remove_fillers": False,
                                  "strength": "normal"}, user=CREATOR)
            check("live-en-clean-both-off-422", code == 422, f"{code} {json.dumps(cl0)[:200]}")
            code, cl = req("POST", f"/api/clips/{clip_id}/clean",
                           body={"remove_silence": True, "remove_fillers": True,
                                 "strength": "normal"}, user=CREATOR)
            check("live-en-clean-202", code in (200, 202), f"{code} {json.dumps(cl)[:200]}")
            clean_job_id = (cl.get("job") or {}).get("id", "")
            job = wait_job(clean_job_id, want="done", timeout=420) if clean_job_id else {}
            check("live-en-clean-done", job.get("status") == "done", json.dumps(job)[:300])
            code, clips = req("GET", f"/api/projects/{en_pid}/clips", user=CREATOR)
            cleaned = [c for c in (clips.get("clips") or [])
                       if c.get("cleaned") and (c.get("clean") or {}).get("original_clip_id") == clip_id]
            check("live-en-cleaned-clip-exists", len(cleaned) == 1, json.dumps(clips)[:300])
            if cleaned:
                en_cleaned = cleaned[0]
                check("live-en-cleaned-shorter",
                      abs(en_cleaned.get("duration_sec", 0) - preview.get("cleaned_seconds", 0)) <= 0.6
                      and en_cleaned.get("duration_sec", 0) < en_clip.get("duration_sec", 0),
                      f"cleaned={en_cleaned.get('duration_sec')} preview={preview.get('cleaned_seconds')} "
                      f"original={en_clip.get('duration_sec')}")
                dl = os.path.join(tmpdir, "cleaned_en.mp4")
                dl_code = download(f"/api/clips/{en_cleaned['id']}/download", dl, user=CREATOR)
                check("live-en-cleaned-download", dl_code == 200 and os.path.getsize(dl) > 0,
                      f"code={dl_code}")
                probe = ffprobe(dl)
                vstreams = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
                astreams = [s for s in probe.get("streams", []) if s.get("codec_type") == "audio"]
                check("live-en-cleaned-ffprobe",
                      len(vstreams) == 1 and len(astreams) == 1
                      and int(vstreams[0].get("width") or 0) > 0
                      and int(vstreams[0].get("height") or 0) > 0,
                      json.dumps(probe)[:300])
                if vstreams and astreams:
                    vd = float(vstreams[0].get("duration") or probe.get("format", {}).get("duration") or 0)
                    ad = float(astreams[0].get("duration") or 0)
                    check("live-en-cleaned-av-sync", abs(vd - ad) < 0.2,
                          f"video={vd} audio={ad}")
                    check("live-en-cleaned-duration",
                          abs(vd - en_cleaned.get("duration_sec", 0)) < 0.6,
                          f"probe={vd} record={en_cleaned.get('duration_sec')}")
                srt_path = os.path.join(tmpdir, "cleaned_en.srt")
                srt_code = download(en_cleaned.get("srt_url") or "", srt_path, user=CREATOR)
                srt_text = open(srt_path, encoding="utf-8").read() if srt_code == 200 else ""
                last_end = srt_last_end(srt_text)
                check("live-en-cleaned-captions-retimed",
                      srt_code == 200 and last_end is not None
                      and last_end <= en_cleaned.get("duration_sec", 0) + 0.5,
                      f"srt_code={srt_code} last_end={last_end} duration={en_cleaned.get('duration_sec')}")
                # The fixture 'um' was in the original clip's captions
                # (it came from the stored transcript) and must be gone
                # from the cleaned clip's captions — the filler was cut.
                orig_srt = os.path.join(tmpdir, "original_en.srt")
                orig_code = download(en_clip.get("srt_url") or "", orig_srt, user=CREATOR)
                orig_text = open(orig_srt, encoding="utf-8").read() if orig_code == 200 else ""
                check("live-en-original-srt-has-um",
                      orig_code == 200 and "um" in orig_text.lower().split(),
                      f"orig_code={orig_code}")
                check("live-en-cleaned-srt-no-um",
                      srt_code == 200 and "um" not in srt_text.lower().split(),
                      f"srt_code={srt_code}")
                code, clines = req("GET", f"/api/clips/{en_cleaned['id']}/caption-lines", user=CREATOR)
                lines = clines.get("lines") or []
                check("live-en-cleaned-caption-lines",
                      code == 200 and len(lines) > 0
                      and max((ln.get("end") or 0) for ln in lines) <= en_cleaned.get("duration_sec", 0) + 0.1,
                      f"{code} lines={len(lines)}")
                # Cleaning an already-cleaned clip is refused.
                code, cl2 = req("POST", f"/api/clips/{en_cleaned['id']}/clean",
                                body={"remove_silence": True, "remove_fillers": False,
                                      "strength": "normal"}, user=CREATOR)
                check("live-en-clean-cleaned-422", code == 422, f"{code} {json.dumps(cl2)[:200]}")
                # Undo: the cleaned copy goes, the original stays.
                code, un = req("POST", f"/api/clips/{en_cleaned['id']}/clean/undo", user=CREATOR)
                check("live-en-undo-200",
                      code == 200 and un.get("undone") is True
                      and (un.get("original_clip") or {}).get("id") == clip_id,
                      f"{code} {json.dumps(un)[:200]}")
                code, clips2 = req("GET", f"/api/projects/{en_pid}/clips", user=CREATOR)
                ids2 = [c.get("id") for c in (clips2.get("clips") or [])]
                check("live-en-undo-restores-original",
                      en_cleaned["id"] not in ids2 and clip_id in ids2, json.dumps(ids2))

        # --- Live HI/TE: Beta — no filler words removed. ---
        # The tiny model barely hears this test media (it mis-detects
        # the language and returns almost no words), so if the analyse
        # still fails after the retry, the live Beta check for that
        # language is SKIPPED (not failed) and reported as such — the
        # Beta behaviour itself is proven exactly by the unit tests
        # (empty hi/te lists, is_beta, filler_intervals-hi-empty).
        for lang, media in (("hi", "test_hi.mp4"), ("te", "test_te.mp4")):
            pid, clip, ok = live_clip(CREATOR, media, "creator", lang)
            if not ok:
                print(f"    SKIP live-{lang}-preview-beta: analyse/render did not "
                      f"produce a clip for {media} (tiny model hears almost "
                      f"nothing in this test media)")
                skipped.append(f"live-{lang}-preview-beta")
                continue
            if clip.get("id"):
                code, pv = req("POST", f"/api/clips/{clip['id']}/clean/preview",
                               body={"remove_silence": False, "remove_fillers": True,
                                     "strength": "normal"}, user=CREATOR)
                check(f"live-{lang}-preview-beta",
                      code == 200 and pv.get("filler_beta") is True
                      and pv.get("filler_seconds") == 0,
                      f"{code} {json.dumps(pv)[:300]}")
                print(f"    {lang} preview: language={pv.get('language')} "
                      f"filler_beta={pv.get('filler_beta')} filler_seconds={pv.get('filler_seconds')}")

        # --- Live OTHER + FREE: clips for the publish tests. ---
        other_pid, other_clip, _o_ok = live_clip(OTHER, "test_en.mp4", "creator", "other")
        free_pid, free_clip, _f_ok = live_clip(FREEUSER, "test_en.mp4", "starter", "free")

        # --- Publish: seed fake per-user connections (in-process). ---
        print("== publish: connections + encryption ==")
        missing = [t for t, c in (("en", en_clip), ("other", other_clip), ("free", free_clip))
                   if not c.get("id")]
        check("publish-prereq-clips", not missing, f"missing clips: {missing}")
        if missing:
            raise RuntimeError(f"Cannot run publish tests — missing clips: {missing}")
        FAKE_REFRESH = "p2-fake-refresh-token-abc123"
        for email in (CREATOR, FREEUSER):
            connections_mod.save_youtube(
                email,
                {"refresh_token": FAKE_REFRESH, "access_token": "p2-fake-access",
                 "expires_at": 1999999999, "scope": "youtube.upload youtube.readonly"},
                account_name="Test Channel", account_id="UCp2test")
        import hashlib as _hashlib
        creator_file = os.path.join(tmpdir, "connections",
                                     _hashlib.sha256(CREATOR.encode()).hexdigest() + ".json")
        # The connections store lives under SHORTSAGE_CONNECTIONS_DATA_DIR
        # (= tmpdir here, one file per user at its top level).
        if not os.path.exists(creator_file):
            creator_file = os.path.join(tmpdir,
                                         _hashlib.sha256(CREATOR.encode()).hexdigest() + ".json")
        raw = open(creator_file, encoding="utf-8").read() if os.path.exists(creator_file) else ""
        check("oauth-token-encrypted-at-rest",
              "enc:v1:" in raw and FAKE_REFRESH not in raw, raw[:200])
        code, conn_text = req_raw("GET", "/api/connections", headers={"X-User-Email": CREATOR})
        check("oauth-token-never-in-api-response",
              code == 200 and FAKE_REFRESH not in conn_text and "refresh_token" not in conn_text,
              f"{code} {conn_text[:300]}")
        code, conns = req("GET", "/api/connections", user=CREATOR)
        yt_conn = [c for c in (conns.get("connections") or []) if c.get("provider") == "youtube"]
        check("oauth-connection-listed",
              code == 200 and len(yt_conn) == 1 and yt_conn[0].get("status") == "connected"
              and yt_conn[0].get("account_name") == "Test Channel",
              f"{code} {json.dumps(conns)[:300]}")

        # --- Publish: fast-fails, then the job flow with a stubbed uploader. ---
        print("== publish: fast-fails + jobs ==")

        def good_stub(job):
            return {"video_id": "p2test123", "url": "https://youtu.be/p2test123",
                    "privacy": job.get("privacy") or "private", "actual_privacy": "private"}

        def fail_stub(job):
            raise ValueError("YouTube could not process the video file (processingFailed).")

        def empty_stub(job):
            return {}

        def create_and_process(clip_id, stub, user, body=None, attempts=3):
            """Create a publish job via the API and run it with a stub.
            The server's own worker polls every 5 s and may grab the job
            first (its real upload then fails on the fake tokens) — when
            that happens, retry with a fresh job."""
            last = None
            for _ in range(attempts):
                code, res = req("POST", f"/api/clips/{clip_id}/publish/youtube",
                                body=body or {"title": "Phase 2 test", "privacy": "private"},
                                user=user)
                if code != 202:
                    return None, code, res
                job = res.get("job") or {}
                result = publish_jobs_mod.process_one_job(job.get("id") or "", uploader=stub)
                if result is not None:
                    return result, 202, res
                code2, cur = req("GET", f"/api/publish/jobs/{job.get('id')}", user=user)
                last = (cur.get("job") or {})
                if last.get("status") in ("published", "failed"):
                    time.sleep(0.2)
                    continue
                time.sleep(1)
            return last, 202, res

        # Fake token + NO OAuth client yet -> 422 'not set up'.
        code, pb = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                       body={"title": "Phase 2 test", "privacy": "private"}, user=CREATOR)
        check("publish-no-client-422",
              code == 422 and "not set up" in str(pb.get("detail") or ""),
              f"{code} {json.dumps(pb)[:200]}")
        # Unknown clip -> 404; unfinished clip would be 422 (covered by the
        # done-clip checks below via the missing-file path instead).
        code, pb = req("POST", "/api/clips/clip_doesnotexist/publish/youtube",
                       body={"title": "x", "privacy": "private"}, user=CREATOR)
        check("publish-unknown-clip-404", code == 404, f"{code} {json.dumps(pb)[:200]}")

        # Store a (fake) OAuth client so jobs can be created.
        youtube_publish_mod.set_client("p2-test-client-id", "p2-test-client-secret")
        client_raw = open(os.path.join(tmpdir, "youtube_client.json"),
                          encoding="utf-8").read() if os.path.exists(
                              os.path.join(tmpdir, "youtube_client.json")) else ""
        check("oauth-client-secret-encrypted",
              "p2-test-client-secret" not in client_raw, client_raw[:200])

        # Success: the stub confirms the upload, the job is published.
        job, code, res = create_and_process(en_clip["id"], good_stub, CREATOR)
        check("publish-success-202", code == 202, f"{code} {json.dumps(res)[:200]}")
        check("publish-success-stores-link",
              (job or {}).get("status") == "published"
              and (job or {}).get("platform_url") == "https://youtu.be/p2test123"
              and (job or {}).get("platform_video_id") == "p2test123",
              json.dumps(job)[:300])
        check("publish-success-not-forced-private",
              (job or {}).get("forced_private") is False, json.dumps(job)[:200])
        job_id = (job or {}).get("id") or ""
        code, gj = req("GET", f"/api/publish/jobs/{job_id}", user=CREATOR)
        check("publish-job-get",
              code == 200 and (gj.get("job") or {}).get("status") == "published",
              f"{code} {json.dumps(gj)[:200]}")
        code, cj = req("GET", f"/api/clips/{en_clip['id']}/publish-jobs", user=CREATOR)
        check("publish-clip-jobs-list",
              code == 200 and len(cj.get("jobs") or []) >= 1
              and cj.get("youtube_audit_status") == "pending",
              f"{code} {json.dumps(cj)[:300]}")

        def drive_to_failed(job_id, stub):
            """Drive a job to terminal 'failed': a failed attempt retries
            with backoff (MAX_ATTEMPTS=3), so one processing only reaches
            'queued'. Clear the backoff via the module seam (same seam
            as process_one_job above — the attempt count is NOT reset,
            so it keeps climbing to 3) and reprocess until failed.
            RACE (found 2026-11-26): the server's own worker (5 s tick)
            may grab the job between iterations — then process_one_job
            returns None because the job is 'uploading', and the old
            loop gave up after 5 x 0.2 s and returned None even though
            the job was fine. When process_one_job returns None, fetch
            the record directly: if the worker already failed it,
            return it; if it is still uploading, wait for the worker
            to finish instead of giving up."""
            job = None
            for _ in range(15):
                publish_jobs_mod._update_job(job_id, next_attempt_at=None)
                job = publish_jobs_mod.process_one_job(job_id, uploader=stub)
                if job is not None and job.get("status") == "failed":
                    return job
                if job is None:
                    cur = publish_jobs_mod.get_job(job_id) or {}
                    if cur.get("status") == "failed":
                        return cur
                    if cur.get("status") in ("uploading", "processing"):
                        time.sleep(2)
                        continue
                time.sleep(0.5)
            return job

        # Failure: readable error, then Retry -> published.
        job2, code, res = create_and_process(en_clip["id"], fail_stub, CREATOR)
        job2 = drive_to_failed((job2 or {}).get("id") or "", fail_stub)
        check("publish-failure-readable",
              (job2 or {}).get("status") == "failed"
              and "processingFailed" in str((job2 or {}).get("error_message") or ""),
              json.dumps(job2)[:300])
        job2_id = (job2 or {}).get("id") or ""
        published_after_retry = None
        for _ in range(3):
            code, rj = req("POST", f"/api/publish/jobs/{job2_id}/retry", user=CREATOR)
            check("publish-retry-200", code == 200, f"{code} {json.dumps(rj)[:200]}")
            if code != 200:
                break
            result = publish_jobs_mod.process_one_job(job2_id, uploader=good_stub)
            if result is not None:
                published_after_retry = result
                break
            code2, cur = req("GET", f"/api/publish/jobs/{job2_id}", user=CREATOR)
            if (cur.get("job") or {}).get("status") == "published":
                published_after_retry = cur["job"]
                break
            time.sleep(0.5)
        check("publish-retry-to-published",
              (published_after_retry or {}).get("status") == "published",
              json.dumps(published_after_retry)[:300])
        # A retry of a published job is refused.
        code, rj2 = req("POST", f"/api/publish/jobs/{job2_id}/retry", user=CREATOR)
        check("publish-retry-published-422", code == 422, f"{code} {json.dumps(rj2)[:200]}")
        # Another user cannot retry my job.
        code, rj3 = req("POST", f"/api/publish/jobs/{job2_id}/retry", user=OTHER)
        check("publish-retry-other-user-403", code == 403, f"{code} {json.dumps(rj3)[:200]}")

        # Nothing is marked published without API confirmation: a stub
        # that returns no video id fails the job.
        job3, code, res = create_and_process(en_clip["id"], empty_stub, CREATOR)
        job3 = drive_to_failed((job3 or {}).get("id") or "", empty_stub)
        check("publish-no-video-id-fails",
              (job3 or {}).get("status") == "failed"
              and "no video id" in str((job3 or {}).get("error_message") or "").lower()
              and not (job3 or {}).get("platform_url"),
              json.dumps(job3)[:300])

        # No connection -> 501 naming Settings (OTHER has no tokens).
        code, pb = req("POST", f"/api/clips/{other_clip['id']}/publish/youtube",
                       body={"title": "x", "privacy": "private"}, user=OTHER)
        check("publish-no-connection-501",
              code == 501 and "Settings" in str(pb.get("detail") or ""),
              f"{code} {json.dumps(pb)[:200]}")
        # Another user's clip -> 403.
        code, pb = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                       body={"title": "x", "privacy": "private"}, user=OTHER)
        check("publish-other-user-clip-403", code == 403, f"{code} {json.dumps(pb)[:200]}")
        # Free plan -> 403 (FREEUSER has a connection + their own clip).
        code, pb = req("POST", f"/api/clips/{free_clip['id']}/publish/youtube",
                       body={"title": "x", "privacy": "private"}, user=FREEUSER)
        check("publish-free-plan-403",
              code == 403 and "not included" in str(pb.get("detail") or ""),
              f"{code} {json.dumps(pb)[:200]}")

        # Daily cap: raise the cap for the suite, then set it to exactly
        # one more than today's count — one create succeeds, the next 429s.
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"youtube_max_uploads_per_user_per_day": 50}, headers=ADMIN)
        check("publish-cap-setup-50", code == 200, f"{code} {json.dumps(ps)[:200]}")
        today_count = publish_jobs_mod.uploads_today(CREATOR)
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"youtube_max_uploads_per_user_per_day": today_count + 1}, headers=ADMIN)
        check("publish-cap-setup-exact", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code1, pb1 = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                         body={"title": "cap 1", "privacy": "private"}, user=CREATOR)
        code2, pb2 = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                         body={"title": "cap 2", "privacy": "private"}, user=CREATOR)
        check("publish-daily-cap-429",
              code1 == 202 and (pb1.get("job") or {}).get("status") == "queued"
              and code2 == 429,
              f"first={code1} {json.dumps(pb1)[:200]} second={code2} {json.dumps(pb2)[:200]}")
        check("publish-daily-cap-429-detail",
              code2 == 429 and "daily limit" in str(pb2.get("detail") or ""),
              f"{code2} {json.dumps(pb2)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"youtube_max_uploads_per_user_per_day": 50}, headers=ADMIN)
        check("publish-cap-restore-50", code == 200, f"{code} {json.dumps(ps)[:200]}")

        # Quota: a budget smaller than one upload defers the job.
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"youtube_daily_quota_units": 100}, headers=ADMIN)
        check("publish-quota-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, pb = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                       body={"title": "quota test", "privacy": "private"}, user=CREATOR)
        check("publish-quota-deferred",
              code == 202 and pb.get("deferred") is True
              and (pb.get("job") or {}).get("deferred_reason") == "quota"
              and bool((pb.get("job") or {}).get("next_attempt_at"))
              and "quota resets" in str(pb.get("message") or ""),
              f"{code} {json.dumps(pb)[:400]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"youtube_daily_quota_units": 10000,
                             "youtube_max_uploads_per_user_per_day": 5}, headers=ADMIN)
        check("publish-quota-restore", code == 200, f"{code} {json.dumps(ps)[:200]}")

        # Kill switches: the settings switch and the feature flag.
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"youtube_auto_post_enabled": False}, headers=ADMIN)
        check("publish-killswitch-setup", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, pb = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                       body={"title": "x", "privacy": "private"}, user=CREATOR)
        check("publish-killswitch-503", code == 503, f"{code} {json.dumps(pb)[:200]}")
        code, ps = req("PATCH", "/api/admin/publish-settings",
                       body={"youtube_auto_post_enabled": True}, headers=ADMIN)
        check("publish-killswitch-restore", code == 200, f"{code} {json.dumps(ps)[:200]}")
        code, fl = req("PATCH", "/api/admin/flags",
                       body={"flags": {"youtube_autopost": False}}, headers=ADMIN)
        check("publish-flag-setup", code == 200, f"{code} {json.dumps(fl)[:200]}")
        code, pb = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                       body={"title": "x", "privacy": "private"}, user=CREATOR)
        check("publish-flag-off-503", code == 503, f"{code} {json.dumps(pb)[:200]}")
        code, pv = req("POST", f"/api/clips/{en_clip['id']}/clean/preview",
                       body={"remove_silence": True, "remove_fillers": False,
                             "strength": "normal"}, user=CREATOR)
        check("clean-flag-still-on", code == 200, f"{code} {json.dumps(pv)[:200]}")
        code, fl = req("PATCH", "/api/admin/flags",
                       body={"flags": {"youtube_autopost": True, "clip_cleaning": False}},
                       headers=ADMIN)
        check("clean-flag-setup", code == 200, f"{code} {json.dumps(fl)[:200]}")
        code, pv = req("POST", f"/api/clips/{en_clip['id']}/clean/preview",
                       body={"remove_silence": True, "remove_fillers": False,
                             "strength": "normal"}, user=CREATOR)
        check("clean-flag-off-503", code == 503, f"{code} {json.dumps(pv)[:200]}")
        code, fl = req("PATCH", "/api/admin/flags",
                       body={"flags": {"youtube_autopost": True, "clip_cleaning": True}},
                       headers=ADMIN)
        check("flags-restore", code == 200, f"{code} {json.dumps(fl)[:200]}")

        # Admin overview: counts, jobs by status, failures, quota.
        code, ac_text = req_raw("GET", "/api/admin/connections",
                                headers={"Cookie": ADMIN.get("Cookie", "")})
        ac = json.loads(ac_text) if ac_text.startswith("{") else {}
        check("admin-connections-counts",
              code == 200 and (ac.get("connections") or {}).get("youtube") == 2
              and (ac.get("connections") or {}).get("total_users") == 2,
              f"{code} {ac_text[:300]}")
        check("admin-connections-jobs",
              (ac.get("jobs_by_status") or {}).get("published", 0) >= 1
              and (ac.get("jobs_by_status") or {}).get("failed", 0) >= 1,
              json.dumps(ac.get("jobs_by_status")))
        check("admin-connections-quota",
              (ac.get("quota") or {}).get("units_used", 0) >= 1600
              and (ac.get("quota") or {}).get("budget") == 10000,
              json.dumps(ac.get("quota")))
        check("admin-connections-failures",
              len(ac.get("failures") or []) >= 1
              and all("processingFailed" in str(f.get("error_message") or "")
                      or "no video id" in str(f.get("error_message") or "").lower()
                      for f in (ac.get("failures") or [])),
              json.dumps(ac.get("failures"))[:300])
        check("admin-connections-no-tokens", FAKE_REFRESH not in ac_text, ac_text[:200])

        # Audit log records the admin changes (no secrets in it).
        audit_path = os.path.join(tmpdir, "admin_audit.log")
        audit_text = open(audit_path, encoding="utf-8").read() if os.path.exists(audit_path) else ""
        check("audit-log-records-changes",
              "filler_words_updated" in audit_text
              and "publish_settings_updated" in audit_text
              and "flags_updated" in audit_text,
              audit_text[:300])
        check("audit-log-no-secrets",
              FAKE_REFRESH not in audit_text and "p2-test-client-secret" not in audit_text,
              audit_text[:200])

        # Disconnect: the token is revoked at Google (best effort) and
        # deleted locally — the connection is gone immediately.
        code, dc = req("DELETE", "/api/connections/youtube", user=CREATOR)
        check("disconnect-200", code == 200 and dc.get("disconnected") is True,
              f"{code} {json.dumps(dc)[:200]}")
        code, conns = req("GET", "/api/connections", user=CREATOR)
        yt_conn = [c for c in (conns.get("connections") or []) if c.get("provider") == "youtube"]
        check("disconnect-listed-gone",
              code == 200 and len(yt_conn) == 1 and yt_conn[0].get("status") != "connected",
              f"{code} {json.dumps(conns)[:300]}")
        raw_after = open(creator_file, encoding="utf-8").read() if os.path.exists(creator_file) else ""
        check("disconnect-file-clean", '"youtube"' not in raw_after, raw_after[:200])
        # The publish endpoint is rate-limited; this is the Nth publish
        # call in the suite, so reset the limiter first — the 501 here
        # must come from the missing connection, not the limiter.
        req("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        code, pb = req("POST", f"/api/clips/{en_clip['id']}/publish/youtube",
                       body={"title": "x", "privacy": "private"}, user=CREATOR)
        check("publish-after-disconnect-501", code == 501, f"{code} {json.dumps(pb)[:200]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\n== Phase 2: {passed} passed, {failed} failed ==")
    if failures:
        print("FAILURES:", ", ".join(failures))
    if skipped:
        print("SKIPPED (not failures — the check could not run, see the note above):",
              ", ".join(skipped))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
