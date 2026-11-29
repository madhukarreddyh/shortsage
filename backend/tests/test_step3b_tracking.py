"""Step 3b — tracking reframe upgrade tests (Kalman tracker + zoom +
active speaker + object following + default-render gate).

Stdlib + OpenCV/Pillow only in-process; starts NO server and writes
only to temp dirs (every SHORTSAGE_*_DATA_DIR points at a temp dir),
so no suite write can ever land in the live backend/data/.

  .venv/bin/python tests/test_step3b_tracking.py
Exits 0 only when every check passes. Prints a line per check.

Test media: built at runtime from the repo's public-domain portraits
(tests/media/obama.jpg / biden.jpg) plus ffmpeg lavfi sources:
  (1) moving      — zoompan pan across the face (face travels)
  (2) one_person  — one face, static, left of frame
  (3) small_face  — one face, small (600px-wide portrait), left
  (4) object_move — a black square travelling right, no face at all
  (5) no_face     — testsrc2 pattern, no face (must NOT be "followed")
Each has an audio track (tests/media/speech_en.wav, looped) so the
speaker logic sees real speech windows.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
MEDIA = os.path.join(HERE, "media")

FAILURES = []
PASSES = []


def check(name, cond, extra=""):
    if cond:
        PASSES.append(name)
        print(f"  PASS {name} {extra}")
    else:
        FAILURES.append(name)
        print(f"  FAIL {name} {extra}")


def probe_summary(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams",
                        "-show_format", "-of", "json", path],
                       capture_output=True, text=True, timeout=60)
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    return (int(v.get("width", 0)), int(v.get("height", 0)),
            round(float(data.get("format", {}).get("duration", 0)), 2),
            "audio" in [s.get("codec_type") for s in streams])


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
    """Build the five test videos from the public-domain portraits."""
    os.makedirs(out_dir, exist_ok=True)
    wav = os.path.join(MEDIA, "speech_en.wav")
    obama = os.path.join(MEDIA, "obama.jpg")
    assert os.path.exists(obama), "portrait photo missing from tests/media"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", obama, "-vf", "scale=-2:1080",
                    "-frames:v", "1", os.path.join(out_dir, "obama_h1080.png")],
                   check=True, timeout=120)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", obama, "-vf", "scale=600:-2",
                    "-frames:v", "1", os.path.join(out_dir, "obama_w600.png")],
                   check=True, timeout=120)

    def run(args):
        subprocess.run(["ffmpeg", "-y", "-v", "error"] + args, check=True, timeout=300)

    o = os.path.join(out_dir, "obama_h1080.png")
    o6 = os.path.join(out_dir, "obama_w600.png")
    # (1) moving camera — zoompan pan across the portrait
    run(["-loop", "1", "-i", obama, "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v]zoompan=z=1.5:d=300:x='(iw-iw/zoom)*on/299':y=0:s=1920x1080:fps=30[v]",
         "-map", "[v]", "-map", "1:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "moving.mp4")])
    # (2) one person, face left
    run(["-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=30:d=10", "-i", o,
         "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v][1:v]overlay=60:0[v]",
         "-map", "[v]", "-map", "2:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "one_person.mp4")])
    # (3) small face, static, left (portrait 600px wide)
    run(["-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=30:d=10", "-i", o6,
         "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v][1:v]overlay=150:200[v]",
         "-map", "[v]", "-map", "2:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "small_face.mp4")])
    # (4) moving object, no face: black square travelling right.
    # Built with overlay (x='200+4*n'), NOT drawbox: on this FFmpeg
    # 8.1.2 build drawbox x/y are config-time only — `t` evaluates
    # to nothing (0 dark pixels) and `n` is an undefined constant
    # (hard error) — while overlay's x expression takes `n` fine
    # (verified: square at x 324-543 at t=1s, n=30).
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=220x220:d=1",
                    "-frames:v", "1", os.path.join(out_dir, "square.png")],
                   check=True, timeout=120)
    run(["-f", "lavfi", "-i", "color=c=0xdddddd:s=1920x1080:r=30:d=10",
         "-i", os.path.join(out_dir, "square.png"),
         "-stream_loop", "-1", "-i", wav,
         "-filter_complex", "[0:v][1:v]overlay=x='200+4*n':y=440[v]",
         "-map", "[v]", "-map", "2:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "object_move.mp4")])
    # (5) no face: animated test pattern
    run(["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=10",
         "-stream_loop", "-1", "-i", wav,
         "-map", "0:v", "-map", "1:a", "-t", "10",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
         os.path.join(out_dir, "no_face.mp4")])
    return {name: os.path.join(out_dir, f"{name}.mp4") for name in
            ("moving", "one_person", "small_face", "object_move", "no_face")}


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


def _box(cx, cy, w=0.1, h=0.1, kind="face"):
    return {"x": cx - w / 2, "y": cy - h / 2, "w": w, "h": h, "kind": kind}


def main():
    media_dir = tempfile.mkdtemp(prefix="test_step3b_media_")
    data_dir = tempfile.mkdtemp(prefix="test_step3b_data_")
    print(f"== media: {media_dir}  data: {data_dir}")
    videos = build_media(media_dir)
    for name, path in videos.items():
        w, h, dur, has_audio = probe_summary(path)
        check(f"media-{name}-built", w == 1920 and h == 1080 and abs(dur - 10.0) < 0.6 and has_audio,
              f"{w}x{h} {dur}s audio={has_audio}")

    # ---- in-process env: the unit tests must not touch live data ----
    shutil.copy(os.path.join(BACKEND, "data", "plans.json"),
                os.path.join(data_dir, "plans.json"))
    for var in _DATA_DIR_VARS:
        os.environ[var] = data_dir
    os.environ["SHORTSAGE_PLANS_FILE"] = os.path.join(data_dir, "plans.json")
    sys.path.insert(0, BACKEND)
    from app import plans as plans_mod
    from app import ratios as ratios_mod
    from app import reframe as reframe_mod
    from app import render as render_mod
    from app import subscriptions as subscriptions_mod
    from app import tracking as tracking_mod

    print("== unit: Kalman tracker identity ==")
    # Two subjects cross with a y-offset (never the same pixels).
    tr = tracking_mod.MultiObjectTracker()
    ids_a, ids_b = [], []
    for i in range(20):
        t = i * 0.125
        ax = 0.2 + 0.6 * i / 19
        bx = 0.8 - 0.6 * i / 19
        tracks, _ = tr.update([_box(ax, 0.45), _box(bx, 0.55)], t)
        by_id = {x.id: x for x in tracks}
        # id 1 is the first-created track (A's path), id 2 is B's.
        ids_a.append(by_id[1].centre[0])
        ids_b.append(by_id[2].centre[0])
    check("tracker-crossing-keeps-ids", abs(ids_a[-1] - 0.8) < 0.06 and abs(ids_b[-1] - 0.2) < 0.06,
          f"A ends {ids_a[-1]:.3f} (want ~0.8), B ends {ids_b[-1]:.3f} (want ~0.2)")
    check("tracker-crossing-monotonic", all(b > a for a, b in zip(ids_a, ids_a[1:]))
          and all(b < a for a, b in zip(ids_b, ids_b[1:])),
          f"A {ids_a[0]:.2f}->{ids_a[-1]:.2f}, B {ids_b[0]:.2f}->{ids_b[-1]:.2f}")
    # Occlusion: gone 6 samples (0.75s) -> same id on return.
    tr2 = tracking_mod.MultiObjectTracker()
    first_id = None
    for i in range(20):
        t = i * 0.125
        if i < 10 or i >= 16:
            tracks, assign = tr2.update([_box(0.3 + 0.01 * i, 0.5)], t)
            first_id = assign[0] if first_id is None else first_id
            last_id = assign[0]
        else:
            tr2.update([], t)
    check("tracker-occlusion-same-id", first_id == last_id == 1, f"first={first_id} last={last_id}")
    # Gone 16 samples (> 8-sample occlusion window) -> new id.
    tr3 = tracking_mod.MultiObjectTracker()
    for i in range(30):
        t = i * 0.125
        if i < 10 or i >= 26:
            tracks, assign = tr3.update([_box(0.3 + 0.01 * i, 0.5)], t)
            if i == 0:
                old_id = assign[0]
            if i >= 26:
                new_id = assign[0]
        else:
            tr3.update([], t)
    check("tracker-long-absence-new-id", new_id != old_id, f"old={old_id} new={new_id}")
    # Kind separation: a face and an object drift past each other
    # (gradual, trackable movement); the face track follows the
    # face, never the object.
    tr4 = tracking_mod.MultiObjectTracker()
    face_ids = []
    for i in range(10):
        t = i * 0.125
        fx = 0.3 + 0.4 * i / 9
        ox = 0.7 - 0.4 * i / 9
        tracks, assign = tr4.update([_box(fx, 0.5, kind="face"), _box(ox, 0.5, kind="object")], t)
        face_track = next(x for x in tracks if x.kind == "face")
        face_ids.append((face_track.id, round(face_track.centre[0], 2)))
    check("tracker-kind-separation", face_ids[0][0] == face_ids[-1][0]
          and face_ids[0][1] < 0.4 and face_ids[-1][1] > 0.6, str(face_ids))

    print("== unit: active-speaker selection ==")
    tid, conf, why = tracking_mod.select_speaker({1: 0.20, 2: 0.02}, True)
    check("speaker-picks-moving-mouth", tid == 1 and conf > 0, f"track={tid} conf={conf} ({why})")
    check("speaker-needs-speech", tracking_mod.select_speaker({1: 0.20, 2: 0.02}, False)[0] is None)
    check("speaker-needs-margin", tracking_mod.select_speaker({1: 0.09, 2: 0.08}, True)[0] is None)
    check("speaker-needs-energy", tracking_mod.select_speaker({1: 0.05, 2: 0.01}, True)[0] is None)
    tid1, _, _ = tracking_mod.select_speaker({1: 0.15}, True)
    check("speaker-single-face", tid1 == 1)

    print("== unit: dynamic zoom ==")
    check("zoom-small-face", tracking_mod.dynamic_zoom(0.05, 0.316) == 0.5,
          str(tracking_mod.dynamic_zoom(0.05, 0.316)))
    check("zoom-mid-face", abs(tracking_mod.dynamic_zoom(0.094, 0.316) - 0.78) < 0.02,
          str(tracking_mod.dynamic_zoom(0.094, 0.316)))
    check("zoom-large-face", tracking_mod.dynamic_zoom(0.20, 0.316) == 1.0)
    check("zoom-no-subject", tracking_mod.dynamic_zoom(0.0, 0.316) == 1.0)

    print("== unit: moving-object detector (synthetic frames) ==")
    import cv2
    import numpy as np
    det = tracking_mod.MovingObjectDetector()
    found = []
    for i in range(30):
        frame = np.zeros((180, 320), dtype=np.uint8)
        x = 20 + 6 * i
        cv2.rectangle(frame, (x, 60), (x + 40, 120), 255, -1)
        box = det.detect(frame)
        if box is not None:
            found.append((i, round(box["x"] + box["w"] / 2, 3), round(box["w"], 3)))
    check("object-synthetic-found", len(found) >= 10, f"{len(found)} detections: {found[-3:] if found else []}")
    if found:
        last = found[-1]
        check("object-synthetic-position", abs(last[1] - (20 + 6 * 29 + 20) / 320) < 0.1
              and abs(last[2] - 40 / 320) < 0.05, f"centre={last[1]} w={last[2]}")
    det2 = tracking_mod.MovingObjectDetector()
    static = [det2.detect(np.zeros((180, 320), dtype=np.uint8)) for _ in range(20)]
    check("object-static-none", all(b is None for b in static))

    print("== unit: face detector on real frames ==")
    grab_frame(videos["one_person"], 5, f"{media_dir}/one_f5.png")
    faces = detect_faces(f"{media_dir}/one_f5.png")
    check("detector-finds-face", faces is not None and len(faces) >= 1, f"faces={faces}")
    if faces:
        cx = (faces[0][0] + faces[0][2] / 2) / 1920
        check("detector-face-position", 0.18 < cx < 0.34, f"centre_x={cx:.3f}")
    black = np.zeros((1080, 1920, 3), dtype=np.uint8)
    cv2.imwrite(f"{media_dir}/black.png", black)
    check("detector-black-none", detect_faces(f"{media_dir}/black.png") == [])

    print("== e2e: tracking engine on real clips ==")
    analyses = {}
    timings = {}
    for name in ("moving", "one_person", "small_face", "object_move", "no_face"):
        t0 = time.monotonic()
        analyses[name] = reframe_mod.analyze_framing(videos[name], 0, 10)
        timings[name] = round(time.monotonic() - t0, 2)
        print(f"  -- analyze {name}: {timings[name]}s wall, "
              f"{analyses[name]['frames_checked']} checked, "
              f"{analyses[name]['frames_with_face']} with face, "
              f"{analyses[name]['samples']} samples")
    a_mv = analyses["moving"]
    check("engine-moving-dense-sampling", a_mv["frames_checked"] >= 70,
          f"{a_mv['frames_checked']} frames checked at {a_mv['sample_fps']} fps (old engine: 40)")
    check("engine-moving-face-ratio", a_mv["face_ratio"] == 1.0 and a_mv["fallback"] is None)
    kfs = a_mv["keyframes"]
    check("engine-moving-travels", kfs[0]["center_x"] > 0.55 and kfs[-1]["center_x"] < 0.3,
          json.dumps(kfs))
    check("engine-moving-keyframes-have-zoom", all("zoom" in k for k in kfs), json.dumps(kfs))
    # One identity across the whole moving clip (real per-sample ids).
    track_ids = set(a_mv.get("sample_track_ids") or [])
    check("engine-moving-one-identity", len(track_ids) == 1, f"track ids in samples: {track_ids}")
    check("engine-moving-track-summary", len(a_mv["tracks"]) == 1
          and a_mv["tracks"][0]["samples"] >= 60
          and a_mv["tracks"][0]["kind"] == "face", json.dumps(a_mv["tracks"]))
    # Trajectory smoothness: max step between consecutive samples.
    max_step = 0.0
    # (recompute from the stored analysis via a second cheap pass is
    # wasteful; the keyframes bound it — check keyframe steps instead)
    for p, q in zip(kfs, kfs[1:]):
        max_step = max(max_step, abs(q["center_x"] - p["center_x"]) / max(q["t"] - p["t"], 1e-6))
    check("engine-moving-smooth", max_step <= reframe_mod.MAX_PAN_SPEED + 0.02,
          f"worst keyframe rate {max_step:.3f}/s, cap {reframe_mod.MAX_PAN_SPEED}")
    # Tracking error vs an INDEPENDENT measurement: Haar on the source
    # frames at full resolution, compared with the keyframe path.
    errors = []
    for t in (1, 3, 5, 7, 9):
        grab_frame(videos["moving"], t, f"{media_dir}/mv_{t}.png")
        fs = detect_faces(f"{media_dir}/mv_{t}.png")
        if not fs:
            continue
        # Largest face: Haar can also fire a smaller false positive
        # elsewhere in the frame — the subject is the biggest box.
        fx, fy, fw, fh = max(fs, key=lambda b: b[2] * b[3])
        truth = (fx + fw / 2) / 1920
        pred = reframe_mod.centre_at(kfs, float(t))[0]
        errors.append(round(abs(truth - pred), 3))
    mean_err = round(sum(errors) / len(errors), 3) if errors else None
    check("engine-moving-truth-error", len(errors) >= 4 and mean_err is not None and mean_err < 0.08
          and max(errors) < 0.15, f"per-frame errors={errors} mean={mean_err}")
    # Still photo: no mouth movement, so honestly no speaker pick.
    check("engine-moving-no-fake-speaker", a_mv["speaker_preferred"] is False
          and "lip tracking" in a_mv["speaker_note"], a_mv["speaker_note"])
    a1 = analyses["one_person"]
    check("engine-one-centre", abs(a1["keyframes"][0]["center_x"] - 0.254) < 0.05,
          json.dumps(a1["keyframes"]))
    check("engine-one-recommends-track", a1["recommended_mode"] == "face_track" and a1["fallback"] is None)
    a_sm = analyses["small_face"]
    check("engine-small-face-found", a_sm["face_ratio"] == 1.0 and a_sm["fallback"] is None,
          f"ratio={a_sm['face_ratio']}")
    min_zoom = min((k.get("zoom", 1.0) for k in a_sm["keyframes"]), default=1.0)
    check("engine-small-face-zooms-in", min_zoom < 0.9, f"min zoom={min_zoom} keyframes={json.dumps(a_sm['keyframes'])}")
    a_ob = analyses["object_move"]
    check("engine-object-followed", a_ob["object_followed"] is True
          and a_ob["content_type"] == "object" and a_ob["recommended_mode"] == "face_track"
          and a_ob["fallback"] is None,
          json.dumps({k: a_ob.get(k) for k in ("object_followed", "content_type", "recommended_mode", "fallback")}))
    okf = a_ob["keyframes"]
    check("engine-object-travels", okf[0]["center_x"] < 0.35 and okf[-1]["center_x"] > 0.55,
          json.dumps(okf))
    check("engine-object-track-kind", len(a_ob["tracks"]) >= 1
          and a_ob["tracks"][0]["kind"] == "object", json.dumps(a_ob["tracks"]))
    a_nf = analyses["no_face"]
    check("engine-noface-fallback", a_nf["fallback"] == "center" and a_nf["face_ratio"] == 0.0
          and a_nf["recommended_mode"] == "center" and a_nf["object_followed"] is False,
          json.dumps({k: a_nf[k] for k in ("fallback", "face_ratio", "recommended_mode", "object_followed")}))

    print("== unit: zoom filter + crop boxes ==")
    r916 = ratios_mod.get_ratio("9:16")
    pref_z, fin_z = reframe_mod.build_video_prefix(
        {"mode": "face_track", "keyframes": a_sm["keyframes"]}, 1920, 1080, r916, 1080, 1920)
    check("filter-zoom-varying-crop", "crop='" in pref_z and "if(lt(t," in pref_z, pref_z[:200])
    pref_1, _ = reframe_mod.build_video_prefix(
        {"mode": "face_track", "keyframes": [{"t": 0.0, "center_x": 0.25, "center_y": 0.5, "zoom": 1.0},
                                             {"t": 10.0, "center_x": 0.25, "center_y": 0.5, "zoom": 1.0}]},
        1920, 1080, r916, 1080, 1920)
    check("filter-zoom-one-old-form", pref_1.startswith("[0:v]crop=606:1080:"), pref_1[:120])
    boxes = reframe_mod.crop_boxes_at(
        {"mode": "face_track", "keyframes": a_sm["keyframes"]}, 1920, 1080, r916, 5.0)
    check("crop-box-zoom-shrinks", len(boxes) == 1 and boxes[0]["w"] < 607,
          f"box={boxes[0]}")
    check("crop-box-inside-frame", all(0 <= b["x"] and 0 <= b["y"]
          and b["x"] + b["w"] <= 1920 and b["y"] + b["h"] <= 1080 for b in boxes))
    # Keyframe validation accepts + preserves zoom, rejects bad zoom.
    clip = {"id": "clip_unit", "duration_sec": 10.0, "start": 0.0, "end": 10.0}
    pro_plan = plans_mod.get_plan("studio-pro")
    ok_spec = reframe_mod.validate_spec(
        {"mode": "face_track", "keyframes": a_sm["keyframes"]}, clip, pro_plan)
    check("validate-zoom-preserved", all("zoom" in k for k in ok_spec["keyframes"])
          and all(0.4 <= k["zoom"] <= 1.0 for k in ok_spec["keyframes"]),
          json.dumps(ok_spec["keyframes"]))
    try:
        reframe_mod.validate_spec(
            {"mode": "face_track", "keyframes": [{"t": 0.0, "center_x": 0.5, "zoom": 0.2}]},
            clip, pro_plan)
        check("validate-zoom-range", False, "no error raised")
    except ValueError:
        check("validate-zoom-range", True)

    print("== e2e: renders follow the subject ==")
    segs = [{"start": 0.0, "end": 10.0, "text": "Hello and welcome."}]
    tmp = tempfile.mkdtemp(prefix="test_step3b_render_")
    spec_track = {"mode": "face_track", "keyframes": a_mv["keyframes"], "two_person": False,
                  "tracked": True, "fallback": None, "fallback_reason": "", "analysis": a_mv}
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
            faces_ok = False
            break
        if not faces or not any(0.3 < (x + w / 2) / 1080 < 0.7 for x, y, w, h in faces):
            faces_ok = False
    check("render-tracked-face-visible", faces_ok)
    # Zoom render: the small face must be BIGGER in the output than
    # a static render that keeps the face fully in frame at the
    # same centre but without zoom. (A plain centre crop is NOT a
    # baseline here — it cuts the face off almost entirely.)
    spec_zoom = {"mode": "face_track", "keyframes": a_sm["keyframes"], "two_person": False,
                 "tracked": True, "fallback": None, "fallback_reason": "", "analysis": a_sm}
    render_mod.render_clip(videos["small_face"], {"start": 0.0, "end": 10.0, "title": "t"}, r916,
                           "creator", "en", segs, f"{tmp}/zoom.mp4", f"{tmp}/zoom.ass",
                           reframe=spec_zoom)
    spec_static = {"mode": "manual", "manual_center_x": 0.234, "manual_center_y": 0.317,
                   "keyframes": [], "two_person": False,
                   "tracked": False, "fallback": None, "fallback_reason": "", "analysis": None}
    render_mod.render_clip(videos["small_face"], {"start": 0.0, "end": 10.0, "title": "t"}, r916,
                           "creator", "en", segs, f"{tmp}/static.mp4", f"{tmp}/static.ass",
                           reframe=spec_static)
    grab_frame(f"{tmp}/zoom.mp4", 5, f"{tmp}/zoom_5.png")
    grab_frame(f"{tmp}/static.mp4", 5, f"{tmp}/static_5.png")
    fz = detect_faces(f"{tmp}/zoom_5.png")
    fc = detect_faces(f"{tmp}/static_5.png")
    check("render-zoom-faces-found", bool(fz) and bool(fc), f"zoom={fz} static={fc}")
    if fz and fc:
        ratio = (fz[0][2] / fc[0][2])
        # Expected ratio is ~1/zoom (0.884 -> 1.13); 1.10 is the
        # bar for a real, measured enlargement.
        check("render-zoom-face-bigger", ratio >= 1.10, f"zoomed face w={fz[0][2]} vs static {fc[0][2]} (x{ratio:.2f})")
        zc = (fz[0][0] + fz[0][2] / 2) / 1080
        check("render-zoom-face-centred", 0.3 < zc < 0.7, f"centre_x={zc:.3f}")
    # Object render: the travelling square stays in frame.
    spec_obj = {"mode": "face_track", "keyframes": a_ob["keyframes"], "two_person": False,
                "tracked": True, "fallback": None, "fallback_reason": "", "analysis": a_ob}
    f_ob = render_mod.render_clip(videos["object_move"], {"start": 0.0, "end": 10.0, "title": "t"},
                                  r916, "creator", "en", segs, f"{tmp}/obj.mp4", f"{tmp}/obj.ass",
                                  reframe=spec_obj)
    check("render-object-facts", f_ob["width"] == 1080 and f_ob["height"] == 1920
          and abs(f_ob["duration_sec"] - 10.0) < 0.6, json.dumps(f_ob))

    print("== e2e: default-render gate (tracked_reframe_spec) ==")
    clip10 = {"start": 0.0, "end": 10.0, "title": "t"}
    check("gate-anonymous-none", render_mod.tracked_reframe_spec(videos["moving"], clip10, None) is None)
    subscriptions_mod.set_plan("free3b@test.com", "starter")
    check("gate-free-none", render_mod.tracked_reframe_spec(videos["moving"], clip10, "free3b@test.com") is None)
    subscriptions_mod.set_plan("creator3b@test.com", "creator")
    check("gate-creator-none", render_mod.tracked_reframe_spec(videos["moving"], clip10, "creator3b@test.com") is None)
    t0 = time.monotonic()
    subscriptions_mod.set_plan("pro3b@test.com", "studio-pro")
    pro_spec = render_mod.tracked_reframe_spec(videos["moving"], clip10, "pro3b@test.com")
    gate_s = round(time.monotonic() - t0, 2)
    check("gate-pro-tracked", pro_spec is not None and pro_spec.get("mode") == "face_track"
          and len(pro_spec.get("keyframes") or []) >= 1,
          f"mode={None if pro_spec is None else pro_spec.get('mode')} "
          f"keyframes={0 if pro_spec is None else len(pro_spec.get('keyframes') or [])} in {gate_s}s")
    check("gate-pro-noface-none",
          render_mod.tracked_reframe_spec(videos["no_face"], clip10, "pro3b@test.com") is None)

    print(f"\n== {len(PASSES)} passed, {len(FAILURES)} failed ==")
    if FAILURES:
        print("FAILURES:", ", ".join(FAILURES))
        return 1
    print("ALL STEP 3b CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
