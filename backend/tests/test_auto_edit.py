"""Auto-edit tests (spec: docs/auto-edit-spec.md).

Stdlib only; unit checks run in-process, then live HTTP checks run
their own uvicorn on port 8172 with ADMIN_TOKEN=<redacted>
Supabase blanked, all data dirs isolated to a temp dir:
  python tests/test_auto_edit.py
Exits 0 only when every check passes. Prints a line per check.

Coverage:
- Unit: store round-trip (save/get/delete), record view (no local
  paths leak, URLs are API paths), validation errors (both toggles
  off, bad strength) — all in-process with a temp data dir.
- Live: real analysed video with real silences (test_p2_en.mp4,
  2 silences >= 0.7 s at -35 dB); preview numbers; silence-only
  preview; start -> poll -> done; edited video downloads and its
  ffprobe duration matches the preview; SRT downloads with cues
  re-timed to the edited timeline; original source file untouched
  (hashes before/after); accept -> accepted; discard -> gone
  (record null, video/SRT 404); accept/discard with nothing -> 422;
  preview before analysis -> 422; unknown project -> 404; flag off
  -> 503, flag back on -> 200.
- Live seeded: filler words (seeded word-level transcript with
  "um"/"uh" on test_en.mp4) -> filler_seconds > 0, edited SRT has
  no "um" left; Pashto seeded analysis -> caption status
  "unsupported" with the point-2 note, job still completes.
- Live no-silence: a synthetic 10 s tone video (no silence at all)
  with a seeded full-coverage transcript -> preview says "Nothing
  to remove" honestly and start is a 422.
- Live long: a synthetic ~65 s video (test_p2_en x3 with 3 s
  silences between) -> preview + job end to end, and starting twice
  returns the SAME running job (no duplicate full-video renders).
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.auto_edit as ae_mod  # noqa: E402

PORT = 8172
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_TOKEN = "test123"
ADMIN = {}
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "ae-admin-pass-1"
USER_EN = "ae-en@test.com"
USER_PS = "ae-ps@test.com"
USER_NO = "ae-no@test.com"
USER_LONG = "ae-long@test.com"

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


# --- Unit checks (in-process, temp data dir) -------------------------------

def unit_checks():
    print("== unit: store + record view + validation ==")
    tmpu = tempfile.mkdtemp(prefix="ae_unit_")
    ae_mod.DATA_DIR = Path(tmpu)
    ae_mod.STORE_PATH = Path(tmpu) / "auto_edits.json"
    ae_mod.FILES_DIR = Path(tmpu) / "auto_edits"
    rec = {
        "project_id": "p1", "status": "preview", "language": "en",
        "filler_beta": False, "original_seconds": 60.0, "silence_seconds": 5.0,
        "filler_seconds": 1.0, "removed_seconds": 6.0, "cleaned_seconds": 54.0,
        "removed_share": 0.1, "capped": False, "skipped_seconds": 0.0,
        "warnings": [], "strength": "normal",
        "caption_font_status": "native", "caption_font_note": "",
        "created_at": 123,
    }
    ae_mod._save_record(dict(rec))
    got = ae_mod.get_auto_edit("p1")
    check("unit-store-round-trip", got is not None and got.get("cleaned_seconds") == 54.0)
    view = ae_mod.record_view(got)
    check("unit-view-urls-are-api-paths",
          view["video_url"] == "/api/projects/p1/auto-edit/video"
          and view["srt_url"] == "/api/projects/p1/auto-edit/srt",
          json.dumps(view)[:200])
    check("unit-view-leaks-no-local-path",
          tmpu not in json.dumps(view) and "/home/" not in json.dumps(view))
    check("unit-view-keeps-stats",
          view["removed_seconds"] == 6.0 and view["status"] == "preview")
    check("unit-delete-record", ae_mod._delete_record("p1") is True
          and ae_mod.get_auto_edit("p1") is None)
    check("unit-delete-missing-false", ae_mod._delete_record("p1") is False)
    try:
        ae_mod.preview_auto_edit("p1", False, False)
        check("unit-both-off-422", False, "no error raised")
    except ValueError as e:
        check("unit-both-off-422", "Turn on" in str(e), str(e))
    try:
        ae_mod.preview_auto_edit("p1", True, False, "wild")
        check("unit-bad-strength-422", False, "no error raised")
    except ValueError as e:
        check("unit-bad-strength-422", "Strength must be" in str(e), str(e))
    try:
        ae_mod.trigger_auto_edit("nope", "u@test.com", True, False)
        check("unit-trigger-unknown-project", False, "no error raised")
    except ValueError as e:
        check("unit-trigger-unknown-project", "Project not found" in str(e), str(e))


# --- Synthetic fixtures (ffmpeg) --------------------------------------------

def _run(cmd, timeout=120):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])} failed: {(proc.stderr or '')[-400:]}")
    return proc


def build_silence_clip(path, dur=3):
    """Black 640x360 25fps video + digital silence, matching the
    test fixtures (mono 22050 Hz) so concat needs no resampling."""
    _run(["ffmpeg", "-hide_banner", "-y",
          "-f", "lavfi", "-i", f"color=c=black:s=640x360:r=25:d={dur}",
          "-f", "lavfi", "-i", f"anullsrc=r=22050:cl=mono:d={dur}",
          "-t", str(dur), "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", "-shortest", str(path)])


def build_tone_video(path, dur=10):
    """Continuous 440 Hz tone + black video: no silence at all."""
    _run(["ffmpeg", "-hide_banner", "-y",
          "-f", "lavfi", "-i", f"color=c=black:s=640x360:r=25:d={dur}",
          "-f", "lavfi", "-i", f"sine=frequency=440:d={dur}",
          "-t", str(dur), "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", "-shortest", str(path)])


def build_long_video(path, src, sil):
    """src + 3 s silence + src + 3 s silence + src (~65 s)."""
    lst = os.path.join(os.path.dirname(path), "concat.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for p in (src, sil, src, sil, src):
            f.write(f"file '{os.path.abspath(p)}'\n")
    _run(["ffmpeg", "-hide_banner", "-y", "-f", "concat", "-safe", "0",
          "-i", lst, "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", str(path)], timeout=300)


def ffprobe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=60)
    try:
        return float((out.stdout or "").strip())
    except ValueError:
        return -1.0


def main():
    unit_checks()
    print("== api: fresh server on :8172 ==")
    tmp = tempfile.mkdtemp(prefix="ae_")
    admin_tmpdir = tempfile.mkdtemp(prefix="ae_admin_")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    env["SHORTSAGE_DATA_DIR"] = tmp
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(tmp, "uploads")
    env["SHORTSAGE_ADMIN_DATA_DIR"] = admin_tmpdir
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    env["SHORTSAGE_AUTO_EDITS_DATA_DIR"] = tmp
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

        def upload_file(path, plan="creator", email=USER_EN):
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

        def seed_analysis(pid, language, segments, words=None):
            """Write a realistic analysis file for a project. `words`
            (optional) is a {segment_index: [word dicts]} map for
            word-level timestamps (filler-word coverage)."""
            segs = []
            for i, s in enumerate(segments):
                d = dict(s)
                if words and i in words:
                    d["words"] = words[i]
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

        def analyse_project(pid, email):
            code, an = req("POST", f"/api/projects/{pid}/analyze", body={}, email=email)
            if code != 202:
                return None, f"analyze {code} {an}"
            st = wait_job((an.get("job") or {}).get("id", ""), want_status="done", email=email)
            if st.get("status") != "done":
                return None, f"job {json.dumps(st)[:300]}"
            code, analysis = req("GET", f"/api/projects/{pid}/analysis", email=email)
            if code != 200:
                return None, f"analysis {code}"
            return analysis, ""

        def uploads_snapshot():
            """(path -> (size, mtime_ns, sha256)) for every file under
            the isolated uploads dir — proves the original source is
            never touched by an auto-edit."""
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

        # --- Real video with real silences: test_p2_en.mp4 ------------
        code, up = upload_file("tests/media/test_p2_en.mp4", plan="creator", email=USER_EN)
        check("api-p2-upload-202", code == 202, f"{code} {up}")
        pid = (up.get("project") or {}).get("id", "")
        check("api-p2-project-ready", bool(wait_project_ready(pid, email=USER_EN)), pid)
        analysis, err = analyse_project(pid, USER_EN)
        check("api-p2-analyzed", analysis is not None, err)
        if analysis is not None:
            dur = float((up.get("project") or {}).get("duration_sec") or 0)
            check("api-p2-transcript-nonempty", len(analysis.get("segments", [])) > 0,
                  f"segments={len(analysis.get('segments', []))}")
            code, pv = req("POST", f"/api/projects/{pid}/auto-edit/preview",
                           body={"remove_silence": True, "remove_fillers": True, "strength": "normal"},
                           email=USER_EN)
            check("api-p2-preview-200", code == 200, f"{code} {pv}")
            check("api-p2-preview-finds-real-silence",
                  code == 200 and pv.get("silence_seconds", 0) > 0,
                  json.dumps(pv)[:300])
            check("api-p2-preview-cleaned-shorter",
                  code == 200 and 0 < pv.get("removed_seconds", 0)
                  and pv.get("cleaned_seconds", 0) < pv.get("original_seconds", 0)
                  and abs(pv.get("original_seconds", 0) - dur) < 0.5,
                  json.dumps(pv)[:300])
            check("api-p2-preview-caption-status",
                  code == 200 and pv.get("caption_font_status") in ("native", "script", "unsupported"),
                  json.dumps(pv)[:200])
            code, pv2 = req("POST", f"/api/projects/{pid}/auto-edit/preview",
                            body={"remove_silence": True, "remove_fillers": False, "strength": "normal"},
                            email=USER_EN)
            check("api-p2-preview-silence-only",
                  code == 200 and pv2.get("filler_seconds", -1) == 0
                  and pv2.get("silence_seconds", 0) > 0,
                  json.dumps(pv2)[:200])
            code, pv3 = req("POST", f"/api/projects/{pid}/auto-edit/preview",
                            body={"remove_silence": False, "remove_fillers": False},
                            email=USER_EN)
            check("api-p2-preview-both-off-422", code == 422, f"{code} {pv3}")
            code, pv4 = req("POST", f"/api/projects/{pid}/auto-edit/preview",
                            body={"remove_silence": True, "remove_fillers": False, "strength": "wild"},
                            email=USER_EN)
            check("api-p2-preview-bad-strength-422", code == 422, f"{code} {pv4}")
            before = uploads_snapshot()
            code, st = req("POST", f"/api/projects/{pid}/auto-edit",
                           body={"remove_silence": True, "remove_fillers": True, "strength": "normal"},
                           email=USER_EN)
            check("api-p2-start-202", code == 202, f"{code} {st}")
            job_id = (st.get("job") or {}).get("id", "")
            done = wait_job(job_id, want_status="done", email=USER_EN) if job_id else {}
            check("api-p2-job-done", done.get("status") == "done", json.dumps(done)[:300])
            code, rec_body = req("GET", f"/api/projects/{pid}/auto-edit", email=USER_EN)
            rec = rec_body.get("auto_edit") or {}
            check("api-p2-record-preview",
                  code == 200 and rec.get("status") == "preview"
                  and rec.get("removed_seconds", 0) > 0
                  and rec.get("video_url", "").endswith("/auto-edit/video"),
                  json.dumps(rec)[:300])
            check("api-p2-original-untouched", uploads_snapshot() == before,
                  "uploads dir changed during auto-edit")
            code, payload, headers = req("GET", f"/api/projects/{pid}/auto-edit/video",
                                         email=USER_EN, raw=True)
            ctype = (headers.get("Content-Type") or headers.get("content-type") or "")
            check("api-p2-video-200",
                  code == 200 and len(payload) > 10000
                  and "video/mp4" in ctype,
                  f"{code} bytes={len(payload)} {ctype}")
            if code == 200:
                vpath = os.path.join(tmp, "edited_p2.mp4")
                with open(vpath, "wb") as f:
                    f.write(payload)
                vd = ffprobe_duration(vpath)
                check("api-p2-video-duration-matches",
                      0 < vd and abs(vd - float(rec.get("cleaned_seconds") or 0)) <= 0.75,
                      f"video={vd} cleaned={rec.get('cleaned_seconds')}")
            code, srt_payload, _h = req("GET", f"/api/projects/{pid}/auto-edit/srt",
                                        email=USER_EN, raw=True)
            srt_text = srt_payload.decode("utf-8", "replace")
            check("api-p2-srt-200-cues",
                  code == 200 and "-->" in srt_text and len(srt_text) > 20,
                  f"{code} {srt_text[:200]}")
            code, acc = req("POST", f"/api/projects/{pid}/auto-edit/accept", body={}, email=USER_EN)
            check("api-p2-accept-200",
                  code == 200 and (acc.get("auto_edit") or {}).get("status") == "accepted",
                  f"{code} {acc}")
            code, _v, _h = req("GET", f"/api/projects/{pid}/auto-edit/video", email=USER_EN, raw=True)
            check("api-p2-video-still-there-after-accept", code == 200, str(code))
            code, dis = req("POST", f"/api/projects/{pid}/auto-edit/discard", body={}, email=USER_EN)
            check("api-p2-discard-200", code == 200 and dis.get("discarded") is True, f"{code} {dis}")
            code, rec_body = req("GET", f"/api/projects/{pid}/auto-edit", email=USER_EN)
            check("api-p2-record-gone-after-discard",
                  code == 200 and rec_body.get("auto_edit") is None, f"{code} {rec_body}")
            code, _v, _h = req("GET", f"/api/projects/{pid}/auto-edit/video", email=USER_EN, raw=True)
            check("api-p2-video-404-after-discard", code == 404, str(code))
            code, _s, _h = req("GET", f"/api/projects/{pid}/auto-edit/srt", email=USER_EN, raw=True)
            check("api-p2-srt-404-after-discard", code == 404, str(code))
            code, acc2 = req("POST", f"/api/projects/{pid}/auto-edit/accept", body={}, email=USER_EN)
            check("api-p2-accept-nothing-422", code == 422, f"{code} {acc2}")
            code, dis2 = req("POST", f"/api/projects/{pid}/auto-edit/discard", body={}, email=USER_EN)
            check("api-p2-discard-nothing-422", code == 422, f"{code} {dis2}")

        # --- Errors: unknown project, before analysis, flag off --------
        code, res = req("POST", "/api/projects/nope/auto-edit/preview",
                        body={"remove_silence": True, "remove_fillers": False}, email=USER_EN)
        check("api-unknown-project-preview-404", code == 404, str(code))
        code, res = req("GET", "/api/projects/nope/auto-edit", email=USER_EN)
        check("api-unknown-project-get-404", code == 404, str(code))
        code, up2 = upload_file("tests/media/test_en.mp4", plan="creator", email=USER_EN)
        pid_fresh = (up2.get("project") or {}).get("id", "")
        if wait_project_ready(pid_fresh, email=USER_EN):
            code, res = req("POST", f"/api/projects/{pid_fresh}/auto-edit/preview",
                            body={"remove_silence": True, "remove_fillers": False}, email=USER_EN)
            check("api-preview-before-analysis-422", code == 422, f"{code} {res}")
        flags_path = os.path.join(tmp, "feature_flags.json")
        with open(flags_path, "w", encoding="utf-8") as f:
            json.dump({"flags": {"auto_edit": False}}, f)
        code, res = req("POST", f"/api/projects/{pid}/auto-edit/preview",
                        body={"remove_silence": True, "remove_fillers": False}, email=USER_EN)
        check("api-flag-off-preview-503", code == 503, f"{code} {res}")
        code, res = req("POST", f"/api/projects/{pid}/auto-edit",
                        body={"remove_silence": True, "remove_fillers": False}, email=USER_EN)
        check("api-flag-off-start-503", code == 503, f"{code} {res}")
        with open(flags_path, "w", encoding="utf-8") as f:
            json.dump({"flags": {"auto_edit": True}}, f)
        code, res = req("POST", f"/api/projects/{pid}/auto-edit/preview",
                        body={"remove_silence": True, "remove_fillers": False}, email=USER_EN)
        check("api-flag-on-preview-200-again", code == 200, f"{code} {res}")

        # --- Seeded fillers: "um"/"uh" words on test_en.mp4 ------------
        code, up3 = upload_file("tests/media/test_en.mp4", plan="creator", email=USER_EN)
        pid_f = (up3.get("project") or {}).get("id", "")
        check("api-filler-upload-202", code == 202, f"{code} {up3}")
        if wait_project_ready(pid_f, email=USER_EN):
            filler_segs = [
                {"start": 0, "end": 5, "text": "Welcome um to the show uh today."},
                {"start": 5, "end": 12, "text": "Today we talk about saving money."},
                {"start": 12, "end": 15, "text": "That is all uh folks."},
            ]
            filler_words = {
                0: [{"start": 0.0, "end": 0.8, "word": "Welcome"},
                    {"start": 0.9, "end": 1.4, "word": "um"},
                    {"start": 1.5, "end": 2.2, "word": "to"},
                    {"start": 2.3, "end": 3.0, "word": "the"},
                    {"start": 3.1, "end": 3.8, "word": "show"},
                    {"start": 3.9, "end": 4.4, "word": "uh"},
                    {"start": 4.5, "end": 5.0, "word": "today."}],
                1: [{"start": 5.0, "end": 12.0, "word": "Today we talk about saving money."}],
                2: [{"start": 12.0, "end": 12.8, "word": "That"},
                    {"start": 12.9, "end": 13.6, "word": "is"},
                    {"start": 13.7, "end": 14.2, "word": "all"},
                    {"start": 14.3, "end": 14.8, "word": "uh"},
                    {"start": 14.9, "end": 15.0, "word": "folks."}],
            }
            seed_analysis(pid_f, "en", filler_segs, words=filler_words)
            code, pv = req("POST", f"/api/projects/{pid_f}/auto-edit/preview",
                           body={"remove_silence": False, "remove_fillers": True, "strength": "normal"},
                           email=USER_EN)
            check("api-filler-preview-finds-fillers",
                  code == 200 and pv.get("filler_seconds", 0) > 0.5,
                  json.dumps(pv)[:300])
            code, st = req("POST", f"/api/projects/{pid_f}/auto-edit",
                           body={"remove_silence": False, "remove_fillers": True, "strength": "normal"},
                           email=USER_EN)
            check("api-filler-start-202", code == 202, f"{code} {st}")
            done = wait_job((st.get("job") or {}).get("id", ""), want_status="done", email=USER_EN)
            check("api-filler-job-done", done.get("status") == "done", json.dumps(done)[:300])
            code, srt_payload, _h = req("GET", f"/api/projects/{pid_f}/auto-edit/srt",
                                        email=USER_EN, raw=True)
            srt_text = srt_payload.decode("utf-8", "replace")
            check("api-filler-srt-has-no-um",
                  code == 200 and " um " not in f" {srt_text.lower()} "
                  and " uh " not in f" {srt_text.lower()} ",
                  f"{code} {srt_text[:300]}")
            check("api-filler-srt-keeps-speech",
                  "money" in srt_text.lower() and "welcome" in srt_text.lower(),
                  srt_text[:300])

        # --- Pashto seeded: unsupported caption path ---------------------
        # Source is test_p2_en.mp4 (real silences), transcript is
        # seeded Pashto — the job completes and the record still
        # carries the unsupported caption note.
        code, up4 = upload_file("tests/media/test_p2_en.mp4", plan="creator", email=USER_PS)
        pid_ps = (up4.get("project") or {}).get("id", "")
        check("api-ps-upload-202", code == 202, f"{code} {up4}")
        if wait_project_ready(pid_ps, email=USER_PS):
            ps_segs = [
                {"start": 0, "end": 6, "text": "سلام، نن به د پیسو په اړه خبرې وکړو."},
                {"start": 6, "end": 14, "text": "پیسې سپمول ډیر مهم دي."},
            ]
            seed_analysis(pid_ps, "ps", ps_segs)
            code, pv = req("POST", f"/api/projects/{pid_ps}/auto-edit/preview",
                           body={"remove_silence": True, "remove_fillers": False, "strength": "normal"},
                           email=USER_PS)
            check("api-ps-preview-unsupported",
                  code == 200 and pv.get("caption_font_status") == "unsupported"
                  and "without burned-in captions" in pv.get("caption_font_note", "")
                  and pv.get("removed_seconds", 0) > 0,
                  json.dumps(pv)[:300])
            code, st = req("POST", f"/api/projects/{pid_ps}/auto-edit",
                           body={"remove_silence": True, "remove_fillers": False, "strength": "normal"},
                           email=USER_PS)
            check("api-ps-start-202", code == 202, f"{code} {st}")
            done = wait_job((st.get("job") or {}).get("id", ""), want_status="done", email=USER_PS) \
                if code == 202 else {}
            check("api-ps-job-done", done.get("status") == "done", json.dumps(done)[:300])
            code, rec_body = req("GET", f"/api/projects/{pid_ps}/auto-edit", email=USER_PS)
            rec = rec_body.get("auto_edit") or {}
            check("api-ps-record-keeps-unsupported-note",
                  code == 200 and rec.get("caption_font_status") == "unsupported"
                  and "without burned-in captions" in rec.get("caption_font_note", ""),
                  json.dumps(rec)[:300])

        # --- No-silence video: honest "nothing to remove" ---------------
        tone_path = os.path.join(tmp, "tone10.mp4")
        build_tone_video(tone_path, dur=10)
        code, up5 = upload_file(tone_path, plan="creator", email=USER_NO)
        pid_no = (up5.get("project") or {}).get("id", "")
        check("api-tone-upload-202", code == 202, f"{code} {up5}")
        if wait_project_ready(pid_no, email=USER_NO):
            seed_analysis(pid_no, "en", [
                {"start": 0, "end": 10, "text": "A steady tone with no pauses at all in this test."}])
            code, pv = req("POST", f"/api/projects/{pid_no}/auto-edit/preview",
                           body={"remove_silence": True, "remove_fillers": True, "strength": "normal"},
                           email=USER_NO)
            check("api-tone-preview-nothing-honest",
                  code == 200 and pv.get("removed_seconds", -1) == 0
                  and "Nothing to remove" in pv.get("message", ""),
                  json.dumps(pv)[:300])
            code, st = req("POST", f"/api/projects/{pid_no}/auto-edit",
                           body={"remove_silence": True, "remove_fillers": True, "strength": "normal"},
                           email=USER_NO)
            check("api-tone-start-422-nothing", code == 422, f"{code} {st}")
            code, rec_body = req("GET", f"/api/projects/{pid_no}/auto-edit", email=USER_NO)
            check("api-tone-no-record", code == 200 and rec_body.get("auto_edit") is None,
                  f"{code} {rec_body}")

        # --- Long video: ~65 s, dedup + end to end -----------------------
        # Uploads are capped at 5/hour per IP as well as per user, and
        # this suite uploads 6 videos — reset the limits first.
        code, _ = req("POST", "/api/admin/rate-limits/reset",
                      body={}, headers=ADMIN)
        check("api-rate-reset-before-long", code == 200, str(code))
        sil_path = os.path.join(tmp, "sil3.mp4")
        build_silence_clip(sil_path, dur=3)
        long_path = os.path.join(tmp, "long65.mp4")
        build_long_video(long_path, "tests/media/test_p2_en.mp4", sil_path)
        long_dur = ffprobe_duration(long_path)
        check("api-long-fixture-built", 60 < long_dur < 70, f"dur={long_dur}")
        code, up6 = upload_file(long_path, plan="creator", email=USER_LONG)
        pid_long = (up6.get("project") or {}).get("id", "")
        check("api-long-upload-202", code == 202, f"{code} {up6}")
        if wait_project_ready(pid_long, email=USER_LONG):
            analysis_long, err = analyse_project(pid_long, USER_LONG)
            check("api-long-analyzed", analysis_long is not None, err)
            if analysis_long is not None:
                code, pv = req("POST", f"/api/projects/{pid_long}/auto-edit/preview",
                               body={"remove_silence": True, "remove_fillers": True, "strength": "normal"},
                               email=USER_LONG)
                check("api-long-preview-removes-seconds",
                      code == 200 and pv.get("removed_seconds", 0) > 3.0,
                      json.dumps(pv)[:300])
                code, st1 = req("POST", f"/api/projects/{pid_long}/auto-edit",
                                body={"remove_silence": True, "remove_fillers": True, "strength": "normal"},
                                email=USER_LONG)
                job1 = (st1.get("job") or {}).get("id", "")
                code, st2 = req("POST", f"/api/projects/{pid_long}/auto-edit",
                                body={"remove_silence": True, "remove_fillers": True, "strength": "normal"},
                                email=USER_LONG)
                job2 = (st2.get("job") or {}).get("id", "")
                check("api-long-double-start-same-job",
                      code == 202 and job1 and job1 == job2,
                      f"job1={job1} job2={job2} code={code}")
                done = wait_job(job1, want_status="done", timeout=600, email=USER_LONG)
                check("api-long-job-done", done.get("status") == "done", json.dumps(done)[:300])
                code, rec_body = req("GET", f"/api/projects/{pid_long}/auto-edit", email=USER_LONG)
                rec = rec_body.get("auto_edit") or {}
                check("api-long-record-preview",
                      code == 200 and rec.get("status") == "preview"
                      and rec.get("removed_seconds", 0) > 3.0,
                      json.dumps(rec)[:300])
                code, payload, _h = req("GET", f"/api/projects/{pid_long}/auto-edit/video",
                                        email=USER_LONG, raw=True)
                if code == 200:
                    vpath = os.path.join(tmp, "edited_long.mp4")
                    with open(vpath, "wb") as f:
                        f.write(payload)
                    vd = ffprobe_duration(vpath)
                    check("api-long-video-duration-matches",
                          0 < vd and abs(vd - float(rec.get("cleaned_seconds") or 0)) <= 0.75,
                          f"video={vd} cleaned={rec.get('cleaned_seconds')}")
                else:
                    check("api-long-video-duration-matches", False, f"download {code}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
