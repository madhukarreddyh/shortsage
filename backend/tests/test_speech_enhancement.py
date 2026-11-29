"""Speech enhancement tests (spec: docs/speech-enhancement-spec.md).

Stdlib + numpy only; unit checks run in-process, then live HTTP
checks run their own uvicorn on port 8177 with ADMIN_TOKEN=<redacted>
Supabase blanked, all data dirs isolated to a temp dir:
  python tests/test_speech_enhancement.py
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Unit: measure (noisy / clean / silent / no-audio), plan decisions
  (noisy -> denoise+normalize, already-clear, gapless -> loudness
  only, loud-only), enhance on a synthetic noisy MP4 (noise down
  >= 10 dB, loudness to -16 LUFS, duration + video untouched),
  enhance with nothing to do / no audio -> ValueError, project
  store round-trip + record view (no local paths leak), trigger
  with unknown clip/project -> ValueError.
- Live: noisy speech video (real speech + white noise) with a seeded
  analysis -> render a clip for real -> clip preview (denoise +
  normalize, measured numbers) -> enhance job -> done -> new clip
  record with measured before/after numbers -> enhanced video
  downloads, duration matches, noise independently re-measured
  down >= 8 dB -> original clip file untouched (hash) -> enhance
  the enhanced clip -> 422 -> undo -> gone, original back ->
  undo again -> 422. Same project: project preview -> start ->
  done -> record + video download + ffprobe duration -> original
  source untouched (uploads snapshot) -> accept -> discard ->
  video/SRT 404s -> accept/discard with nothing -> 422.
- Live long: ~43 s noisy video -> start twice returns the SAME
  running job (no duplicate whole-video enhances).
- Live already-clear: loudness-normalized clean speech -> preview
  says already clear, start is a 422.
- Live quiet: -30 LUFS speech -> preview denoise off, normalize on
  -> job done -> loudness after within 1.5 LU of -16.
- Live no-audio: noaudio.mp4 -> project preview 422.
- Live real video: test_p2_en.mp4, REAL analysis + REAL render ->
  clip preview is normalize-only (clean room audio) -> enhance ->
  loudness after within 1.5 LU of -16.
- Errors: unknown clip/project preview 404, cross-account 403,
  flag off -> 503, flag back on -> 200. No provider names in any
  returned message.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.speech_enhance as se_mod  # noqa: E402

PORT = 8177
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "se-admin-pass-1"
USER_NOISY = "se-noisy@test.com"
USER_LONG = "se-long@test.com"
USER_CLEAR = "se-clear@test.com"
USER_QUIET = "se-quiet@test.com"
USER_NOAUDIO = "se-noaudio@test.com"
USER_P2 = "se-p2@test.com"
USER_OTHER = "se-other@test.com"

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


def _run(cmd, timeout=180):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])} failed: {(proc.stderr or '')[-400:]}")
    return proc


# --- Synthetic fixtures (numpy + ffmpeg) -----------------------------------

def _save_wav(path, pcm, sr):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(pcm, -0.99, 0.99) * 32767).astype(np.int16).tobytes())


def _mux_black(wav_path, out_path, dur, sr=22050):
    _run(["ffmpeg", "-hide_banner", "-y",
          "-f", "lavfi", "-i", f"color=c=black:s=640x360:r=25:d={dur}",
          "-i", str(wav_path), "-t", str(dur),
          "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", "-shortest", str(out_path)])


def _loudnorm_to(wav_in, wav_out, target_lufs):
    import re
    m = _run(["ffmpeg", "-hide_banner", "-i", str(wav_in), "-af",
              f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11:print_format=json",
              "-f", "null", "-"])
    j = json.loads(re.search(r"\{[^}]*\"input_i\"[^}]*\}", m.stderr).group(0))
    _run(["ffmpeg", "-hide_banner", "-y", "-i", str(wav_in), "-af",
          f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11"
          f":measured_I={j['input_i']}:measured_TP={j['input_tp']}"
          f":measured_LRA={j['input_lra']}:measured_thresh={j['input_thresh']}"
          f":offset={j['target_offset']}:linear=true",
          "-c:a", "pcm_s16le", str(wav_out)])


def build_fixtures(d):
    """Real speech (tests/media/speech_en.wav) in four flavours +
    a silent WAV. Returns {name: Path}."""
    import wave
    src = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / "tests" / "media" / "speech_en.wav"
    with wave.open(str(src), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        ch = w.getnchannels()
        pcm = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float64) / 32768.0
        if ch > 1:
            pcm = pcm.reshape(-1, ch).mean(axis=1)
    dur = round(len(pcm) / sr, 2)
    rng = np.random.default_rng(3)
    out = {}
    noisy = pcm + rng.standard_normal(len(pcm)) * 0.05
    _save_wav(d / "noisy.wav", noisy, sr)
    _mux_black(d / "noisy.wav", d / "noisy.mp4", dur, sr)
    out["noisy_wav"] = d / "noisy.wav"
    out["noisy_mp4"] = d / "noisy.mp4"
    _save_wav(d / "clean.wav", pcm, sr)
    _mux_black(d / "clean.wav", d / "clean.mp4", dur, sr)
    out["clean_wav"] = d / "clean.wav"
    out["clean_mp4"] = d / "clean.mp4"
    _loudnorm_to(d / "clean.wav", d / "clear.wav", -16)
    _mux_black(d / "clear.wav", d / "clear.mp4", dur, sr)
    out["clear_mp4"] = d / "clear.mp4"
    _loudnorm_to(d / "clean.wav", d / "quiet.wav", -30)
    _mux_black(d / "quiet.wav", d / "quiet.mp4", dur, sr)
    out["quiet_mp4"] = d / "quiet.mp4"
    _save_wav(d / "silent.wav", np.zeros(int(sr * 5)), sr)
    out["silent_wav"] = d / "silent.wav"
    out["dur"] = dur
    return out


def ffprobe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=60)
    try:
        return float((out.stdout or "").strip())
    except ValueError:
        return -1.0


def ffprobe_video(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,codec_name",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60)
    try:
        streams = json.loads(out.stdout or "{}").get("streams", [])
        return streams[0] if streams else {}
    except (json.JSONDecodeError, IndexError):
        return {}


# --- Unit checks (in-process, temp data dir) -------------------------------

def unit_checks():
    print("== unit: measure + plan + enhance + store ==")
    tmpu = Path(tempfile.mkdtemp(prefix="se_unit_"))
    se_mod.DATA_DIR = tmpu
    se_mod.STORE_PATH = tmpu / "speech_enhancements.json"
    se_mod.FILES_DIR = tmpu / "speech_enhancements"
    fx = build_fixtures(tmpu)
    m_noisy = se_mod.measure_audio(str(fx["noisy_wav"]))
    check("unit-measure-noisy-numbers",
          -32 <= m_noisy["noise_dbfs"] <= -22 and -18 <= m_noisy["speech_dbfs"] <= -12
          and 8 <= m_noisy["snr_db"] <= 16 and -21 <= m_noisy["loudness_lufs"] <= -15,
          json.dumps(m_noisy))
    m_clean = se_mod.measure_audio(str(fx["clean_wav"]))
    check("unit-measure-clean-quiet", m_clean["noise_dbfs"] < -60, json.dumps(m_clean))
    p_noisy = se_mod.decide_plan(m_noisy)
    check("unit-plan-noisy-denoise-normalize",
          p_noisy["denoise"] is True and p_noisy["normalize"] is True
          and -24 <= p_noisy["afftdn_nf"] <= -16 and p_noisy["afftdn_nr"] == 20.0
          and p_noisy["nothing_to_do"] is False,
          json.dumps(p_noisy))
    p_clear = se_mod.decide_plan({"noise_dbfs": -70.0, "speech_dbfs": -15.0,
                                  "snr_db": 55.0, "loudness_lufs": -16.2})
    check("unit-plan-already-clear",
          p_clear["nothing_to_do"] is True and "already clear" in p_clear["message"],
          json.dumps(p_clear))
    p_gapless = se_mod.decide_plan({"noise_dbfs": -15.0, "speech_dbfs": -14.0,
                                    "snr_db": 1.0, "loudness_lufs": -20.0})
    check("unit-plan-gapless-loudness-only",
          p_gapless["denoise"] is False and p_gapless["normalize"] is True
          and len(p_gapless["warnings"]) == 1 and "quiet stretches" in p_gapless["warnings"][0],
          json.dumps(p_gapless))
    p_loud = se_mod.decide_plan({"noise_dbfs": -70.0, "speech_dbfs": -15.0,
                                 "snr_db": 55.0, "loudness_lufs": -22.0})
    check("unit-plan-loud-only",
          p_loud["denoise"] is False and p_loud["normalize"] is True
          and "loudness will be evened out" in p_loud["message"],
          json.dumps(p_loud))
    try:
        se_mod.measure_audio(str(fx["silent_wav"]))
        check("unit-measure-silent-422", False, "no error raised")
    except ValueError as e:
        check("unit-measure-silent-422", "no audible speech" in str(e), str(e))
    noaudio = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / "tests" / "media" / "noaudio.mp4"
    try:
        se_mod.measure_audio(str(noaudio))
        check("unit-measure-noaudio-422", False, "no error raised")
    except ValueError as e:
        check("unit-measure-noaudio-422", "no audio track" in str(e), str(e))
    out_mp4 = tmpu / "noisy_enh.mp4"
    facts = se_mod.enhance_video_file(str(fx["noisy_mp4"]), str(out_mp4), p_noisy, m_noisy)
    after = se_mod.measure_audio(str(out_mp4))
    check("unit-enhance-noise-down-10db",
          after["noise_dbfs"] <= m_noisy["noise_dbfs"] - 10,
          f"before={m_noisy['noise_dbfs']} after={after['noise_dbfs']}")
    check("unit-enhance-loudness-to-target",
          abs(after["loudness_lufs"] - (-16.0)) <= 1.5,
          f"after={after['loudness_lufs']}")
    check("unit-enhance-duration-preserved",
          abs(facts["duration_sec"] - m_noisy["duration_seconds"]) <= 0.75,
          f"{facts['duration_sec']} vs {m_noisy['duration_seconds']}")
    vid = ffprobe_video(out_mp4)
    check("unit-enhance-video-untouched",
          vid.get("width") == 640 and vid.get("height") == 360,
          json.dumps(vid))
    try:
        se_mod.enhance_video_file(str(fx["clean_mp4"]), str(tmpu / "x.mp4"),
                                  {"nothing_to_do": True}, m_clean)
        check("unit-enhance-nothing-422", False, "no error raised")
    except ValueError as e:
        check("unit-enhance-nothing-422", "already clear" in str(e), str(e))
    try:
        se_mod.enhance_video_file(str(noaudio), str(tmpu / "y.mp4"),
                                  {"nothing_to_do": False, "denoise": False, "normalize": True},
                                  {"duration_seconds": 5.0, "_loudnorm": {}})
        check("unit-enhance-noaudio-422", False, "no error raised")
    except ValueError as e:
        check("unit-enhance-noaudio-422", "no audio track" in str(e), str(e))
    rec = {
        "project_id": "p1", "status": "preview", "language": "en",
        "duration_seconds": 14.4, "noise_dbfs": -27.7, "noise_after_dbfs": -40.8,
        "speech_dbfs": -15.2, "snr_db": 12.5, "snr_after_db": 25.6,
        "loudness_lufs": -18.6, "loudness_after_lufs": -16.1,
        "true_peak_db": -7.0, "denoise": True, "normalize": True,
        "message": "Enhancement will run.", "warnings": [],
        "caption_font_status": "native", "caption_font_note": "",
        "created_at": 123,
    }
    se_mod._save_record(dict(rec))
    got = se_mod.get_enhancement("p1")
    check("unit-store-round-trip", got is not None and got.get("noise_after_dbfs") == -40.8)
    view = se_mod.record_view(got)
    check("unit-view-url-is-api-path",
          view["video_url"] == "/api/projects/p1/enhance/video", json.dumps(view)[:200])
    check("unit-view-leaks-no-local-path",
          str(tmpu) not in json.dumps(view) and "/home/" not in json.dumps(view))
    check("unit-delete-record", se_mod._delete_record("p1") is True
          and se_mod.get_enhancement("p1") is None)
    check("unit-delete-missing-false", se_mod._delete_record("p1") is False)
    try:
        se_mod.trigger_enhance_clip("nope", "u@test.com")
        check("unit-trigger-unknown-clip", False, "no error raised")
    except ValueError as e:
        check("unit-trigger-unknown-clip", "Clip not found" in str(e), str(e))
    try:
        se_mod.trigger_enhance_project("nope", "u@test.com")
        check("unit-trigger-unknown-project", False, "no error raised")
    except ValueError as e:
        check("unit-trigger-unknown-project", "Project not found" in str(e), str(e))
    return fx


# --- Live checks (own uvicorn) ----------------------------------------------

def main():
    fx = unit_checks()
    print("== api: fresh server on :8177 ==")
    tmp = tempfile.mkdtemp(prefix="se_")
    admin_tmpdir = tempfile.mkdtemp(prefix="se_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_DATA_DIR"] = tmp
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmp, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_SPEECH_ENHANCEMENTS_DATA_DIR"] = tmp
    for var in ("CREDITS", "SUBSCRIPTIONS", "FLAGS", "VERSIONS", "PAYMENTS",
                "CONNECTIONS", "YOUTUBE", "TIKTOK", "ADMIN_AUDIT", "ADMIN",
                "WATERMARK", "RATIOS", "CAPTIONS", "EMAIL", "RATE_LIMITS",
                "MAINTENANCE", "REFERRALS", "DEVICES",
                "AUTH_METHODS", "RECOVERY_PIN", "COUNTRY", "TURNSTILE",
                "AI_PROVIDERS", "CUSTOM_AI", "BETA", "PAGES", "SOCIAL",
                "NOTIFICATIONS", "ANTICHEAT", "TOPUPS"):
        env[f"SHORTSAGE_{var}_DATA_DIR"] = str(tmp)
    env["SHORTSAGE_PLANS_FILE"] = str(os.path.join(tmp, "plans.json"))
    server_log_path = os.path.join(tmp, "server.log")
    print(f"server log: {server_log_path}")
    server_log = open(server_log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
        stdout=server_log, stderr=subprocess.STDOUT)
    try:
        def req(method, path, body=None, headers=None, email=None, raw=False):
            data = json.dumps(body).encode() if body is not None else None
            r = urllib.request.Request(BASE + path, data=data, method=method)
            if data:
                r.add_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                r.add_header(k, v)
            if email:
                r.add_header("X-User-Email", email)
            try:
                with urllib.request.urlopen(r, timeout=180) as resp:
                    payload = resp.read()
                    if raw:
                        return resp.status, payload, dict(resp.headers)
                    return resp.status, json.loads(payload or b"{}")
            except urllib.error.HTTPError as e:
                try:
                    payload = e.read()
                    if raw:
                        return e.code, payload, {}
                    return e.code, json.loads(payload or b"{}")
                except Exception:
                    return e.code, {} if not raw else (e.code, b"", {})

        def upload_file(path, plan="creator", email=USER_NOISY):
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

        def wait_job(job_id, want_status=None, timeout=300, email=None):
            deadline = time.time() + timeout
            last = {}
            while time.time() < deadline:
                code, last = req("GET", f"/api/jobs/{job_id}/progress", email=email)
                if code == 200 and (want_status is None or last.get("status") == want_status):
                    return last
                if code == 200 and last.get("status") == "failed":
                    return last
                time.sleep(2)
            return last

        def wait_project_ready(project_id, timeout=120, email=None):
            deadline = time.time() + timeout
            while time.time() < deadline:
                code, proj = req("GET", f"/api/projects/{project_id}", email=email)
                if code == 200 and isinstance(proj, dict) and proj.get("status") == "ready":
                    return proj
                time.sleep(2)
            return {}

        def seed_analysis(pid, language, segments):
            """Write a realistic analysis file: segments with text +
            word-level timestamps so a render works."""
            segs = []
            for s in segments:
                words = []
                text = s["text"]
                parts = text.split()
                span = (s["end"] - s["start"]) / max(1, len(parts))
                for i, w in enumerate(parts):
                    words.append({"start": round(s["start"] + i * span, 3),
                                  "end": round(s["start"] + (i + 1) * span, 3),
                                  "word": w})
                d = dict(s)
                d["words"] = words
                segs.append(d)
            path = os.path.join(tmp, "analysis", f"{pid}.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"language": language, "language_probability": 1.0,
                           "language_forced": True,
                           "segments": segs,
                           "text": " ".join(s["text"] for s in segs),
                           "highlights": [], "selected": [], "ai_status": "fallback",
                           "max_clips": 3}, f, ensure_ascii=False)

        def uploads_snapshot():
            out = {}
            base = os.path.join(tmp, "uploads")
            for root, _dirs, files in os.walk(base):
                for name in files:
                    p = os.path.join(root, name)
                    with open(p, "rb") as f:
                        digest = hashlib.sha256(f.read()).hexdigest()
                    st = os.stat(p)
                    out[p] = (st.st_size, st.st_mtime_ns, digest)
            return out

        def render_one_clip(pid, email, start=0.0, end=10.0, title="Test clip"):
            """Select one clip and render it for real. Returns the
            done clip dict, or None + error."""
            code, saved = req("PATCH", f"/api/projects/{pid}/highlights",
                              body={"selected": [{"start": start, "end": end,
                                                  "title": title, "reason": "test"}]},
                              email=email)
            if code != 200:
                return None, f"highlights {code} {saved}"
            code, rn = req("POST", f"/api/projects/{pid}/render",
                           body={"caption_code": "en"}, email=email)
            if code != 202:
                return None, f"render {code} {rn}"
            st = wait_job((rn.get("job") or {}).get("id", ""), want_status="done", email=email)
            if st.get("status") != "done":
                return None, f"render job {json.dumps(st)[:300]}"
            code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=email)
            clips = clips_body.get("clips", [])
            done = [c for c in clips if c.get("status") == "done"]
            if not done:
                return None, f"no done clip in {json.dumps(clips_body)[:300]}"
            return done[0], ""

        for _ in range(60):
            try:
                code, _ = req("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        check("api-admin-login-cookie", admin_login())
        code, _ = req("POST", "/api/admin/rate-limits/reset",
                      body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))

        # --- Noisy speech video: seeded analysis, real render --------
        code, up = upload_file(str(fx["noisy_mp4"]), plan="creator", email=USER_NOISY)
        check("api-noisy-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-noisy-project-ready", bool(wait_project_ready(pid, email=USER_NOISY)), pid)
        seed_analysis(pid, "en", [
            {"start": 0, "end": 5, "text": "Welcome to the show today we talk about money."},
            {"start": 5, "end": 10, "text": "Saving money starts with small steps every day."},
            {"start": 10, "end": 14.4, "text": "That is all for today thank you."},
        ])
        clip, err = render_one_clip(pid, USER_NOISY, 0.0, 10.0, "Noisy clip")
        check("api-noisy-rendered-clip", clip is not None, err)
        if clip is not None:
            clip_id = clip["id"]
            clip_path = os.path.join(tmp, "clips", pid, f"{clip_id}.mp4")
            with open(clip_path, "rb") as f:
                clip_hash_before = hashlib.sha256(f.read()).hexdigest()
            code, pv = req("POST", f"/api/clips/{clip_id}/enhance/preview", email=USER_NOISY)
            check("api-clip-preview-200", code == 200, f"{code} {pv}")
            check("api-clip-preview-noisy-numbers",
                  code == 200 and pv.get("denoise") is True and pv.get("normalize") is True
                  and -32 <= pv.get("noise_dbfs", 0) <= -22
                  and -21 <= pv.get("loudness_lufs", 0) <= -15
                  and "background noise will be reduced" in pv.get("message", ""),
                  json.dumps(pv)[:300])
            code, st = req("POST", f"/api/clips/{clip_id}/enhance", email=USER_NOISY)
            check("api-clip-start-202", code == 202, f"{code} {st}")
            job_id = (st.get("job") or {}).get("id", "")
            done = wait_job(job_id, want_status="done", email=USER_NOISY) if job_id else {}
            check("api-clip-job-done", done.get("status") == "done", json.dumps(done)[:300])
            code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=USER_NOISY)
            clips = clips_body.get("clips", [])
            enh = [c for c in clips if c.get("enhanced")]
            check("api-clip-enhanced-record",
                  code == 200 and len(enh) == 1
                  and (enh[0].get("enhancement") or {}).get("original_clip_id") == clip_id,
                  json.dumps(clips_body)[:400])
            if enh:
                e = enh[0]
                en = e.get("enhancement") or {}
                check("api-clip-noise-down-8db",
                      en.get("noise_after_dbfs", 0) <= en.get("noise_before_dbfs", 0) - 8,
                      json.dumps(en))
                check("api-clip-loudness-to-target",
                      abs(en.get("loudness_after_lufs", 0) - (-16.0)) <= 1.5,
                      json.dumps(en))
                check("api-clip-same-length",
                      abs(float(e.get("duration_sec") or 0) - float(clip.get("duration_sec") or 0)) <= 0.75,
                      f"{e.get('duration_sec')} vs {clip.get('duration_sec')}")
                check("api-clip-captions-kept",
                      e.get("caption_code") == clip.get("caption_code"),
                      json.dumps(e)[:200])
                enh_id = e["id"]
                code, payload, headers = req("GET", f"/api/clips/{enh_id}/download",
                                             email=USER_NOISY, raw=True)
                ctype = (headers.get("Content-Type") or headers.get("content-type") or "")
                check("api-clip-enhanced-download-200",
                      code == 200 and len(payload) > 10000 and "video/mp4" in ctype,
                      f"{code} bytes={len(payload)} {ctype}")
                if code == 200:
                    vpath = os.path.join(tmp, "enhanced_clip.mp4")
                    with open(vpath, "wb") as f:
                        f.write(payload)
                    check("api-clip-enhanced-duration-matches",
                          0 < ffprobe_duration(vpath)
                          and abs(ffprobe_duration(vpath) - float(clip.get("duration_sec") or 0)) <= 0.75,
                          f"video={ffprobe_duration(vpath)}")
                    # Independent re-measurement of the downloaded file.
                    re_m = se_mod.measure_audio(vpath)
                    check("api-clip-noise-remeasured-down",
                          re_m["noise_dbfs"] <= en.get("noise_before_dbfs", 0) - 8,
                          f"remeasured={re_m['noise_dbfs']} before={en.get('noise_before_dbfs')}")
                with open(clip_path, "rb") as f:
                    clip_hash_after = hashlib.sha256(f.read()).hexdigest()
                check("api-clip-original-untouched", clip_hash_before == clip_hash_after,
                      "original clip file changed during enhance")
                code, res = req("POST", f"/api/clips/{enh_id}/enhance", email=USER_NOISY)
                check("api-enhance-enhanced-422", code == 422, f"{code} {res}")
                code, res = req("POST", f"/api/clips/{enh_id}/enhance/undo",
                                body={}, email=USER_NOISY)
                check("api-clip-undo-200",
                      code == 200 and res.get("undone") is True
                      and (res.get("original_clip") or {}).get("id") == clip_id,
                      f"{code} {res}")
                code, clips_body = req("GET", f"/api/projects/{pid}/clips", email=USER_NOISY)
                check("api-clip-enhanced-gone-after-undo",
                      code == 200 and not any(c.get("enhanced") for c in clips_body.get("clips", [])),
                      json.dumps(clips_body)[:200])
                code, res = req("POST", f"/api/clips/{enh_id}/enhance/undo",
                                body={}, email=USER_NOISY)
                check("api-clip-undo-again-404", code in (404, 422), f"{code} {res}")

        # --- Same project: project-level enhance -----------------------
        code, pv = req("POST", f"/api/projects/{pid}/enhance/preview", email=USER_NOISY)
        check("api-project-preview-200", code == 200, f"{code} {pv}")
        check("api-project-preview-noisy-numbers",
              code == 200 and pv.get("denoise") is True and pv.get("normalize") is True
              and -32 <= pv.get("noise_dbfs", 0) <= -22,
              json.dumps(pv)[:300])
        before = uploads_snapshot()
        code, st = req("POST", f"/api/projects/{pid}/enhance", email=USER_NOISY)
        check("api-project-start-202", code == 202, f"{code} {st}")
        job_id = (st.get("job") or {}).get("id", "")
        done = wait_job(job_id, want_status="done", email=USER_NOISY) if job_id else {}
        check("api-project-job-done", done.get("status") == "done", json.dumps(done)[:300])
        code, rec_body = req("GET", f"/api/projects/{pid}/enhance", email=USER_NOISY)
        rec = rec_body.get("enhancement") or {}
        check("api-project-record-preview",
              code == 200 and rec.get("status") == "preview"
              and rec.get("noise_after_dbfs", 0) <= rec.get("noise_dbfs", 0) - 8
              and abs(rec.get("loudness_after_lufs", 0) - (-16.0)) <= 1.5
              and rec.get("video_url", "").endswith("/enhance/video"),
              json.dumps(rec)[:300])
        check("api-project-source-untouched", uploads_snapshot() == before,
              "uploads dir changed during project enhance")
        code, payload, headers = req("GET", f"/api/projects/{pid}/enhance/video",
                                     email=USER_NOISY, raw=True)
        ctype = (headers.get("Content-Type") or headers.get("content-type") or "")
        check("api-project-video-200",
              code == 200 and len(payload) > 10000 and "video/mp4" in ctype,
              f"{code} bytes={len(payload)} {ctype}")
        if code == 200:
            vpath = os.path.join(tmp, "enhanced_project.mp4")
            with open(vpath, "wb") as f:
                f.write(payload)
            dur = float((up.get("project") or {}).get("duration_sec") or 0)
            check("api-project-video-duration-matches",
                  0 < ffprobe_duration(vpath) and abs(ffprobe_duration(vpath) - dur) <= 0.75,
                  f"video={ffprobe_duration(vpath)} project={dur}")
        code, acc = req("POST", f"/api/projects/{pid}/enhance/accept", body={}, email=USER_NOISY)
        check("api-project-accept-200",
              code == 200 and (acc.get("enhancement") or {}).get("status") == "accepted",
              f"{code} {acc}")
        code, _v, _h = req("GET", f"/api/projects/{pid}/enhance/video", email=USER_NOISY, raw=True)
        check("api-project-video-still-there-after-accept", code == 200, str(code))
        code, dis = req("POST", f"/api/projects/{pid}/enhance/discard", body={}, email=USER_NOISY)
        check("api-project-discard-200", code == 200 and dis.get("discarded") is True, f"{code} {dis}")
        code, rec_body = req("GET", f"/api/projects/{pid}/enhance", email=USER_NOISY)
        check("api-project-record-gone-after-discard",
              code == 200 and rec_body.get("enhancement") is None, f"{code} {rec_body}")
        code, _v, _h = req("GET", f"/api/projects/{pid}/enhance/video", email=USER_NOISY, raw=True)
        check("api-project-video-404-after-discard", code == 404, str(code))
        code, acc2 = req("POST", f"/api/projects/{pid}/enhance/accept", body={}, email=USER_NOISY)
        check("api-project-accept-nothing-422", code == 422, f"{code} {acc2}")
        code, dis2 = req("POST", f"/api/projects/{pid}/enhance/discard", body={}, email=USER_NOISY)
        check("api-project-discard-nothing-422", code == 422, f"{code} {dis2}")

        # --- Long noisy video: starting twice returns the same job ----
        long_path = os.path.join(tmp, "long_noisy.mp4")
        lst = os.path.join(tmp, "concat.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for _ in range(3):
                f.write(f"file '{os.path.abspath(str(fx['noisy_mp4']))}'\n")
        _run(["ffmpeg", "-hide_banner", "-y", "-f", "concat", "-safe", "0",
              "-i", lst, "-c:v", "libx264", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "128k", long_path], timeout=300)
        code, up_long = upload_file(long_path, plan="creator", email=USER_LONG)
        pid_long = (up_long.get("project") or {}).get("id", "")
        check("api-long-upload-202", code == 202, f"{code} {up_long}")
        if wait_project_ready(pid_long, email=USER_LONG):
            code, st1 = req("POST", f"/api/projects/{pid_long}/enhance", email=USER_LONG)
            code2, st2 = req("POST", f"/api/projects/{pid_long}/enhance", email=USER_LONG)
            check("api-long-start-twice-same-job",
                  code == 202 and code2 == 202
                  and (st1.get("job") or {}).get("id") == (st2.get("job") or {}).get("id"),
                  f"{code} {code2} {st1} {st2}")
            job_id = (st1.get("job") or {}).get("id", "")
            done = wait_job(job_id, want_status="done", email=USER_LONG) if job_id else {}
            check("api-long-job-done", done.get("status") == "done", json.dumps(done)[:300])

        # --- Already clear: loudness-normalized clean speech ----------
        code, up_c = upload_file(str(fx["clear_mp4"]), plan="creator", email=USER_CLEAR)
        pid_c = (up_c.get("project") or {}).get("id", "")
        check("api-clear-upload-202", code == 202, f"{code} {up_c}")
        if wait_project_ready(pid_c, email=USER_CLEAR):
            code, pv = req("POST", f"/api/projects/{pid_c}/enhance/preview", email=USER_CLEAR)
            check("api-clear-preview-already-clear",
                  code == 200 and pv.get("nothing_to_do") is True
                  and "already clear" in pv.get("message", ""),
                  f"{code} {pv}")
            code, res = req("POST", f"/api/projects/{pid_c}/enhance", email=USER_CLEAR)
            check("api-clear-start-422", code == 422, f"{code} {res}")

        # --- Quiet: -30 LUFS speech -> normalize only ------------------
        code, up_q = upload_file(str(fx["quiet_mp4"]), plan="creator", email=USER_QUIET)
        pid_q = (up_q.get("project") or {}).get("id", "")
        check("api-quiet-upload-202", code == 202, f"{code} {up_q}")
        if wait_project_ready(pid_q, email=USER_QUIET):
            code, pv = req("POST", f"/api/projects/{pid_q}/enhance/preview", email=USER_QUIET)
            check("api-quiet-preview-normalize-only",
                  code == 200 and pv.get("denoise") is False and pv.get("normalize") is True
                  and pv.get("loudness_lufs", 0) < -25,
                  f"{code} {pv}")
            code, st = req("POST", f"/api/projects/{pid_q}/enhance", email=USER_QUIET)
            job_id = (st.get("job") or {}).get("id", "")
            done = wait_job(job_id, want_status="done", email=USER_QUIET) if job_id else {}
            check("api-quiet-job-done", done.get("status") == "done", json.dumps(done)[:300])
            code, rec_body = req("GET", f"/api/projects/{pid_q}/enhance", email=USER_QUIET)
            rec = rec_body.get("enhancement") or {}
            check("api-quiet-loudness-after-target",
                  code == 200 and abs(rec.get("loudness_after_lufs", 0) - (-16.0)) <= 1.5,
                  json.dumps(rec)[:300])

        # --- No audio: preview is a plain 422 --------------------------
        noaudio = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "tests", "media", "noaudio.mp4")
        code, up_n = upload_file(noaudio, plan="creator", email=USER_NOAUDIO)
        pid_n = (up_n.get("project") or {}).get("id", "")
        check("api-noaudio-upload-202", code == 202, f"{code} {up_n}")
        if wait_project_ready(pid_n, email=USER_NOAUDIO):
            code, res = req("POST", f"/api/projects/{pid_n}/enhance/preview", email=USER_NOAUDIO)
            check("api-noaudio-preview-422",
                  code == 422 and "no audio track" in str(res),
                  f"{code} {res}")

        # --- Real video: test_p2_en, REAL analysis + REAL render -------
        # The upload limit is 5/hour/IP: this is the 6th upload in
        # the suite, so reset the rate limits first (same as the
        # auto-edit suite).
        code, _ = req("POST", "/api/admin/rate-limits/reset",
                      body={}, headers=ADMIN)
        check("api-rate-reset-before-p2", code == 200, str(code))
        p2 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "tests", "media", "test_p2_en.mp4")
        code, up_p2 = upload_file(p2, plan="creator", email=USER_P2)
        pid_p2 = (up_p2.get("project") or {}).get("id", "")
        check("api-p2-upload-202", code == 202, f"{code} {up_p2}")
        if wait_project_ready(pid_p2, email=USER_P2):
            code, an = req("POST", f"/api/projects/{pid_p2}/analyze", body={}, email=USER_P2)
            check("api-p2-analyze-202", code == 202, f"{code} {an}")
            if code == 202:
                st = wait_job((an.get("job") or {}).get("id", ""), want_status="done", email=USER_P2)
                check("api-p2-analyzed", st.get("status") == "done", json.dumps(st)[:300])
                code, analysis = req("GET", f"/api/projects/{pid_p2}/analysis", email=USER_P2)
                segs = (analysis or {}).get("segments", []) if code == 200 else []
                check("api-p2-transcript-nonempty", len(segs) > 0, f"segments={len(segs)}")
                clip2, err2 = render_one_clip(pid_p2, USER_P2, 0.0, 10.0, "P2 clip")
                check("api-p2-rendered-clip", clip2 is not None, err2)
                if clip2 is not None:
                    code, pv = req("POST", f"/api/clips/{clip2['id']}/enhance/preview", email=USER_P2)
                    check("api-p2-clip-preview-normalize-only",
                          code == 200 and pv.get("denoise") is False
                          and pv.get("normalize") is True,
                          f"{code} {pv}")
                    code, st = req("POST", f"/api/clips/{clip2['id']}/enhance", email=USER_P2)
                    job_id = (st.get("job") or {}).get("id", "")
                    done = wait_job(job_id, want_status="done", email=USER_P2) if job_id else {}
                    check("api-p2-clip-job-done", done.get("status") == "done", json.dumps(done)[:300])
                    code, clips_body = req("GET", f"/api/projects/{pid_p2}/clips", email=USER_P2)
                    enh = [c for c in clips_body.get("clips", []) if c.get("enhanced")]
                    check("api-p2-enhanced-loudness-target",
                          code == 200 and len(enh) == 1
                          and abs((enh[0].get("enhancement") or {}).get("loudness_after_lufs", 0) - (-16.0)) <= 1.5,
                          json.dumps(clips_body)[:300])

        # --- Errors: unknown ids, cross-account, flag off --------------
        code, res = req("POST", "/api/clips/nope/enhance/preview", email=USER_NOISY)
        check("api-unknown-clip-preview-404", code == 404, str(code))
        code, res = req("POST", "/api/projects/nope/enhance/preview", email=USER_NOISY)
        check("api-unknown-project-preview-404", code == 404, str(code))
        code, res = req("POST", f"/api/projects/{pid}/enhance/preview", email=USER_OTHER)
        check("api-other-account-preview-403", code == 403, f"{code} {res}")
        flags_path = os.path.join(tmp, "feature_flags.json")
        with open(flags_path, "w", encoding="utf-8") as f:
            json.dump({"flags": {"speech_enhancement": False}}, f)
        code, res = req("POST", f"/api/clips/{clip_id}/enhance/preview", email=USER_NOISY)
        check("api-flag-off-clip-preview-503", code == 503, f"{code} {res}")
        code, res = req("POST", f"/api/projects/{pid}/enhance/preview", email=USER_NOISY)
        check("api-flag-off-project-preview-503", code == 503, f"{code} {res}")
        with open(flags_path, "w", encoding="utf-8") as f:
            json.dump({"flags": {"speech_enhancement": True}}, f)
        code, res = req("POST", f"/api/projects/{pid}/enhance/preview", email=USER_NOISY)
        check("api-flag-on-preview-200-again", code == 200, f"{code} {res}")

        # --- Branding: no provider names in any returned message ------
        code, pv = req("POST", f"/api/projects/{pid}/enhance/preview", email=USER_NOISY)
        blob = json.dumps(pv) + json.dumps(done)
        bad = [w for w in ("Scribe", "ElevenLabs", "Whisper", "Gemini", "OpenAI", "tiny", "small")
               if w in blob]
        check("api-no-provider-names-in-messages", code == 200 and not bad,
              f"found={bad} blob={blob[:300]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        server_log.close()


if __name__ == "__main__":
    main()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
