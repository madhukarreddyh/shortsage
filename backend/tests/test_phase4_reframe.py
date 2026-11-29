"""Phase 4 — smart reframe tests (tracking engine + API + render).

Stdlib + OpenCV/Pillow only in-process; starts its own uvicorn on
port 8137 with every data dir pointed at temp dirs, so no suite
write can ever land in the live backend/data/.

  .venv/bin/python tests/test_phase4_reframe.py
Exits 0 only when every check passes. Prints a line per check.

Test media: ONE public-domain portrait photo each (Wikimedia
Commons, verified "Public domain" licence via the Commons API):
- Barack Obama, official White House portrait by Pete Souza
  (File:President Barack Obama.jpg) — tests/media/obama.jpg
- Joe Biden, presidential portrait (File:Joe Biden presidential
  portrait.jpg) — tests/media/biden.jpg
The suite builds the test videos from them with ffmpeg at runtime
(never committed as binaries):
  (1) one_person  — one face, static, left of frame
  (2) two_person  — two faces side by side
  (3) no_face     — test pattern, no face
  (4) moving      — zoompan pan across the face (face travels)
  (5) scene_cuts  — face left 5s, then face right 5s (one hard cut)
  (6) screen_like — static dense text/UI (a screen recording)
Each has an audio track (tests/media/speech_en.wav, looped) so A/V
sync can be verified.
"""
import hashlib
import http.client
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
MEDIA = os.path.join(HERE, "media")
PORT = 8137
BASE = f"http://127.0.0.1:{PORT}"
ADMIN_EMAIL = "admin@test.com"
ADMIN_PASSWORD = "reframe-admin-test"
ADMIN_TOKEN = "test-admin-token-reframe"
ADMIN = {}
TAG = uuid.uuid4().hex[:8]
PRO = f"phase4reframe-pro-{TAG}@test.com"       # Studio Pro
FREE = f"phase4reframe-free-{TAG}@test.com"     # Starter
CREATOR = f"phase4reframe-creator-{TAG}@test.com"
PROOF_DIR = os.path.expanduser("~/workspace/.tmp/phase4-shots")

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


def req(method, path, body=None, headers=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if not any(k.lower() == "x-user-email" for k in (headers or {})):
        r.add_header("X-User-Email", PRO)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def req_json(method, path, body=None, headers=None, timeout=120):
    code, raw = req(method, path, body, headers, timeout)
    try:
        return code, json.loads(raw or b"{}")
    except Exception:
        return code, {}


def upload_file(path, email):
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        content = f.read()
    ctype = mimetypes.guess_type(path)[0] or "video/mp4"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"plan_slug\"\r\n\r\nstarter\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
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


def wait_project_ready(project_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, proj = req_json("GET", f"/api/projects/{project_id}")
        if code == 200 and proj.get("status") == "ready":
            return proj
        time.sleep(2)
    return {}


def analyze_and_select(project_id, email, clips):
    # Standard quality on purpose (same as test_phase3_publish_scheduler
    # and test_connections): a Pro-plan user defaults to Pro, and on this
    # keyless test server a Pro job pauses as waiting_for_pro
    # (non-terminal), so the wait below would never see "done". This
    # suite tests reframing, not transcription quality.
    code, an = req_json("POST", f"/api/projects/{project_id}/analyze",
                        body={"transcription_quality": "standard"}, headers={"X-User-Email": email})
    assert code == 202, f"analyze {code} {an}"
    st = wait_job(an["job"]["id"], want_status="done")
    if st.get("status") == "failed" and "Transcription timed out" in (st.get("error") or ""):
        code, an2 = req_json("POST", f"/api/projects/{project_id}/analyze",
                             body={"transcription_quality": "standard"}, headers={"X-User-Email": email})
        assert code == 202, f"analyze retry {code} {an2}"
        st = wait_job(an2["job"]["id"], want_status="done")
    assert st.get("status") == "done", f"analysis job {st}"
    code, body = req_json("PATCH", f"/api/projects/{project_id}/highlights",
                          body={"selected": clips}, headers={"X-User-Email": email})
    assert code == 200, f"highlights {code} {body}"
    return body


def render_project(project_id, email, timeout=300):
    code, rn = req_json("POST", f"/api/projects/{project_id}/render", body={},
                        headers={"X-User-Email": email})
    assert code == 202, f"render {code} {rn}"
    st = wait_job(rn["job"]["id"], want_status="done", timeout=timeout)
    assert st.get("status") == "done", f"render job {st}"
    code, body = req_json("GET", f"/api/projects/{project_id}/clips",
                          headers={"X-User-Email": email})
    clips = body.get("clips", [])
    assert code == 200 and len(clips) >= 1, f"clips {code} {body}"
    return clips[-1]


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def probe_summary(path):
    p = ffprobe(path)
    streams = {s.get("codec_type"): s for s in p.get("streams", [])}
    v = streams.get("video", {})
    return (v.get("width"), v.get("height"),
            round(float(p.get("format", {}).get("duration", 0)), 2),
            "audio" in streams)


def grab_frame(video, t, out_png):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(t), "-i", video,
                    "-frames:v", "1", out_png], check=True, timeout=60)


def detect_faces(png_path):
    """[(x, y, w, h)] in image pixels, or None when OpenCV is missing."""
    try:
        import cv2
    except ImportError:
        return None
    img = cv2.imread(png_path)
    if img is None:
        return []
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    clf = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = clf.detectMultiScale(gray, 1.1, 5, minSize=(30, 30))
    return [(int(x), int(y), int(w), int(h)) for x, y, w, h in faces]


def build_media(out_dir):
    """Build the six test videos from the public-domain portraits."""
    os.makedirs(out_dir, exist_ok=True)
    wav = os.path.join(MEDIA, "speech_en.wav")
    obama = os.path.join(MEDIA, "obama.jpg")
    biden = os.path.join(MEDIA, "biden.jpg")
    assert os.path.exists(obama) and os.path.exists(biden), "portrait photos missing from tests/media"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", obama, "-vf", "scale=-2:1080",
                    "-frames:v", "1", os.path.join(out_dir, "obama_h1080.png")], check=True, timeout=120)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", biden, "-vf", "scale=-2:1080",
                    "-frames:v", "1", os.path.join(out_dir, "biden_h1080.png")], check=True, timeout=120)
    # Screen-like still: dense text/UI on white (a screen recording).
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1920, 1080), "white")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1919, 60], fill=(30, 30, 120))
    for r in range(12):
        y = 100 + r * 78
        d.rectangle([80, y, 1840, y + 46], fill=(235, 235, 235), outline=(120, 120, 120))
        d.rectangle([100, y + 12, 300 + ((r * 137) % 900), y + 34], fill=(90, 90, 90))
        d.rectangle([80, y + 52, 900 + ((r * 211) % 700), y + 58], fill=(180, 180, 180))
    img.save(os.path.join(out_dir, "screen.png"))

    def run(args):
        subprocess.run(["ffmpeg", "-y", "-v", "error"] + args, check=True, timeout=300)

    o, b = os.path.join(out_dir, "obama_h1080.png"), os.path.join(out_dir, "biden_h1080.png")
    # (1) one person, face left
    run(["-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=30:d=10", "-i", o,
         "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v][1:v]overlay=60:0[v]",
         "-map", "[v]", "-map", "2:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "one_person.mp4")])
    # (2) two people side by side
    run(["-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=30:d=10", "-i", o, "-i", b,
         "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v][1:v]overlay=60:0[tmp];[tmp][2:v]overlay=996:0[v]",
         "-map", "[v]", "-map", "3:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "two_person.mp4")])
    # (3) no face
    run(["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=10",
         "-stream_loop", "-1", "-i", wav,
         "-map", "0:v", "-map", "1:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "no_face.mp4")])
    # (4) moving camera — zoompan pan across the portrait
    run(["-loop", "1", "-i", obama, "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v]zoompan=z=1.5:d=300:x='(iw-iw/zoom)*on/299':y=0:s=1920x1080:fps=30[v]",
         "-map", "[v]", "-map", "1:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "moving.mp4")])
    # (5) scene cuts — face left 5s, then face right 5s
    run(["-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=30:d=5", "-i", o,
         "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v][1:v]overlay=60:0[v]",
         "-map", "[v]", "-map", "2:a", "-t", "5",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "cut_a.mp4")])
    run(["-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=30:d=5", "-i", o,
         "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v][1:v]overlay=996:0[v]",
         "-map", "[v]", "-map", "2:a", "-t", "5",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "cut_b.mp4")])
    with open(os.path.join(out_dir, "cuts.txt"), "w") as f:
        f.write("file 'cut_a.mp4'\nfile 'cut_b.mp4'\n")
    run(["-f", "concat", "-safe", "0", "-i", os.path.join(out_dir, "cuts.txt"),
         "-c", "copy", os.path.join(out_dir, "scene_cuts.mp4")])
    # (6) screen-like
    run(["-loop", "1", "-i", os.path.join(out_dir, "screen.png"),
         "-stream_loop", "-1", "-i", wav,
         "-vf", "scale=1920:1080,fps=30", "-map", "0:v", "-map", "1:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "screen_like.mp4")])
    return {name: os.path.join(out_dir, f"{name}.mp4") for name in
            ("one_person", "two_person", "no_face", "moving", "scene_cuts", "screen_like")}


_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_COUNTRY_DATA_DIR",
    "SHORTSAGE_CREDITS_DATA_DIR", "SHORTSAGE_CUSTOM_AI_DATA_DIR",
    "SHORTSAGE_DEVICES_DATA_DIR", "SHORTSAGE_EMAIL_DATA_DIR",
    "SHORTSAGE_FLAGS_DATA_DIR", "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_PAGES_DATA_DIR",
    "SHORTSAGE_PAYMENTS_DATA_DIR", "SHORTSAGE_RATE_LIMITS_DATA_DIR",
    "SHORTSAGE_RATIOS_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_REFRAMES_DATA_DIR",
    "SHORTSAGE_SOCIAL_DATA_DIR", "SHORTSAGE_STORAGE_SWEEP_DATA_DIR",
    "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR",
    "SHORTSAGE_TURNSTILE_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
    "SHORTSAGE_USER_BANS_DATA_DIR",
]


def main():
    media_dir = tempfile.mkdtemp(prefix="test_phase4reframe_media_")
    data_dir = tempfile.mkdtemp(prefix="test_phase4reframe_data_")
    os.makedirs(PROOF_DIR, exist_ok=True)
    print(f"== media: {media_dir}  data: {data_dir}")
    videos = build_media(media_dir)
    for name, path in videos.items():
        w, h, dur, has_audio = probe_summary(path)
        check(f"media-{name}-built", w == 1920 and h == 1080 and abs(dur - 10.0) < 0.6 and has_audio,
              f"{w}x{h} {dur}s audio={has_audio}")

    # ---- in-process env: the unit tests must not touch live data ----
    shutil.copy(os.path.join(BACKEND, "data", "plans.json"),
                os.path.join(data_dir, "plans.json"))
    os.environ["SHORTSAGE_DATA_DIR"] = data_dir
    os.environ["SHORTSAGE_REFRAMES_DATA_DIR"] = data_dir
    os.environ["SHORTSAGE_PLANS_FILE"] = os.path.join(data_dir, "plans.json")
    os.environ["SHORTSAGE_JOB_TIMINGS_DATA_DIR"] = data_dir
    sys.path.insert(0, BACKEND)
    from app import plans as plans_mod
    from app import ratios as ratios_mod
    from app import reframe as reframe_mod
    from app import render as render_mod

    print("== unit: plan flag ==")
    flags = {p.slug: p.face_tracking_enabled for p in plans_mod.load_all_plans()}
    check("plan-flag-values", flags.get("starter") is False and flags.get("creator") is False
          and flags.get("studio-pro") is True and flags.get("enterprise") is True, str(flags))
    check("plan-flag-public", "face_tracking_enabled" in
          json.dumps(plans_mod.get_plan("studio-pro").model_dump(mode="json")))

    print("== unit: tracking engine ==")
    analyses = {}
    for name in ("one_person", "two_person", "no_face", "moving", "scene_cuts", "screen_like"):
        analyses[name] = reframe_mod.analyze_framing(videos[name], 0, 10)
    a1 = analyses["one_person"]
    check("engine-one-face-ratio", a1["face_ratio"] == 1.0 and a1["frames_with_face"] == a1["frames_checked"] > 0,
          json.dumps({k: a1[k] for k in ("frames_checked", "frames_with_face")}))
    check("engine-one-centre", abs(a1["keyframes"][0]["center_x"] - 0.254) < 0.05,
          json.dumps(a1["keyframes"]))
    check("engine-one-recommends-track", a1["recommended_mode"] == "face_track" and a1["fallback"] is None)
    check("engine-one-keyframes-capped", 1 <= len(a1["keyframes"]) <= 12
          and all(a1["keyframes"][i]["t"] < a1["keyframes"][i + 1]["t"] for i in range(len(a1["keyframes"]) - 1)),
          json.dumps(a1["keyframes"]))
    check("engine-one-content", a1["content_type"] == "talking-head")
    check("engine-one-seconds-logged", a1["analysis_seconds"] > 0 and a1["seconds_per_video_minute"] > 0,
          f"{a1['analysis_seconds']}s {a1['seconds_per_video_minute']}s/min")
    check("engine-one-not-truncated", a1["truncated"] is False)
    check("engine-speaker-not-faked", a1["speaker_available"] is True and a1["speaker_preferred"] is False
          and "lip tracking" in a1["speaker_note"], a1["speaker_note"])
    a2 = analyses["two_person"]
    check("engine-two-suggested", a2["two_person"] is True and a2["two_person_suggested"] is True
          and a2["recommended_mode"] == "two_person", json.dumps(a2.get("two_person_centres")))
    check("engine-two-centres", a2["two_person_centres"] is not None
          and abs(a2["two_person_centres"]["a"] - 0.25) < 0.06
          and abs(a2["two_person_centres"]["b"] - 0.74) < 0.06, json.dumps(a2.get("two_person_centres")))
    a3 = analyses["no_face"]
    check("engine-noface-fallback", a3["fallback"] == "center" and a3["face_ratio"] == 0.0
          and a3["fallback_reason"] and a3["recommended_mode"] == "center",
          json.dumps({k: a3[k] for k in ("fallback", "fallback_reason", "recommended_mode")}))
    a4 = analyses["moving"]
    check("engine-moving-tracked", a4["face_ratio"] == 1.0 and a4["fallback"] is None)
    kfs = a4["keyframes"]
    check("engine-moving-travels", kfs[0]["center_x"] > 0.55 and kfs[-1]["center_x"] < 0.3,
          json.dumps(kfs))
    pan_ok = True
    worst = 0.0
    for p, q in zip(kfs, kfs[1:]):
        rate = abs(q["center_x"] - p["center_x"]) / max(q["t"] - p["t"], 1e-6)
        worst = max(worst, rate)
        if rate > reframe_mod.MAX_PAN_SPEED + 0.02:
            pan_ok = False
    check("engine-pan-speed", pan_ok, f"worst {worst:.3f}/s, cap {reframe_mod.MAX_PAN_SPEED}")
    check("engine-moving-no-false-cut", a4["cuts"] == [], json.dumps(a4["cuts"]))
    a5 = analyses["scene_cuts"]
    check("engine-cut-detected", len(a5["cuts"]) == 1 and abs(a5["cuts"][0] - 5.0) < 0.6,
          json.dumps(a5["cuts"]))
    before = [k for k in a5["keyframes"] if k["t"] < 5.0]
    after = [k for k in a5["keyframes"] if k["t"] >= 5.0]
    check("engine-cut-resets-track", before and after
          and abs(before[-1]["center_x"] - 0.25) < 0.06
          and abs(after[0]["center_x"] - 0.74) < 0.06, json.dumps(a5["keyframes"]))
    a6 = analyses["screen_like"]
    check("engine-screen-content", a6["content_type"] == "screen"
          and a6["recommended_mode"] == "fit_blur" and a6["face_ratio"] == 0.0,
          json.dumps({k: a6[k] for k in ("content_type", "recommended_mode", "mean_edge_density")}))

    print("== unit: crop always inside the frame ==")
    r916 = ratios_mod.get_ratio("9:16")
    inside_ok = True
    for name, a in analyses.items():
        spec = {"mode": a["recommended_mode"], "keyframes": a["keyframes"],
                "two_person": bool(a.get("two_person"))}
        for t in (0.0, 2.0, 5.0, 8.0, 9.9):
            for box in reframe_mod.crop_boxes_at(spec, 1920, 1080, r916, t):
                if not (0 <= box["x"] and 0 <= box["y"] and box["x"] + box["w"] <= 1920
                        and box["y"] + box["h"] <= 1080 and box["w"] > 0 and box["h"] > 0):
                    inside_ok = False
    check("crop-inside-frame", inside_ok)

    print("== unit: spec validation ==")
    pro_plan = plans_mod.get_plan("studio-pro")
    free_plan = plans_mod.get_plan("starter")
    clip = {"id": "clip_unit", "duration_sec": 10.0, "start": 0.0, "end": 10.0}
    try:
        reframe_mod.validate_spec({"mode": "face_track", "keyframes": a1["keyframes"]}, clip, free_plan)
        check("validate-free-face-track-422", False, "no error raised")
    except ValueError as e:
        check("validate-free-face-track-422", "Studio Pro" in str(e), str(e))
    try:
        reframe_mod.validate_spec({"mode": "face_track", "keyframes": a1["keyframes"]}, clip,
                                  plans_mod.get_plan("creator"))
        check("validate-creator-face-track-422", False, "no error raised")
    except ValueError as e:
        check("validate-creator-face-track-422", "Studio Pro" in str(e), str(e))
    ok_spec = reframe_mod.validate_spec({"mode": "face_track", "keyframes": a1["keyframes"]}, clip, pro_plan)
    check("validate-pro-face-track-ok", ok_spec["mode"] == "face_track" and len(ok_spec["keyframes"]) > 0)
    for bad, name in (
            ({"mode": "nope"}, "validate-bad-mode"),
            ({"mode": "manual", "manual_center_x": 1.5, "manual_center_y": 0.5}, "validate-manual-range"),
            ({"mode": "manual"}, "validate-manual-needs-centre"),
            ({"mode": "face_track", "keyframes": [{"t": 5.0, "center_x": 0.5}, {"t": 2.0, "center_x": 0.5}]},
             "validate-keyframes-order"),
            ({"mode": "face_track", "keyframes": [{"t": 99.0, "center_x": 0.5}]},
             "validate-keyframes-outside"),
    ):
        try:
            reframe_mod.validate_spec(bad, clip, pro_plan)
            check(name, False, "no error raised")
        except ValueError:
            check(name, True)
    man = reframe_mod.validate_spec({"mode": "manual", "manual_center_x": 0.25,
                                     "manual_center_y": 0.5}, clip, free_plan)
    check("validate-manual-free-ok", man["mode"] == "manual" and man["manual_center_x"] == 0.25)

    print("== unit: filter builders ==")
    pref, final = reframe_mod.build_video_prefix(
        {"mode": "face_track", "keyframes": a1["keyframes"]}, 1920, 1080, r916, 1080, 1920)
    check("filter-tracked-time-varying", "crop=" in pref and "if(lt(t," in pref and pref.endswith("[vr]"),
          pref[:160])
    check("filter-tracked-not-final", final is False)
    pref2, final2 = reframe_mod.build_video_prefix({"mode": "fit_blur"}, 1920, 1080, r916, 1080, 1920)
    check("filter-fit-blur", "boxblur" in pref2 and "overlay" in pref2 and final2 is True, pref2[:160])
    pref3, final3 = reframe_mod.build_video_prefix(
        {"mode": "two_person", "keyframes": a2["keyframes"]}, 1920, 1080, r916, 1080, 1920)
    check("filter-two-person", "vstack" in pref3 and final3 is True, pref3[:160])

    print("== unit: direct renders ==")
    segs = [{"start": 0.0, "end": 10.0, "text": "Hello and welcome."}]
    tmp = tempfile.mkdtemp(prefix="test_phase4reframe_render_")
    spec_track = {"mode": "face_track", "keyframes": a4["keyframes"], "two_person": False,
                  "tracked": True, "fallback": None, "fallback_reason": "", "analysis": a4}
    f = render_mod.render_clip(videos["moving"], {"start": 0.0, "end": 10.0, "title": "t"}, r916,
                               "creator", "en", segs, f"{tmp}/tracked.mp4", f"{tmp}/tracked.ass",
                               reframe=spec_track)
    check("render-tracked-facts", f["width"] == 1080 and f["height"] == 1920
          and abs(f["duration_sec"] - 10.0) < 0.6 and f["has_audio"] is True
          and f["reframe_mode"] == "face_track", json.dumps(f))
    check("render-tracked-probe", probe_summary(f"{tmp}/tracked.mp4") == (1080, 1920, 10.0, True),
          str(probe_summary(f"{tmp}/tracked.mp4")))
    faces_ok = True
    for t in (1, 9):
        grab_frame(f"{tmp}/tracked.mp4", t, f"{tmp}/tracked_{t}.png")
        faces = detect_faces(f"{tmp}/tracked_{t}.png")
        if faces is None:
            check("render-tracked-face-visible", False, "OpenCV missing in test process")
            faces_ok = False
            break
        if not faces or not any(0.3 < (x + w / 2) / 1080 < 0.7 for x, y, w, h in faces):
            faces_ok = False
    check("render-tracked-face-visible", faces_ok)
    # Centre crop of the same moving clip loses the face at the ends.
    spec_centre = {"mode": "center", "keyframes": [], "two_person": False,
                   "tracked": False, "fallback": None, "fallback_reason": "", "analysis": None}
    render_mod.render_clip(videos["moving"], {"start": 0.0, "end": 10.0, "title": "t"}, r916,
                           "creator", "en", segs, f"{tmp}/centre.mp4", f"{tmp}/centre.ass",
                           reframe=spec_centre)
    grab_frame(f"{tmp}/centre.mp4", 9, f"{tmp}/centre_9.png")
    centre_faces = detect_faces(f"{tmp}/centre_9.png")
    check("render-centre-misses-face", centre_faces is not None and len(centre_faces) == 0,
          f"faces={centre_faces}")
    # No-spec render keeps the exact old behaviour (median centre).
    f_old = render_mod.render_clip(videos["one_person"], {"start": 0.0, "end": 10.0, "title": "t"},
                                   r916, "creator", "en", segs, f"{tmp}/old.mp4", f"{tmp}/old.ass")
    check("render-no-spec-old-behaviour", f_old["reframe_mode"] is None and f_old["width"] == 1080
          and f_old["height"] == 1920 and abs(f_old["duration_sec"] - 10.0) < 0.6,
          json.dumps({k: f_old.get(k) for k in ("width", "height", "face_center_x", "face_found")}))
    # fit_blur + two_person direct renders.
    f_fit = render_mod.render_clip(videos["screen_like"], {"start": 0.0, "end": 10.0, "title": "t"},
                                   r916, "creator", "en", segs, f"{tmp}/fit.mp4", f"{tmp}/fit.ass",
                                   reframe={"mode": "fit_blur", "keyframes": [], "two_person": False,
                                            "tracked": False, "fallback": "center",
                                            "fallback_reason": "screen", "analysis": a6})
    check("render-fit-blur", f_fit["width"] == 1080 and f_fit["height"] == 1920
          and abs(f_fit["duration_sec"] - 10.0) < 0.6 and f_fit["has_audio"] is True
          and f_fit["reframe_mode"] == "fit_blur", json.dumps(f_fit))
    check("render-fit-blur-probe", probe_summary(f"{tmp}/fit.mp4") == (1080, 1920, 10.0, True))
    f_two = render_mod.render_clip(videos["two_person"], {"start": 0.0, "end": 10.0, "title": "t"},
                                   r916, "creator", "en", segs, f"{tmp}/two.mp4", f"{tmp}/two.ass",
                                   reframe={"mode": "two_person", "keyframes": a2["keyframes"],
                                            "two_person": True, "tracked": True, "fallback": None,
                                            "fallback_reason": "", "analysis": a2})
    check("render-two-person", f_two["width"] == 1080 and f_two["height"] == 1920
          and abs(f_two["duration_sec"] - 10.0) < 0.6 and f_two["has_audio"] is True
          and f_two["reframe_mode"] == "two_person", json.dumps(f_two))
    grab_frame(f"{tmp}/two.mp4", 5, f"{tmp}/two_5.png")
    try:
        import cv2
        img = cv2.imread(f"{tmp}/two_5.png")
        top = detect_faces(f"{tmp}/two_5.png")
        # Split halves and detect per half (top = face A, bottom = face B).
        cv2.imwrite(f"{tmp}/two_top.png", img[:960])
        cv2.imwrite(f"{tmp}/two_bot.png", img[960:])
        top_faces = detect_faces(f"{tmp}/two_top.png")
        bot_faces = detect_faces(f"{tmp}/two_bot.png")
        check("render-two-person-both-faces", bool(top_faces) and bool(bot_faces),
              f"top={top_faces} bot={bot_faces}")
    except ImportError:
        check("render-two-person-both-faces", False, "OpenCV missing in test process")
    # Proof shots from the direct renders.
    shutil.copy(f"{tmp}/centre_9.png", os.path.join(PROOF_DIR, "centre-crop-frame.png"))
    shutil.copy(f"{tmp}/tracked_9.png", os.path.join(PROOF_DIR, "tracked-frame.png"))
    shutil.copy(f"{tmp}/two_5.png", os.path.join(PROOF_DIR, "two-person-frame.png"))
    grab_frame(f"{tmp}/fit.mp4", 2, os.path.join(PROOF_DIR, "fit-blur-frame.png"))

    print("== api: fresh server on :8137 ==")
    env = dict(os.environ, ADMIN_TOKEN=ADMIN_TOKEN, SUPABASE_URL="",
               SUPABASE_ANON_KEY="", SUPABASE_SERVICE_KEY="")
    for var in _DATA_DIR_VARS:
        env[var] = data_dir
    env["SHORTSAGE_UPLOADS_DIR"] = os.path.join(data_dir, "uploads")
    env["SHORTSAGE_PLANS_FILE"] = os.path.join(data_dir, "plans.json")
    env["SHORTSAGE_ADMIN_CREDENTIALS_JSON"] = _admin_credential_json()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=BACKEND, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                code, _ = req_json("GET", "/api/health")
                if code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        check("admin-login-cookie", admin_login())
        code, _ = req_json("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        check("api-rate-reset", code == 200, str(code))
        code, plans = req_json("GET", "/api/plans")
        by_slug = {p["slug"]: p for p in plans} if code == 200 else {}
        check("api-plans-flag-exposed", code == 200
              and by_slug.get("starter", {}).get("face_tracking_enabled") is False
              and by_slug.get("creator", {}).get("face_tracking_enabled") is False
              and by_slug.get("studio-pro", {}).get("face_tracking_enabled") is True
              and by_slug.get("enterprise", {}).get("face_tracking_enabled") is True,
              json.dumps({k: v.get("face_tracking_enabled") for k, v in by_slug.items()}))
        # Plans for the gate checks: PRO -> studio-pro, CREATOR -> creator.
        code, _ = req_json("POST", f"/api/admin/users/{PRO}/plan",
                           body={"plan_slug": "studio-pro", "billing": "monthly"}, headers=ADMIN)
        check("api-set-pro-plan", code == 200, f"{code}")
        code, _ = req_json("POST", f"/api/admin/users/{CREATOR}/plan",
                           body={"plan_slug": "creator", "billing": "monthly"}, headers=ADMIN)
        check("api-set-creator-plan", code == 200, f"{code}")

        def project_for(video, email, title):
            code, up = upload_file(video, email)
            assert code == 202, f"upload {code} {up}"
            pid = up["project"]["id"]
            wait_project_ready(pid)
            analyze_and_select(pid, email, [{"start": 0, "end": 10, "title": title}])
            return pid, render_project(pid, email)

        # --- P1: one person (Studio Pro) — full reframe flow. ---
        pid1, clip1 = project_for(videos["one_person"], PRO, "One person")
        cid1 = clip1["id"]
        code, spec = req_json("GET", f"/api/clips/{cid1}/reframe", headers={"X-User-Email": PRO})
        check("api-reframe-default", code == 200 and spec.get("mode") == "center"
              and spec.get("keyframes") == [] and spec.get("plan_face_tracking") is True,
              f"{code} {spec}")
        code, body = req_json("POST", f"/api/clips/{cid1}/reframe",
                              body={"mode": "manual", "manual_center_x": 0.25, "manual_center_y": 0.5},
                              headers={"X-User-Email": PRO})
        check("api-reframe-manual-save", code == 200 and body.get("manual_center_x") == 0.25, f"{code} {body}")
        code, spec = req_json("GET", f"/api/clips/{cid1}/reframe", headers={"X-User-Email": PRO})
        check("api-reframe-manual-roundtrip", code == 200 and spec.get("mode") == "manual"
              and spec.get("manual_center_x") == 0.25, f"{code} {spec}")
        # Plan gate via the API — each user on their OWN clip
        # (another user's clip is a 403 before any plan check).
        _, clip_free = project_for(videos["one_person"], FREE, "Free gate")
        # Step 3b: the DEFAULT render for a non-entitled (Free) user
        # stays the old static render — reframe_mode stays None.
        check("api-default-render-static-free", clip_free.get("reframe_mode") is None,
              f"reframe_mode={clip_free.get('reframe_mode')}")
        _, clip_creator = project_for(videos["one_person"], CREATOR, "Creator gate")
        code, body = req_json("POST", f"/api/clips/{clip_free['id']}/reframe",
                              body={"mode": "face_track", "keyframes": a1["keyframes"]},
                              headers={"X-User-Email": FREE})
        check("api-gate-free-422", code == 422 and "Studio Pro" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{clip_creator['id']}/reframe",
                              body={"mode": "face_track", "keyframes": a1["keyframes"]},
                              headers={"X-User-Email": CREATOR})
        check("api-gate-creator-422", code == 422 and "Studio Pro" in str(body.get("detail", "")), f"{code} {body}")
        code, body = req_json("POST", f"/api/clips/{cid1}/reframe",
                              body={"mode": "face_track", "keyframes": a1["keyframes"]},
                              headers={"X-User-Email": PRO})
        check("api-gate-pro-200", code == 200 and body.get("mode") == "face_track", f"{code} {body}")
        # Uploads are 5/hour per IP (rate_limits.py) and the suite
        # needs 7 in total (P1 + 2 gate projects + P2–P5): reset the
        # counters between sections, the documented test hook.
        code, _ = req_json("POST", "/api/admin/rate-limits/reset", body={}, headers=ADMIN)
        check("api-rate-reset-mid", code == 200, str(code))
        code, body = req_json("POST", f"/api/clips/{cid1}/reframe",
                              body={"mode": "manual", "manual_center_x": 1.5, "manual_center_y": 0.5},
                              headers={"X-User-Email": PRO})
        check("api-manual-range-422", code == 422, f"{code} {body}")
        code, body = req_json("GET", f"/api/clips/{cid1}/reframe", headers={"X-User-Email": "other@test.com"})
        check("api-reframe-ownership-403", code == 403, f"{code} {body}")
        code, body = req_json("GET", "/api/clips/nope/reframe", headers={"X-User-Email": PRO})
        check("api-reframe-unknown-404", code == 404, f"{code} {body}")
        # Analyze (real progress job) + spec after.
        code, an = req_json("POST", f"/api/clips/{cid1}/reframe/analyze", body={},
                            headers={"X-User-Email": PRO})
        check("api-analyze-202", code == 202 and an.get("job", {}).get("kind") == "reframe_analyze",
              f"{code} {an}")
        job_id1 = an["job"]["id"]
        st = wait_job(job_id1, want_status="done")
        check("api-analyze-done", st.get("status") == "done", json.dumps(st)[:300])
        code, spec = req_json("GET", f"/api/clips/{cid1}/reframe", headers={"X-User-Email": PRO})
        analysis = spec.get("analysis") or {}
        check("api-analyze-spec", code == 200 and spec.get("mode") == "face_track"
              and spec.get("tracked") is True and spec.get("fallback") is None
              and len(spec.get("keyframes") or []) > 0
              and analysis.get("frames_with_face", 0) > 0
              and analysis.get("analysis_seconds", 0) > 0
              and analysis.get("seconds_per_video_minute", 0) > 0,
              json.dumps(spec)[:400])
        # Job timings carry the analysis stage + seconds.
        code, timing = req_json("GET", f"/api/admin/job-timings/{job_id1}", headers=ADMIN)
        stages = timing.get("stages", []) if code == 200 else []
        stage = next((s for s in stages if s.get("stage") == "reframe_analysis"), None)
        check("api-timing-reframe-stage", code == 200 and stage is not None
              and float(stage.get("seconds") or 0) > 0, f"{code} {json.dumps(timing)[:300]}")
        # Render log carries kind=reframe_analysis.
        log_path = os.path.join(data_dir, "render_log.json")
        log_rows = []
        if os.path.exists(log_path):
            log_rows = json.load(open(log_path)).get("rows", [])
        check("api-render-log-analysis", any(r.get("kind") == "reframe_analysis"
              and r.get("clip_id") == cid1 and float(r.get("seconds") or 0) > 0 for r in log_rows),
              f"rows={len(log_rows)}")
        # Preview + preview frame.
        code, pv = req_json("POST", f"/api/clips/{cid1}/reframe/preview", body={},
                            headers={"X-User-Email": PRO})
        check("api-preview-200", code == 200 and pv.get("preview_url", "").endswith("/reframe/preview.mp4")
              and pv.get("width") == 360 and pv.get("height") == 640, f"{code} {pv}")
        code, raw = req("GET", f"/api/clips/{cid1}/reframe/preview.mp4", headers={"X-User-Email": PRO})
        tmp_prev = os.path.join(tmp, "preview.mp4")
        with open(tmp_prev, "wb") as f:
            f.write(raw)
        check("api-preview-file", code == 200 and probe_summary(tmp_prev)[:2] == (360, 640)
              and abs(probe_summary(tmp_prev)[2] - 5.0) < 0.6, f"{code} {probe_summary(tmp_prev)}")
        code, raw = req("GET", f"/api/clips/{cid1}/reframe/preview-frame?t=2",
                        headers={"X-User-Email": PRO})
        frame_path = os.path.join(PROOF_DIR, "preview-frame-box.jpg")
        with open(frame_path, "wb") as f:
            f.write(raw)
        is_jpeg = raw[:2] == b"\xff\xd8"
        try:
            from PIL import Image
            im = Image.open(frame_path)
            frame_ok = is_jpeg and im.size == (1920, 1080)
        except Exception:
            frame_ok = False
        check("api-preview-frame", code == 200 and frame_ok, f"{code} len={len(raw)}")
        # No-retranscribe proof: analysis file byte-identical across the re-render.
        analysis_file = os.path.join(data_dir, "analysis", f"{pid1}.json")
        before_bytes = open(analysis_file, "rb").read()
        code, rr = req_json("POST", f"/api/clips/{cid1}/reframe/render", body={},
                            headers={"X-User-Email": PRO})
        check("api-reframe-render-202", code == 202 and rr.get("job", {}).get("kind") == "reframe_render",
              f"{code} {rr}")
        st = wait_job(rr["job"]["id"], want_status="done")
        check("api-reframe-render-done", st.get("status") == "done", json.dumps(st)[:300])
        after_bytes = open(analysis_file, "rb").read()
        check("api-rerender-no-retranscribe", before_bytes == after_bytes,
              f"before={len(before_bytes)} after={len(after_bytes)}")
        code, body = req_json("GET", f"/api/projects/{pid1}/clips", headers={"X-User-Email": PRO})
        clip1b = next((c for c in body.get("clips", []) if c["id"] == cid1), {})
        check("api-clip-reframe-recorded", clip1b.get("reframe_mode") == "face_track"
              and clip1b.get("reframe_fallback") is None and clip1b.get("reframed") is True,
              json.dumps(clip1b))
        check("api-rerender-same-clip", len(body.get("clips", [])) == 1
              and clip1b.get("video_url") == clip1.get("video_url"), json.dumps(body)[:200])
        code, raw = req("GET", f"/api/clips/{cid1}/download", headers={"X-User-Email": PRO})
        tmp_dl = os.path.join(tmp, "rerendered.mp4")
        with open(tmp_dl, "wb") as f:
            f.write(raw)
        check("api-rerendered-output", code == 200 and probe_summary(tmp_dl) == (1080, 1920, 10.0, True),
              f"{code} {probe_summary(tmp_dl)}")
        grab_frame(tmp_dl, 2, os.path.join(tmp, "rerendered_2.png"))
        faces = detect_faces(os.path.join(tmp, "rerendered_2.png"))
        check("api-rerendered-face-visible", faces is not None and len(faces) >= 1
              and any(0.3 < (x + w / 2) / 1080 < 0.7 for x, y, w, h in faces), f"faces={faces}")

        # --- P2: two people — suggestion + stacked render. ---
        pid2, clip2 = project_for(videos["two_person"], PRO, "Two people")
        cid2 = clip2["id"]
        code, an = req_json("POST", f"/api/clips/{cid2}/reframe/analyze", body={},
                            headers={"X-User-Email": PRO})
        assert code == 202, f"two analyze {code} {an}"
        st = wait_job(an["job"]["id"], want_status="done")
        check("api-two-analyze-done", st.get("status") == "done", json.dumps(st)[:200])
        code, spec = req_json("GET", f"/api/clips/{cid2}/reframe", headers={"X-User-Email": PRO})
        check("api-two-suggested", code == 200 and spec.get("two_person") is True
              and spec.get("mode") == "two_person"
              and (spec.get("analysis") or {}).get("two_person_suggested") is True,
              json.dumps(spec)[:300])
        code, rr = req_json("POST", f"/api/clips/{cid2}/reframe/render", body={},
                            headers={"X-User-Email": PRO})
        check("api-two-render-202", code == 202, f"{code} {rr}")
        st = wait_job(rr["job"]["id"], want_status="done")
        check("api-two-render-done", st.get("status") == "done", json.dumps(st)[:200])
        code, raw = req("GET", f"/api/clips/{cid2}/download", headers={"X-User-Email": PRO})
        tmp_two = os.path.join(tmp, "two_api.mp4")
        with open(tmp_two, "wb") as f:
            f.write(raw)
        check("api-two-output", code == 200 and probe_summary(tmp_two) == (1080, 1920, 10.0, True),
              f"{code} {probe_summary(tmp_two)}")

        # --- P3: no face — fallback recorded + stored. ---
        pid3, clip3 = project_for(videos["no_face"], PRO, "No face")
        cid3 = clip3["id"]
        code, an = req_json("POST", f"/api/clips/{cid3}/reframe/analyze", body={},
                            headers={"X-User-Email": PRO})
        assert code == 202, f"noface analyze {code} {an}"
        st = wait_job(an["job"]["id"], want_status="done")
        check("api-noface-analyze-done", st.get("status") == "done", json.dumps(st)[:200])
        code, spec = req_json("GET", f"/api/clips/{cid3}/reframe", headers={"X-User-Email": PRO})
        check("api-noface-fallback-stored", code == 200 and spec.get("fallback") == "center"
              and spec.get("fallback_reason") and spec.get("mode") == "center"
              and spec.get("tracked") is False, json.dumps(spec)[:300])

        # --- P4: screen-like — fit_blur recommendation + render. ---
        pid4, clip4 = project_for(videos["screen_like"], PRO, "Screen")
        cid4 = clip4["id"]
        code, an = req_json("POST", f"/api/clips/{cid4}/reframe/analyze", body={},
                            headers={"X-User-Email": PRO})
        assert code == 202, f"screen analyze {code} {an}"
        st = wait_job(an["job"]["id"], want_status="done")
        check("api-screen-analyze-done", st.get("status") == "done", json.dumps(st)[:200])
        code, spec = req_json("GET", f"/api/clips/{cid4}/reframe", headers={"X-User-Email": PRO})
        check("api-screen-fit-blur", code == 200 and spec.get("mode") == "fit_blur"
              and (spec.get("analysis") or {}).get("content_type") == "screen",
              json.dumps(spec)[:300])
        code, rr = req_json("POST", f"/api/clips/{cid4}/reframe/render", body={},
                            headers={"X-User-Email": PRO})
        check("api-screen-render-202", code == 202, f"{code} {rr}")
        st = wait_job(rr["job"]["id"], want_status="done")
        check("api-screen-render-done", st.get("status") == "done", json.dumps(st)[:200])
        code, raw = req("GET", f"/api/clips/{cid4}/download", headers={"X-User-Email": PRO})
        tmp_fit = os.path.join(tmp, "fit_api.mp4")
        with open(tmp_fit, "wb") as f:
            f.write(raw)
        check("api-screen-output", code == 200 and probe_summary(tmp_fit) == (1080, 1920, 10.0, True),
              f"{code} {probe_summary(tmp_fit)}")

        # --- P5: moving camera — tracked re-render follows the face. ---
        pid5, clip5 = project_for(videos["moving"], PRO, "Moving")
        cid5 = clip5["id"]
        # Step 3b: the DEFAULT render for an entitled (Studio Pro)
        # user already used tracking — no explicit reframe spec was
        # set for this clip.
        check("api-default-render-tracked-pro", clip5.get("reframe_mode") == "face_track",
              f"reframe_mode={clip5.get('reframe_mode')}")
        code, an = req_json("POST", f"/api/clips/{cid5}/reframe/analyze", body={},
                            headers={"X-User-Email": PRO})
        assert code == 202, f"moving analyze {code} {an}"
        st = wait_job(an["job"]["id"], want_status="done")
        check("api-moving-analyze-done", st.get("status") == "done", json.dumps(st)[:200])
        code, rr = req_json("POST", f"/api/clips/{cid5}/reframe/render", body={},
                            headers={"X-User-Email": PRO})
        check("api-moving-render-202", code == 202, f"{code} {rr}")
        st = wait_job(rr["job"]["id"], want_status="done")
        check("api-moving-render-done", st.get("status") == "done", json.dumps(st)[:200])
        code, raw = req("GET", f"/api/clips/{cid5}/download", headers={"X-User-Email": PRO})
        tmp_mov = os.path.join(tmp, "moving_api.mp4")
        with open(tmp_mov, "wb") as f:
            f.write(raw)
        check("api-moving-output", code == 200 and probe_summary(tmp_mov) == (1080, 1920, 10.0, True),
              f"{code} {probe_summary(tmp_mov)}")
        faces_both = True
        for t in (1, 9):
            grab_frame(tmp_mov, t, os.path.join(tmp, f"moving_api_{t}.png"))
            faces = detect_faces(os.path.join(tmp, f"moving_api_{t}.png"))
            if faces is None or not faces:
                faces_both = False
        check("api-moving-face-followed", faces_both)

        # --- Admin accuracy page data. ---
        code, acc = req_json("GET", "/api/admin/reframe/accuracy", headers=ADMIN)
        rows = acc.get("rows", []) if code == 200 else []
        check("api-accuracy-200", code == 200 and len(rows) >= 5
              and acc.get("summary", {}).get("analysed_clips", 0) >= 5
              and acc.get("summary", {}).get("fallback_rate", 0) > 0,
              f"{code} {json.dumps(acc.get('summary'))}")
        row1 = next((r for r in rows if r.get("clip_id") == cid1), {})
        check("api-accuracy-row", row1.get("frames_checked", 0) > 0
              and row1.get("frames_with_face", 0) > 0
              and row1.get("analysis_seconds", 0) > 0
              and row1.get("seconds_per_video_minute", 0) > 0
              and row1.get("render_seconds", 0) >= 0
              and len(row1.get("sample_frames", [])) > 0
              and row1["sample_frames"][0].get("preview_frame_url", "").startswith("/api/clips/"),
              json.dumps(row1)[:400])
        code, _ = req_json("GET", "/api/admin/reframe/accuracy", headers={"X-User-Email": PRO})
        check("api-accuracy-admin-only", code == 401, f"{code}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    print(f"\n== done: {passed} passed, {failed} failed ==")
    print(f"== proof shots: {PROOF_DIR}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
