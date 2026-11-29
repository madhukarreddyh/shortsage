"""Phase 4 — smart reframe: face tracking engine + spec store.

The tracking engine samples a clip at ~8 fps on downscaled frames
(max width 320), finds faces with the OpenCV Haar cascades (frontal
first, alt2 + profile as a rescue pass — see ``tracking.py``),
tracks every subject with a Kalman multi-object tracker that keeps
identities through brief occlusions, and reduces the path to at most
12 keyframes that the renderer turns into a time-varying crop, with
a dynamic zoom that tightens on a small / distant subject. A scene
cut resets the track and starts a new segment; the pan speed is
clamped so the crop never jump-cuts; the crop window is always
clamped inside the frame. When no face is present, a prominent
moving object is followed by the same tracker; when several faces
are present, the speaking one is preferred by mouth movement while
the audio is speech.

Honest limits (documented, never hidden):
- Haar finds real human faces best. Drawn / animated faces are
  detected only sometimes — a clip with no face in most samples
  falls back to the centre crop and the fallback + plain reason are
  recorded on the spec, never silently.
- The speaker IS picked when the evidence is real: mouth-region
  motion that singles out one face while the audio is speech
  (``tracking.select_speaker``). Still photos show no mouth
  movement at all, so they honestly keep ``speaker_preferred``
  False — this is measurement, not lip-reading, and a pick is
  only made when one face clearly out-moves the rest.
- A prominent moving object is followed when no face is present
  (``tracking.MovingObjectDetector`` + the same Kalman tracker),
  but only when one object track holds the main subject for at
  least 8 samples — a chaotic pattern never holds a track.
- User-facing copy says "face tracking" / "smart reframe" only.

Crop modes (this module builds the FFmpeg filter for each):
- ``center`` — the old centre crop (``ratios.build_ffmpeg_ratio_filter``
  with centre 0.5). NOTE (2026-11-24): the spec for this phase said
  the modes "center crop, blurred background, fit" already existed —
  they did not. ``ratios.py`` had only the centre crop and no
  ``crop_mode`` anywhere in the codebase, so all three modes are
  built here: ``center`` (existing behaviour, preserved),
  ``fit_blur`` (whole frame fitted with a blurred-background fill)
  and ``two_person`` (stacked top/bottom windows).
- ``face_track`` / ``manual`` — a piecewise crop whose centre follows
  the keyframes (a single crop filter with time-based expressions,
  verified to stay clip-relative under output seeking — see the
  Phase 4 reframe tests). One filter chain means subtitles,
  watermark and audio keep the exact same timing as the old render.
- ``fit_blur`` — split + boxblur background + fitted foreground.
- ``two_person`` — two crop windows (one per face) stacked top/bottom.

The spec store is ``backend/data/clip_reframes.json`` (gitignored
user data, same atomic-write pattern as ``clip_ratios.json`` in
``ratios.py``). One entry per clip.
"""
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path

from . import ratios as ratios_mod
from .ffmpeg_errors import ffmpeg_error_summary

# --- tuning (config values, not hardcoded magic in the call sites) ----
SAMPLE_FPS = 8.0            # samples per second of clip (Step 3b: was 4.0;
                            # the Kalman tracker predicts between
                            # detections, so the trajectory is dense
                            # even though detection runs on alternate
                            # samples while a face track is alive)
SAMPLE_MAX_WIDTH = 480      # downscale width for detection (scaleFactor
                            # 1.2 at 320w MISSED the moving test face —
                            # measured 0/5 frames vs 5/5 at 480w/1.1)
MAX_KEYFRAMES = 12
MAX_PAN_SPEED = 0.15        # max centre travel, fraction of frame width / second
MAX_ANALYSIS_SECONDS = 120.0  # wall-clock cap per clip analysis
FACE_RATIO_FALLBACK = 0.3   # below this face share -> centre-crop fallback
TWO_PERSON_MIN_DIST = 0.45  # face-centre distance (frame widths) for a pair
TWO_PERSON_MIN_SHARE = 0.5  # share of face samples that must show a pair
SCREEN_EDGE_DENSITY = 0.08  # Canny edge fraction that reads as "a screen"
SCREEN_MAX_FACE_RATIO = 0.1
SCENE_CUT_DIFF = 40.0       # mean abs frame diff (0-255) that counts as a cut
KEYFRAME_MIN_GAP_SEC = 4.0  # keep a keyframe at least this often
KEYFRAME_MIN_ZOOM_CHANGE = 0.08  # ... or when the zoom changed this much
SPEECH_RMS_DB = -40.0       # RMS above this counts as speech in a window
MIN_FACE_SIZE = (30, 30)    # kept for callers; detection uses tracking.DETECT_MIN_SIZE
OBJECT_MIN_MAIN_SAMPLES = 8  # main-subject samples one object track needs
                             # before it counts as "followed" (a chaotic
                             # test pattern never holds one track that long)

# Modes a spec may carry. "center" is the default; "face_track" is
# plan-gated (Studio Pro and above); "manual" is a user-set centre /
# keyframes; "two_person" and "fit_blur" are layouts.
MODES = ("center", "face_track", "manual", "two_person", "fit_blur")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_REFRAMES_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
REFRAMES_PATH = DATA_DIR / "clip_reframes.json"
PREVIEWS_DIR = DATA_DIR / "reframe_previews"

def _even(n: int) -> int:
    return n - (n % 2)


# --- audio activity (one ffmpeg call, never faked) -----------------------

def audio_activity(video_path: str, start: float, end: float) -> dict:
    """Per-window audio RMS for [start, end] with ONE ffmpeg
    ``astats`` call. Returns {available, windows: [{t, rms_db,
    speech}], speech_fraction}. Any failure (no audio, ffmpeg
    error, unparseable output) returns available=False — the
    caller records that speaker preference was unavailable, never
    a made-up value."""
    out = {"available": False, "windows": [], "speech_fraction": 0.0}
    duration = max(0.0, float(end) - float(start))
    if duration <= 0:
        return out
    try:
        r = subprocess.run(
            ["ffmpeg", "-v", "info", "-ss", str(round(float(start), 3)),
             "-i", str(video_path), "-t", str(round(duration, 3)),
             "-vn", "-af", "astats=metadata=1:reset=1,"
             "ametadata=print:key=lavfi.astats.Overall.RMS_level",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=60)
    except (subprocess.SubprocessError, OSError, ValueError):
        return out
    text = r.stderr or ""
    windows: dict[int, float] = {}
    cur_t: float | None = None
    for line in text.splitlines():
        m = re.search(r"pts_time:([0-9.]+)", line)
        if m:
            try:
                cur_t = float(m.group(1))
            except ValueError:
                cur_t = None
            continue
        m = re.search(r"RMS_level=(-?[0-9.]+|inf|-inf)", line)
        if m and cur_t is not None:
            try:
                rms = float(m.group(1))
            except ValueError:
                continue
            if rms == float("-inf"):
                rms = -120.0
            # One 0.25s window per audio frame (frames are ~0.09s at
            # 22050 Hz / 2048 samples); keep the loudest in the window.
            key = int(cur_t // 0.25)
            windows[key] = max(windows.get(key, -120.0), rms)
    if not windows:
        return out
    n_windows = max(1, int(math.ceil(duration / 0.25)))
    win_list = [{"t": round(float(start) + k * 0.25, 2),
                 "rms_db": round(windows.get(k, -120.0), 1),
                 "speech": bool(windows.get(k, -120.0) > SPEECH_RMS_DB)}
                for k in range(n_windows)]
    speech = sum(1 for w in win_list if w["speech"])
    return {"available": True, "windows": win_list,
            "speech_fraction": round(speech / len(win_list), 3)}


# --- the tracking engine ---------------------------------------------------

def _reduce_keyframes(samples: list[dict]) -> list[dict]:
    """Reduce the smoothed per-sample centres to at most
    MAX_KEYFRAMES keyframes: keep the first and last, every
    direction change, a zoom change of KEYFRAME_MIN_ZOOM_CHANGE or
    more, and at least one every KEYFRAME_MIN_GAP_SEC.
    Thin evenly (keeping first/last) when still over the cap."""
    if not samples:
        return []
    keep = [0]
    prev_dir = 0
    last_kept_t = samples[0]["t"]
    last_kept_zoom = float(samples[0].get("zoom", 1.0))
    for i in range(1, len(samples) - 1):
        d = samples[i]["center_x"] - samples[i - 1]["center_x"]
        direction = 1 if d > 0.01 else (-1 if d < -0.01 else 0)
        gap = samples[i]["t"] - last_kept_t
        zoom_change = abs(float(samples[i].get("zoom", 1.0)) - last_kept_zoom)
        if ((direction != 0 and prev_dir != 0 and direction != prev_dir)
                or gap >= KEYFRAME_MIN_GAP_SEC
                or zoom_change >= KEYFRAME_MIN_ZOOM_CHANGE):
            keep.append(i)
            last_kept_t = samples[i]["t"]
            last_kept_zoom = float(samples[i].get("zoom", 1.0))
        if direction != 0:
            prev_dir = direction
    if len(samples) - 1 not in keep:
        keep.append(len(samples) - 1)
    keys = [samples[i] for i in keep]
    if len(keys) > MAX_KEYFRAMES:
        # Thin evenly, always keeping the first and last.
        idx = sorted(set(
            round(i * (len(keys) - 1) / (MAX_KEYFRAMES - 1))
            for i in range(MAX_KEYFRAMES)))
        keys = [keys[i] for i in idx]
    out = []
    for s in keys:
        kf: dict = {"t": round(float(s["t"]), 3),
                    "center_x": round(float(s["center_x"]), 3),
                    "center_y": round(float(s.get("center_y", 0.5)), 3)}
        if s.get("zoom") is not None:
            kf["zoom"] = round(float(s["zoom"]), 3)
        if s.get("center_x2") is not None:
            kf["center_x2"] = round(float(s["center_x2"]), 3)
        out.append(kf)
    return out


def analyze_framing(video_path: str, start: float, end: float,
                    progress_cb=None, max_seconds: float = MAX_ANALYSIS_SECONDS,
                    sample_fps: float = SAMPLE_FPS) -> dict:
    """Track faces across [start, end] of a video and return the
    framing analysis. Never raises for a video problem — a video
    that cannot be read returns the centre-crop fallback with the
    reason recorded. ``progress_cb(done, total)`` is called after
    every sample so the job can report real progress.

    Returns {keyframes, frames_checked, frames_with_face,
    face_ratio, fallback, fallback_reason, two_person,
    two_person_suggested, two_person_centres, content_type,
    recommended_mode, analysis_seconds, seconds_per_video_minute,
    truncated, cuts, speaker_available, speaker_preferred,
    speaker_note, audio_speech_fraction, samples, sample_fps,
    tracks, object_followed, object_track_id, speaker_track_id,
    speaker_confidence, speaker_method}. ``t`` in
    keyframes is clip-relative seconds (0 = clip start); keyframes
    carry ``zoom`` (crop-width scale, 1.0 = full crop) and the
    per-sample ``track_id`` / ``kind`` live in ``tracks``."""
    t0 = time.monotonic()
    start = max(0.0, float(start))
    end = max(start + 0.1, float(end))
    duration = end - start
    fallback_result = {
        "keyframes": [{"t": 0.0, "center_x": 0.5, "center_y": 0.5}],
        "frames_checked": 0, "frames_with_face": 0, "face_ratio": 0.0,
        "fallback": "center",
        "fallback_reason": "The video could not be read, so the crop stays centred.",
        "two_person": False, "two_person_suggested": False,
        "two_person_centres": None, "content_type": "unknown",
        "recommended_mode": "center", "analysis_seconds": 0.0,
        "seconds_per_video_minute": 0.0, "truncated": False,
        "cuts": [], "speaker_available": False, "speaker_preferred": False,
        "speaker_note": "Speaker preference was unavailable.",
        "audio_speech_fraction": 0.0, "samples": 0,
        "sample_fps": float(sample_fps or SAMPLE_FPS), "tracks": [],
        "object_followed": False, "object_track_id": None,
        "speaker_track_id": None, "speaker_confidence": 0.0,
        "speaker_method": None, "sample_track_ids": [],
    }
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {**fallback_result, "analysis_seconds": round(time.monotonic() - t0, 2)}
    # Step 3b: audio activity is measured FIRST (one ffmpeg call)
    # so the per-sample speaker pick knows which windows are speech.
    # Detection itself lives in tracking.py and never raises — a
    # missing cascade just yields no faces, never a failed analysis.
    from . import tracking as tracking_mod

    audio_early = audio_activity(video_path, start, end)
    speech_lookup = {}
    for _w in audio_early.get("windows") or []:
        try:
            speech_lookup[int((float(_w["t"]) - start) // 0.25)] = bool(_w.get("speech"))
        except (KeyError, TypeError, ValueError):
            continue
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {**fallback_result, "analysis_seconds": round(time.monotonic() - t0, 2)}
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0) or 30.0
        step = max(1, int(round(fps / float(sample_fps or SAMPLE_FPS))))
        total_samples = max(1, int(duration * float(sample_fps or SAMPLE_FPS)))
        cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0)
        # One sequential pass from the clip start: seeking per
        # sample costs ~0.8s each on this VM, so a 60s clip would
        # take minutes just seeking. Frames are counted from the
        # first decoded frame; t is clip-relative.
        samples: list[dict] = []
        checked = 0
        with_face = 0
        face_det_samples = 0  # samples where a face was DETECTED (the
        # two-person share is measured against these, not against
        # track-live samples — detection runs on alternate samples
        # while a track is alive, see below)
        prev_gray = None
        prev_centre: dict | None = None  # {"x", "y", "t"} smoothed
        raw_prev: float | None = None
        prev_zoom: float | None = None
        tracker = tracking_mod.MultiObjectTracker()
        obj_detector = tracking_mod.MovingObjectDetector()
        sample_dt = 1.0 / float(sample_fps or SAMPLE_FPS)
        # Base 9:16 crop width as a frame fraction (the default
        # render ratio): the zoom target is relative to this crop.
        # Set once the first frame's shape is known (None until then).
        base_crop_w_frac: float | None = None
        pair_votes = 0
        pair_a: list[float] = []
        pair_b: list[float] = []
        edge_sum = 0.0
        edge_n = 0
        diff_sum = 0.0
        diff_n = 0
        cuts: list[float] = []
        truncated = False
        frame_idx = 0
        # Per-track follow history (for the tracks summary + the
        # object-followed / speaker decisions at the end).
        track_summaries: dict[int, dict] = {}
        speaker_picks: dict[int, list[float]] = {}
        speech_samples = 0
        object_main_counts: dict[int, int] = {}
        quiet_streak = 0  # samples with no live track at all (see below)
        while True:
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                break
            t_rel = frame_idx / fps
            frame_idx += 1
            if t_rel > duration:
                break
            if frame_idx % step != 1 and frame_idx != 1:
                continue
            if time.monotonic() - t0 > float(max_seconds):
                truncated = True
                break
            checked += 1
            h, w = frame.shape[:2]
            scale = min(1.0, SAMPLE_MAX_WIDTH / max(w, 1))
            small = cv2.resize(frame, (max(2, int(w * scale)), max(2, int(h * scale)))) if scale < 1.0 else frame
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sw = small.shape[1]
            # Scene cut: mean abs diff vs the previous sampled frame.
            prev_sample_gray = prev_gray
            if prev_gray is not None and prev_gray.shape == gray.shape:
                diff = float(np.mean(cv2.absdiff(gray, prev_gray)))
                diff_sum += diff
                diff_n += 1
                if diff > SCENE_CUT_DIFF:
                    cuts.append(round(t_rel, 2))
                    tracker.reset()  # identities do not survive a cut
                    obj_detector.reset()  # the old background is meaningless
                    prev_centre = None  # track resets at the cut
                    raw_prev = None
                    prev_zoom = None
            prev_gray = gray
            if base_crop_w_frac is None:
                fh, fw = frame.shape[:2]
                base_crop_w_frac = min(1.0, (fh * 9.0 / 16.0) / max(fw, 1)) if fw / max(fh, 1) > 9.0 / 16.0 else 1.0
            # Screen heuristic: edge density + how static the frames are.
            edges = cv2.Canny(gray, 50, 150)
            edge_sum += float(np.mean(edges > 0))
            edge_n += 1
            # Step 3b detection: multi-cascade faces (frontal first,
            # alt2 + profile rescue when frontal finds nothing).
            # Detection is the slow part (~150 ms at 480w on this VM),
            # so while a confirmed face track is alive it runs on
            # alternate samples only — the Kalman tracker predicts
            # the in-between samples, so the trajectory stays dense
            # at 8 fps for half the detection cost. Whenever the
            # track is lost, every sample is detected again.
            obj_box = obj_detector.detect(gray)
            do_detect = (checked % 2 == 1) or not any(
                tr.kind == "face" and tr.confirmed for tr in tracker.tracks)
            if quiet_streak >= 8 and not tracker.tracks:
                # Faceless quiet: nothing has been followed for 8+
                # samples (a busy pattern, a static shot, an empty
                # room) — Haar rescue passes on dense frames cost
                # ~340 ms/sample here, so check again only every 4th
                # sample. A face appearing later is still caught
                # within 0.5s, and full rate resumes at once.
                do_detect = (checked % 4 == 1)
            face_list = (tracking_mod.detect_faces(gray, sw, small.shape[0])
                         if do_detect else [])
            # Mouth-motion energy per face, vs the previous sample.
            mouth: dict[int, float] = {}
            for _fi, _f in enumerate(face_list):
                mouth[_fi] = tracking_mod.mouth_motion_energy(prev_sample_gray, gray, _f)
            # Two-person vote: two large faces far apart.
            two_here = False
            if len(face_list) >= 2:
                ranked = sorted(face_list, key=lambda f: f["w"] * f["h"], reverse=True)
                a, b = ranked[0], ranked[1]
                acx, bcx = a["x"] + a["w"] / 2, b["x"] + b["w"] / 2
                if (min(a["w"], b["w"]) >= 0.6 * max(a["w"], b["w"])
                        and abs(acx - bcx) > TWO_PERSON_MIN_DIST):
                    two_here = True
                    pair_votes += 1
                    pair_a.append(min(acx, bcx))
                    pair_b.append(max(acx, bcx))
            if face_list:
                face_det_samples += 1
            # Non-face following: the background-model box is only
            # USED when no face was detected on a detection sample
            # — a prominent moving subject is then followed by the
            # same tracker instead of falling back to the centre
            # crop. On predict-only samples (no detection ran) the
            # tracker coasts on Kalman prediction alone.
            detections = list(face_list)
            if not detections and do_detect and obj_box is not None:
                detections = [obj_box]
            tracks, assignment = tracker.update(detections, t_rel, dt=sample_dt)
            if tracks:
                quiet_streak = 0
            else:
                quiet_streak += 1
            # A sample counts as "with face" when a face track is
            # live in it — detected or Kalman-predicted — because
            # the face IS being followed through it. (The old engine
            # counted detections only; with alternate detection that
            # would halve the ratio for no reason.)
            if any(tr.kind == "face" for tr in tracks):
                with_face += 1
            # Active speaker: mouth movement + speech in this window.
            speech_now = bool(speech_lookup.get(int(t_rel // 0.25), False))
            if speech_now:
                speech_samples += 1
            energies = {}
            for di, det in enumerate(face_list):
                tid = assignment.get(di)
                if tid is not None:
                    energies[tid] = mouth.get(di, 0.0)
            speaker_id, speaker_conf, _sp_reason = tracking_mod.select_speaker(
                energies, speech_now)
            if speaker_id is not None:
                speaker_picks.setdefault(speaker_id, []).append(speaker_conf)
            # A speaker pick only steers the crop when the picked
            # track is confirmed — a 1-hit false positive must never
            # steal the main subject for a sample.
            speaker_track = next((tr for tr in tracks if tr.id == speaker_id), None)
            prefer_id = (speaker_id if speaker_track is not None and speaker_track.confirmed
                         else None)
            # Main subject: the speaking track when one is picked,
            # else the tracker's largest confirmed face / object.
            # When the main track is occluded this sample its Kalman
            # prediction is used, so the crop holds still instead of
            # jumping back to centre.
            main_track = tracker.main_track(prefer_id=prefer_id)
            if main_track is None:
                if progress_cb:
                    progress_cb(checked, total_samples)
                continue
            mx, my, mw, mh = main_track.box
            raw_x = mx + mw / 2.0
            raw_y = my + mh / 2.0
            # Dynamic zoom: the crop tightens on a small / distant
            # subject so it fills the vertical frame; a large subject
            # keeps the full crop. EMA-smoothed per sample.
            zoom_raw = tracking_mod.dynamic_zoom(mw, base_crop_w_frac or 0.316)
            zoom = zoom_raw if prev_zoom is None else 0.3 * zoom_raw + 0.7 * prev_zoom
            prev_zoom = float(zoom)
            # Max pan speed: clamp the per-sample centre delta.
            if raw_prev is not None:
                dt = max(1e-3, t_rel - samples[-1]["t"]) if samples else 0.25
                max_delta = MAX_PAN_SPEED * dt
                raw_x = max(raw_prev - max_delta, min(raw_prev + max_delta, raw_x))
            raw_prev = raw_x
            # Exponential moving average smoothing.
            if prev_centre is None:
                sx, sy = raw_x, raw_y
            else:
                sx = 0.35 * raw_x + 0.65 * prev_centre["x"]
                sy = 0.35 * raw_y + 0.65 * prev_centre["y"]
            prev_centre = {"x": float(sx), "y": float(sy), "t": float(t_rel)}
            summ = track_summaries.setdefault(
                main_track.id, {"id": main_track.id, "kind": main_track.kind,
                                "samples": 0, "first_t": round(float(t_rel), 3),
                                "last_t": round(float(t_rel), 3)})
            summ["samples"] += 1
            summ["last_t"] = round(float(t_rel), 3)
            if main_track.kind == "object":
                object_main_counts[main_track.id] = object_main_counts.get(main_track.id, 0) + 1
            sample: dict = {"t": round(float(t_rel), 3),
                            "center_x": round(float(max(0.0, min(1.0, sx))), 3),
                            "center_y": round(float(max(0.0, min(1.0, sy))), 3),
                            "zoom": round(float(max(0.0, min(1.0, zoom))), 3),
                            "track_id": main_track.id,
                            "kind": main_track.kind,
                            "face_w": round(float(mw), 3)}
            if two_here:
                # The second face is the one that is NOT the main
                # subject: recompute from this sample's pair.
                ranked = sorted(face_list, key=lambda f: f["w"] * f["h"], reverse=True)
                acx = ranked[0]["x"] + ranked[0]["w"] / 2
                bcx = ranked[1]["x"] + ranked[1]["w"] / 2
                sample["center_x2"] = round(float(bcx if abs(acx - sx) < abs(bcx - sx) else acx), 3)
            samples.append(sample)
            if progress_cb:
                progress_cb(checked, total_samples)
    finally:
        cap.release()

    analysis_seconds = round(time.monotonic() - t0, 2)
    face_ratio = round(with_face / checked, 3) if checked else 0.0
    mean_edge = round(edge_sum / edge_n, 3) if edge_n else 0.0
    mean_diff = round(diff_sum / diff_n, 2) if diff_n else 0.0
    two_person = bool(face_det_samples and pair_votes / max(face_det_samples, 1) >= TWO_PERSON_MIN_SHARE)
    two_centres = None
    if two_person and pair_a and pair_b:
        import statistics

        two_centres = {"a": round(float(statistics.median(pair_a)), 3),
                       "b": round(float(statistics.median(pair_b)), 3)}
    # Object following: one object track was the main subject for
    # at least OBJECT_MIN_MAIN_SAMPLES samples — a single coherent
    # moving subject, not a chaotic pattern (which never holds one
    # track that long). It is followed like a face.
    object_track_id = None
    object_followed = False
    for _tid, _n in object_main_counts.items():
        if _n >= OBJECT_MIN_MAIN_SAMPLES:
            object_track_id, object_followed = _tid, True
            break
    if face_ratio >= FACE_RATIO_FALLBACK:
        content_type = "talking-head"
        recommended = "face_track"
        fallback = None
        fallback_reason = ""
    elif object_followed:
        content_type = "object"
        recommended = "face_track"
        fallback = None
        fallback_reason = ""
    elif face_ratio <= SCREEN_MAX_FACE_RATIO and mean_edge >= SCREEN_EDGE_DENSITY:
        content_type = "screen"
        recommended = "fit_blur"
        fallback = "center"
        fallback_reason = ("No face was found in most of the clip and it looks like a "
                           "screen recording, so the whole frame is kept with a blurred fill.")
    else:
        content_type = "unknown"
        recommended = "center"
        fallback = "center"
        fallback_reason = ("No face was found in most of the clip, so the crop stays centred "
                           "instead of following a face that is not there.")
    if two_person:
        recommended = "two_person"
    keyframes = _reduce_keyframes(samples)
    if not keyframes:
        keyframes = [{"t": 0.0, "center_x": 0.5, "center_y": 0.5}]
    # Speaker: a pick needs mouth movement that singles out one
    # face while speech is present (see tracking.select_speaker).
    # Still photos show no mouth movement at all, so they honestly
    # keep speaker_preferred False. The dominant picked track, when
    # it owns most picks over enough speech samples, is the speaker.
    audio = audio_early
    speaker_track_id = None
    speaker_confidence = 0.0
    speaker_preferred = False
    if speaker_picks:
        dominant = max(speaker_picks.items(), key=lambda kv: len(kv[1]))
        total_picks = sum(len(v) for v in speaker_picks.values())
        if (len(dominant[1]) >= 3 and speech_samples > 0
                and len(dominant[1]) / max(total_picks, 1) >= 0.7
                and len(dominant[1]) / max(speech_samples, 1) >= 0.3):
            speaker_track_id = dominant[0]
            speaker_confidence = round(
                sum(dominant[1]) / len(dominant[1]), 2)
            speaker_preferred = True
    if speaker_preferred:
        speaker_note = (f"Speaker picked by mouth movement while speech was present "
                        f"(track {speaker_track_id}, confidence {speaker_confidence}).")
    elif audio.get("available"):
        speaker_note = ("Audio activity was measured, but the speaker cannot be picked "
                        "from faces without lip tracking — no face showed mouth movement "
                        "that singled it out while speech was present, so the largest, "
                        "most-central face is followed instead.")
    else:
        speaker_note = "Speaker preference was unavailable (no audio activity could be measured)."
    result = {
        "keyframes": keyframes,
        "frames_checked": checked,
        "frames_with_face": with_face,
        "face_ratio": face_ratio,
        "fallback": fallback,
        "fallback_reason": fallback_reason,
        "two_person": two_person,
        "two_person_suggested": two_person,
        "two_person_centres": two_centres,
        "content_type": content_type,
        "recommended_mode": recommended,
        "analysis_seconds": analysis_seconds,
        "seconds_per_video_minute": round(analysis_seconds / max(duration / 60.0, 1e-6), 2),
        "truncated": truncated,
        "cuts": cuts,
        "speaker_available": bool(audio.get("available")),
        "speaker_preferred": speaker_preferred,
        "speaker_note": speaker_note,
        "audio_speech_fraction": audio.get("speech_fraction", 0.0),
        "samples": len(samples),
        "sample_fps": float(sample_fps or SAMPLE_FPS),
        "tracks": sorted(track_summaries.values(), key=lambda s: s["id"]),
        "object_followed": object_followed,
        "object_track_id": object_track_id,
        "speaker_track_id": speaker_track_id,
        "speaker_confidence": speaker_confidence,
        "speaker_method": "mouth-motion + audio" if speaker_preferred else None,
        "sample_track_ids": [s.get("track_id") for s in samples],
        "mean_edge_density": mean_edge,
        "mean_frame_diff": mean_diff,
    }
    return result


# --- plan gate ---------------------------------------------------------------

def face_tracking_allowed(plan) -> bool:
    """True when the plan (Plan model or dict) enables face tracking."""
    if plan is None:
        return False
    if isinstance(plan, dict):
        return bool(plan.get("face_tracking_enabled"))
    return bool(getattr(plan, "face_tracking_enabled", False))


def spec_needs_face_tracking(spec: dict) -> bool:
    """True when a spec uses tracking: face_track or two_person
    mode (both follow faces), or manual mode with keyframes (a
    moving crop). A manual single centre is a static crop and
    needs no gate; center / fit_blur never track."""
    mode = (spec or {}).get("mode") or "center"
    if mode in ("face_track", "two_person"):
        return True
    if mode == "manual" and (spec or {}).get("keyframes"):
        return True
    return False


def require_face_tracking(plan) -> None:
    """Raise ValueError (API maps to 422) naming the plan needed when
    the user's plan does not include face tracking."""
    if face_tracking_allowed(plan):
        return
    name = "Free"
    if plan is not None:
        name = (plan.get("name") if isinstance(plan, dict)
                else getattr(plan, "name", None)) or "Free"
    raise ValueError(
        f"Face tracking needs the Studio Pro plan or above. Your {name} plan "
        f"does not include it — upgrade to Studio Pro to use face tracking.")


# --- spec store ---------------------------------------------------------------

def default_spec(clip_id: str) -> dict:
    return {"clip_id": clip_id, "mode": "center",
            "manual_center_x": None, "manual_center_y": None,
            "keyframes": [], "two_person": False,
            "fallback": None, "fallback_reason": "",
            "tracked": False, "analysis": None, "updated_at": None}


def _load_store() -> dict:
    if REFRAMES_PATH.exists():
        try:
            with open(REFRAMES_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("clips"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            return {"clips": {}}
    return {"clips": {}}


def _save_store(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = REFRAMES_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, REFRAMES_PATH)


def get_spec(clip_id: str) -> dict:
    """The clip's saved reframe spec, or the centre-crop default."""
    entry = _load_store()["clips"].get(clip_id)
    if isinstance(entry, dict):
        spec = default_spec(clip_id)
        spec.update(entry)
        spec["clip_id"] = clip_id
        return spec
    return default_spec(clip_id)


def list_specs() -> dict:
    return dict(_load_store()["clips"])


def _clean_keyframes(keyframes, duration: float) -> list[dict]:
    """Validate keyframes: time-ordered, inside the clip, centres
    0-1, zoom 0.4-1.0 when present. Raises ValueError on any bad keyframe."""
    if not isinstance(keyframes, list) or not keyframes:
        raise ValueError("Face tracking needs at least one keyframe.")
    cleaned: list[dict] = []
    prev_t = -1.0
    for i, kf in enumerate(keyframes):
        if not isinstance(kf, dict):
            raise ValueError(f"Keyframe {i + 1} is not an object.")
        try:
            t = float(kf["t"])
            cx = float(kf["center_x"])
            cy = float(kf.get("center_y", 0.5))
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Keyframe {i + 1} needs a time and a centre (0-1).") from None
        if t < 0 or t > duration + 0.05:
            raise ValueError(f"Keyframe {i + 1} is outside the clip ({duration:.1f}s).")
        if t <= prev_t:
            raise ValueError("Keyframes must be in time order.")
        if not (0.0 <= cx <= 1.0 and 0.0 <= cy <= 1.0):
            raise ValueError(f"Keyframe {i + 1} centre must be between 0 and 1.")
        item: dict = {"t": round(t, 3), "center_x": round(cx, 3),
                      "center_y": round(cy, 3)}
        if kf.get("zoom") is not None:
            try:
                zoom = float(kf["zoom"])
            except (TypeError, ValueError):
                raise ValueError(f"Keyframe {i + 1} zoom must be between 0.4 and 1.") from None
            if not (0.4 <= zoom <= 1.0):
                raise ValueError(f"Keyframe {i + 1} zoom must be between 0.4 and 1.")
            item["zoom"] = round(zoom, 3)
        if kf.get("center_x2") is not None:
            try:
                cx2 = float(kf["center_x2"])
            except (TypeError, ValueError):
                raise ValueError(f"Keyframe {i + 1} second centre must be between 0 and 1.") from None
            if not (0.0 <= cx2 <= 1.0):
                raise ValueError(f"Keyframe {i + 1} second centre must be between 0 and 1.")
            item["center_x2"] = round(cx2, 3)
        cleaned.append(item)
        prev_t = t
    if len(cleaned) > MAX_KEYFRAMES:
        raise ValueError(f"At most {MAX_KEYFRAMES} keyframes per clip.")
    return cleaned


def validate_spec(body: dict, clip: dict, plan) -> dict:
    """Validate a spec save. Raises ValueError (API maps to 422).
    ``clip`` is the clip record (for its duration). ``plan`` is
    the user's effective plan (for the face-track gate). Returns
    the cleaned spec dict (without clip_id / updated_at)."""
    mode = str((body or {}).get("mode") or "center").strip()
    if mode not in MODES:
        raise ValueError(f"Unknown reframe mode: {mode}. Choose center, face_track, manual, two_person or fit_blur.")
    duration = float(clip.get("duration_sec") or
                     (float(clip.get("end") or 0) - float(clip.get("start") or 0)))
    if duration <= 0:
        raise ValueError("This clip has no duration.")
    two_person = bool((body or {}).get("two_person", False))
    if mode in ("face_track", "two_person"):
        require_face_tracking(plan)
    if mode == "manual" and (body or {}).get("keyframes"):
        # Manual keyframes are a moving (tracked) crop, not a static
        # centre — the same Studio Pro gate as face_track mode.
        require_face_tracking(plan)
    manual_x = (body or {}).get("manual_center_x")
    manual_y = (body or {}).get("manual_center_y")
    if mode == "manual":
        if manual_x is None or manual_y is None:
            raise ValueError("Manual crop needs a centre (manual_center_x and manual_center_y, 0-1).")
        try:
            manual_x = float(manual_x)
            manual_y = float(manual_y)
        except (TypeError, ValueError):
            raise ValueError("Manual crop centre must be numbers between 0 and 1.") from None
        if not (0.0 <= manual_x <= 1.0 and 0.0 <= manual_y <= 1.0):
            raise ValueError("Manual crop centre must be between 0 and 1.")
    else:
        if manual_x is not None:
            try:
                manual_x = float(manual_x)
            except (TypeError, ValueError):
                raise ValueError("manual_center_x must be between 0 and 1.") from None
            if not (0.0 <= manual_x <= 1.0):
                raise ValueError("manual_center_x must be between 0 and 1.")
        if manual_y is not None:
            try:
                manual_y = float(manual_y)
            except (TypeError, ValueError):
                raise ValueError("manual_center_y must be between 0 and 1.") from None
            if not (0.0 <= manual_y <= 1.0):
                raise ValueError("manual_center_y must be between 0 and 1.")
    keyframes = (body or {}).get("keyframes") or []
    if mode in ("face_track", "two_person"):
        keyframes = _clean_keyframes(keyframes, duration)
    elif keyframes:
        keyframes = _clean_keyframes(keyframes, duration)
    if mode == "two_person" and not two_person:
        two_person = True  # the mode itself is the two-person layout
    if mode == "two_person" and not any("center_x2" in kf for kf in keyframes):
        centres = ((body or {}).get("analysis") or {}).get("two_person_centres")
        if isinstance(centres, dict):
            for kf in keyframes:
                kf.setdefault("center_x2", float(centres.get("b", 0.75)))
    existing = get_spec(clip["id"])
    return {
        "mode": mode,
        "manual_center_x": manual_x,
        "manual_center_y": manual_y,
        "keyframes": keyframes,
        "two_person": two_person,
        "fallback": existing.get("fallback"),
        "fallback_reason": existing.get("fallback_reason", ""),
        "tracked": bool(existing.get("tracked")) if mode != "manual" else False,
        "analysis": existing.get("analysis"),
    }


def save_spec(clip_id: str, spec: dict) -> dict:
    """Persist a validated spec. Returns the stored spec."""
    store = _load_store()
    stored = {"clip_id": clip_id, **spec,
              "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    store.setdefault("clips", {})[clip_id] = stored
    _save_store(store)
    return stored


def record_analysis(clip_id: str, analysis: dict, mode: str | None = None) -> dict:
    """Store a finished analysis on the clip's spec (keyframes +
    fallback + two-person suggestion). The mode follows the
    analysis recommendation unless the caller passes one."""
    spec = get_spec(clip_id)
    recommended = (analysis or {}).get("recommended_mode") or "center"
    new_mode = mode or recommended
    if new_mode == "face_track" and (analysis or {}).get("fallback"):
        new_mode = "center"
    spec.update({
        "mode": new_mode,
        "keyframes": (analysis or {}).get("keyframes") or [],
        "two_person": bool((analysis or {}).get("two_person")),
        "fallback": (analysis or {}).get("fallback"),
        "fallback_reason": (analysis or {}).get("fallback_reason") or "",
        "tracked": bool((analysis or {}).get("fallback") is None
                        and (analysis or {}).get("frames_with_face", 0) > 0),
        "analysis": analysis,
    })
    return save_spec(clip_id, {k: v for k, v in spec.items()
                               if k not in ("clip_id", "updated_at")})


# --- crop geometry + FFmpeg filters ------------------------------------------

def crop_dims(source_w: int, source_h: int, ratio) -> tuple[int, int]:
    """(crop_w, crop_h) of the ratio crop for this source — the same
    math as ``ratios.build_ffmpeg_ratio_filter`` / ``ratio_output_dims``."""
    target_aspect = ratio.width / ratio.height
    source_aspect = source_w / source_h
    if abs(source_aspect - target_aspect) < 1e-6:
        return source_w, source_h
    if source_aspect > target_aspect:
        return _even(int(source_h * target_aspect)), source_h
    return source_w, _even(int(source_w / target_aspect))


def _interp_expr(keyframes: list[dict], field: str, default: float) -> str:
    """FFmpeg expression for a piecewise-linear value over time.
    ``keyframes`` are [{t, field}]; before the first keyframe the
    value is the first keyframe's, after the last it is the last's.
    Nested if()s — at most 12 keyframes, so the string stays short."""
    if not keyframes:
        return repr(float(default))
    pts = [(float(kf["t"]), float(kf.get(field, default))) for kf in keyframes]
    pts.sort()
    if len(pts) == 1:
        return repr(pts[0][1])
    expr = repr(pts[-1][1])
    for i in range(len(pts) - 2, -1, -1):
        t0, v0 = pts[i]
        t1, v1 = pts[i + 1]
        seg = f"({v0!r}+({v1!r}-{v0!r})*(t-{t0!r})/({t1!r}-{t0!r}))"
        expr = f"if(lt(t,{t1!r}),{seg},{expr})"
    return expr


def _time_varying_crop(crop_w: int, crop_h: int, src_w: int, src_h: int,
                       keyframes: list[dict]) -> str:
    """crop filter whose window follows the keyframes (clip-relative
    ``t`` — verified to stay clip-relative under output seeking).
    The window is clamped inside the frame at every instant. When
    keyframes carry a ``zoom`` < 1 the crop WIDTH and HEIGHT both
    scale by it (same aspect, tighter window on a small subject);
    with every zoom == 1 the filter is exactly the old fixed-size
    form, so existing specs render byte-identically."""
    cx_expr = _interp_expr(keyframes, "center_x", 0.5)
    cy_expr = _interp_expr(keyframes, "center_y", 0.5)
    if all(abs(float(kf.get("zoom", 1.0)) - 1.0) < 1e-6 for kf in keyframes):
        x = f"clip(({cx_expr})*{src_w}-{crop_w}/2,0,{src_w - crop_w})"
        y = f"clip(({cy_expr})*{src_h}-{crop_h}/2,0,{src_h - crop_h})"
        # The expressions contain commas (if()/clip()) — FFmpeg would
        # split the filter arguments on them, so each expression is
        # single-quoted (filter-graph quoting, not shell quoting).
        return f"crop={crop_w}:{crop_h}:'{x}':'{y}'"
    z_expr = _interp_expr(keyframes, "zoom", 1.0)
    w_expr = f"({crop_w}*({z_expr}))"
    h_expr = f"({crop_h}*({z_expr}))"
    x = f"clip(({cx_expr})*{src_w}-({w_expr})/2,0,{src_w}-({w_expr}))"
    y = f"clip(({cy_expr})*{src_h}-({h_expr})/2,0,{src_h}-({h_expr}))"
    return f"crop='{w_expr}':'{h_expr}':'{x}':'{y}'"


def _stage_dims(source_w: int, source_h: int, ratio) -> tuple[int, int]:
    """(w, h) of the ratio-stage output — mirrors
    ``render.ratio_output_dims`` (crop to the target aspect, then
    scale DOWN to at most the ratio's canonical size). Kept here so
    this module does not import render (which imports this module)."""
    crop_w, crop_h = crop_dims(source_w, source_h, ratio)
    scale = min(ratio.width / crop_w, ratio.height / crop_h, 1.0)
    return (_even(max(2, int(crop_w * scale))),
            _even(max(2, int(crop_h * scale))))


def build_video_prefix(spec: dict, source_w: int, source_h: int,
                       ratio, out_w: int, out_h: int) -> tuple[str, bool]:
    """The video-filter prefix for a reframe spec: a complete
    ``[0:v]...[vr]`` segment. Returns (prefix, at_final_size).
    When at_final_size is False the caller still scales [vr] to
    (out_w, out_h) as the normal ratio path does; when True [vr]
    is already exactly (out_w, out_h). Never stretches or distorts."""
    mode = (spec or {}).get("mode") or "center"
    crop_w, crop_h = crop_dims(source_w, source_h, ratio)
    stage_w, stage_h = _stage_dims(source_w, source_h, ratio)
    if mode in ("face_track", "manual") and (spec.get("keyframes") or mode == "manual"):
        if mode == "manual" and not spec.get("keyframes"):
            cx = float(spec.get("manual_center_x") or 0.5)
            cy = float(spec.get("manual_center_y") or 0.5)
            x = max(0, min(source_w - crop_w, int(round(cx * source_w - crop_w / 2))))
            y = max(0, min(source_h - crop_h, int(round(cy * source_h - crop_h / 2))))
            filt = f"crop={crop_w}:{crop_h}:{x}:{y},scale={stage_w}:{stage_h}"
            return f"[0:v]{filt}[vr]", False
        filt = _time_varying_crop(crop_w, crop_h, source_w, source_h,
                                  spec["keyframes"])
        filt += f",scale={stage_w}:{stage_h}"
        return f"[0:v]{filt}[vr]", False
    if mode == "fit_blur":
        # Whole frame fitted into the target with a blurred fill:
        # background = the frame scaled to FILL + cropped + blurred,
        # foreground = the frame scaled to FIT, overlaid centred.
        filt = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},boxblur=20:5[bg2];"
            f"[fg]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease[fg2];"
            f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2[vr]"
        )
        return filt, True
    if mode == "two_person":
        # Stacked top/bottom: each half is a crop window around one
        # face, at the half-frame aspect (out_w x out_h/2).
        half_h = _even(out_h // 2)
        half_aspect = out_w / half_h
        src_aspect = source_w / source_h
        if src_aspect > half_aspect:
            hw, hh = _even(int(source_h * half_aspect)), source_h
        else:
            hw, hh = source_w, _even(int(source_w / half_aspect))
        kfs = spec.get("keyframes") or []
        cx_a = float((kfs[0].get("center_x", 0.25)) if kfs else 0.25)
        cx_b = float((kfs[0].get("center_x2", 0.75)) if kfs else 0.75)
        if len(kfs) > 1:
            xa = _interp_expr(kfs, "center_x", cx_a)
            xb = _interp_expr(kfs, "center_x2", cx_b)
            x_a = f"'clip(({xa})*{source_w}-{hw}/2,0,{source_w - hw})'"
            x_b = f"'clip(({xb})*{source_w}-{hw}/2,0,{source_w - hw})'"
        else:
            x_a = str(max(0, min(source_w - hw, int(round(cx_a * source_w - hw / 2)))))
            x_b = str(max(0, min(source_w - hw, int(round(cx_b * source_w - hw / 2)))))
        y_top = str(max(0, (source_h - hh) // 2))
        filt = (
            f"[0:v]split=2[a][b];"
            f"[a]crop={hw}:{hh}:{x_a}:{y_top},scale={out_w}:{half_h}[top];"
            f"[b]crop={hw}:{hh}:{x_b}:{y_top},scale={out_w}:{half_h}[bot];"
            f"[top][bot]vstack[vr]"
        )
        return filt, True
    # "center" (and any unknown mode): the exact old behaviour.
    filt = ratios_mod.build_ffmpeg_ratio_filter(ratio, source_w, source_h, center_x=0.5)
    return f"[0:v]{filt}[vr]", False


def crop_boxes_at(spec: dict, source_w: int, source_h: int, ratio,
                  t: float) -> list[dict]:
    """Crop window(s) in SOURCE pixels at clip-relative time ``t`` —
    what the preview-frame draws on the still. Returns
    [{x, y, w, h, label}]."""
    mode = (spec or {}).get("mode") or "center"
    crop_w, crop_h = crop_dims(source_w, source_h, ratio)
    if mode == "fit_blur":
        return [{"x": 0, "y": 0, "w": source_w, "h": source_h,
                 "label": "whole frame (blurred fill)"}]
    if mode == "two_person":
        half_aspect = (ratio.width / ratio.height * 2)
        src_aspect = source_w / source_h
        if src_aspect > half_aspect:
            hw, hh = _even(int(source_h * half_aspect)), source_h
        else:
            hw, hh = source_w, _even(int(source_w / half_aspect))
        kfs = spec.get("keyframes") or []
        cx_a, cx_b = 0.25, 0.75
        if kfs:
            cx_a, cx_b = _centre_at(kfs, t)
        boxes = []
        for cx, label in ((cx_a, "face A (top)"), (cx_b, "face B (bottom)")):
            x = max(0, min(source_w - hw, int(round(cx * source_w - hw / 2))))
            boxes.append({"x": x, "y": (source_h - hh) // 2, "w": hw, "h": hh,
                          "label": label})
        return boxes
    if mode in ("face_track", "manual") and spec.get("keyframes"):
        cx, cy = centre_at(spec["keyframes"], t)
        zoom = zoom_at(spec["keyframes"], t)
    elif mode == "manual":
        cx = float(spec.get("manual_center_x") or 0.5)
        cy = float(spec.get("manual_center_y") or 0.5)
        zoom = 1.0
    else:
        cx, cy = 0.5, 0.5
        zoom = 1.0
    box_w = max(2, _even(int(crop_w * zoom)))
    box_h = max(2, _even(int(crop_h * zoom)))
    x = max(0, min(source_w - box_w, int(round(cx * source_w - box_w / 2))))
    y = max(0, min(source_h - box_h, int(round(cy * source_h - box_h / 2))))
    return [{"x": x, "y": y, "w": box_w, "h": box_h, "label": "crop window"}]


def _centre_at(keyframes: list[dict], t: float) -> tuple[float, float]:
    """Interpolated (center_x, center_x2 or center_y) at time t.
    Returns (center_x, center_x2) for two-person use; the caller
    for single-track use takes [0] and the keyframe's center_y."""
    if not keyframes:
        return 0.5, 0.5
    pts = sorted(keyframes, key=lambda k: float(k["t"]))
    if t <= float(pts[0]["t"]):
        return float(pts[0].get("center_x", 0.5)), float(pts[0].get("center_x2", pts[0].get("center_x", 0.5)))
    if t >= float(pts[-1]["t"]):
        return float(pts[-1].get("center_x", 0.5)), float(pts[-1].get("center_x2", pts[-1].get("center_x", 0.5)))
    for a, b in zip(pts, pts[1:]):
        t0, t1 = float(a["t"]), float(b["t"])
        if t0 <= t <= t1:
            f = (t - t0) / max(t1 - t0, 1e-6)
            cx = float(a.get("center_x", 0.5)) + f * (float(b.get("center_x", 0.5)) - float(a.get("center_x", 0.5)))
            cx2 = float(a.get("center_x2", a.get("center_x", 0.5))) + f * (
                float(b.get("center_x2", b.get("center_x", 0.5))) - float(a.get("center_x2", a.get("center_x", 0.5))))
            return cx, cx2
    return 0.5, 0.5


def centre_at(keyframes: list[dict], t: float) -> tuple[float, float]:
    """Interpolated (center_x, center_y) at clip-relative time t."""
    if not keyframes:
        return 0.5, 0.5
    pts = sorted(keyframes, key=lambda k: float(k["t"]))
    if t <= float(pts[0]["t"]):
        return float(pts[0].get("center_x", 0.5)), float(pts[0].get("center_y", 0.5))
    if t >= float(pts[-1]["t"]):
        return float(pts[-1].get("center_x", 0.5)), float(pts[-1].get("center_y", 0.5))
    for a, b in zip(pts, pts[1:]):
        t0, t1 = float(a["t"]), float(b["t"])
        if t0 <= t <= t1:
            f = (t - t0) / max(t1 - t0, 1e-6)
            cx = float(a.get("center_x", 0.5)) + f * (float(b.get("center_x", 0.5)) - float(a.get("center_x", 0.5)))
            cy = float(a.get("center_y", 0.5)) + f * (float(b.get("center_y", 0.5)) - float(a.get("center_y", 0.5)))
            return cx, cy
    return 0.5, 0.5


def zoom_at(keyframes: list[dict], t: float) -> float:
    """Interpolated zoom (crop-width scale, 1.0 = full crop) at
    clip-relative time t. Keyframes without a zoom count as 1.0."""
    if not keyframes:
        return 1.0
    pts = sorted(keyframes, key=lambda k: float(k["t"]))
    if t <= float(pts[0]["t"]):
        return float(pts[0].get("zoom", 1.0))
    if t >= float(pts[-1]["t"]):
        return float(pts[-1].get("zoom", 1.0))
    for a, b in zip(pts, pts[1:]):
        t0, t1 = float(a["t"]), float(b["t"])
        if t0 <= t <= t1:
            f = (t - t0) / max(t1 - t0, 1e-6)
            za = float(a.get("zoom", 1.0))
            zb = float(b.get("zoom", 1.0))
            return za + f * (zb - za)
    return 1.0


# --- jobs (queue-worker steps, same shape as clips_editor) -------------------

def trigger_reframe_analyze(clip_id: str, user_email: str | None) -> dict:
    """Queue a framing analysis for one rendered clip. Returns
    {job, queue_position, clip} or raises ValueError (API maps to
    422). The worker runs analyze_framing with real progress."""
    from . import progress as progress_mod
    from . import render as render_mod
    from .queue import enqueue

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be analysed for framing — this one did not finish rendering.")
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="reframe_analyze",
    )
    progress_mod.JOBS[job["id"]]["reframe_analyze"] = {
        "clip_id": clip_id, "project_id": project_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_reframe_analyze_job(job_id: str) -> None:
    """Queue-worker step: run the framing analysis with REAL
    progress (fraction = samples done / total samples), store the
    result on the clip's spec, and record the analysis CPU seconds
    in the render-time safety budget (kind="reframe_analysis") and
    the job timings. A failure fails the job honestly — the clip
    keeps its previous spec."""
    from . import job_timings as job_timings_mod
    from . import progress as progress_mod
    from . import projects as projects_mod
    from . import render as render_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    try:
        _process_reframe_analyze_inner(job_id)
    finally:
        job_timings_mod.finish_job(job_id)


def _process_reframe_analyze_inner(job_id: str) -> None:
    from . import progress as progress_mod
    from . import projects as projects_mod
    from . import render as render_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("reframe_analyze") or {}
    clip_id = spec.get("clip_id")
    project_id = spec.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    clips = render_mod._load_clips(project_id) if project_id else []
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if project is None or clip is None:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Framing analysis stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    progress_mod.report_progress(job_id, "analysing", stage_fraction=0.0,
                                 message="Analyzing framing — tracking the face through the clip.",
                                 current_clip=1, total_clips=1)
    try:
        source_path = str(render_mod._source_path(project))
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Framing analysis stopped: {e}", error=str(e))
        return
    start = float(clip.get("start") or 0)
    end = float(clip.get("end") or 0)
    duration = max(end - start, 0.1)
    total_samples = max(1, int(duration * SAMPLE_FPS))

    def _cb(done: int, total: int) -> None:
        progress_mod.report_progress(
            job_id, "analysing", stage_fraction=done / max(total, 1),
            message=f"Analyzing framing — {done} of {total} samples checked.",
            current_clip=1, total_clips=1)

    analysis = analyze_framing(source_path, start, end, progress_cb=_cb)
    # The mode follows the recommendation — except face_track /
    # two_person on a plan without it: the keyframes + analysis are
    # still stored (so the UI can show what tracking found, locked),
    # but the mode stays centre until the user upgrades.
    record_mode = None
    if (analysis or {}).get("recommended_mode") in ("face_track", "two_person"):
        try:
            from . import subscriptions as subscriptions_mod

            if job.get("user_email") and not face_tracking_allowed(
                    subscriptions_mod.effective_plan(job["user_email"])):
                record_mode = "center"
        except Exception:  # noqa: BLE001 - fall back to the recommendation
            record_mode = None
    # analyze_framing already timed itself; record its seconds in
    # the same accounting the render-seconds budget reads, with a
    # distinct kind so it stays visible.
    try:
        from . import usage_limits as _usage_mod

        _usage_mod.record_render(
            job.get("user_email") or "", project_id, clip_id,
            clip.get("title") or clip_id,
            float(analysis.get("analysis_seconds") or 0.0),
            kind="reframe_analysis")
    except Exception:  # noqa: BLE001 - accounting never breaks the job
        pass
    try:
        from . import job_timings as job_timings_mod

        job_timings_mod.record_stage(
            job_id, "reframe_analysis",
            float(analysis.get("analysis_seconds") or 0.0),
            meta={"clip_id": clip_id,
                  "frames_checked": analysis.get("frames_checked"),
                  "frames_with_face": analysis.get("frames_with_face"),
                  "seconds_per_video_minute": analysis.get("seconds_per_video_minute")})
    except Exception:  # noqa: BLE001
        pass
    record_analysis(clip_id, analysis, mode=record_mode)
    progress_mod.report_progress(job_id, "analysing", stage_fraction=1.0,
                                 message=("Framing analysis done — "
                                          + (analysis.get("fallback_reason") or "face tracked.")
                                          if analysis.get("fallback") else
                                          "Framing analysis done — face tracked."),
                                 current_clip=1, total_clips=1)
    progress_mod.mark_done(job_id, "Framing analysis done — face tracked." if not analysis.get("fallback")
                           else f"Framing analysis done — {analysis.get('fallback_reason') or 'centre crop fallback.'}")


def trigger_reframe_render(clip_id: str, user_email: str | None,
                           reservation_id: str | None = None) -> dict:
    """Queue a crop-only re-render for one rendered clip, using its
    saved reframe spec. Returns {job, queue_position, clip} or
    raises ValueError (API maps to 422). NO re-transcribe, ever —
    the worker re-renders from the stored transcript, exactly like
    a restyle."""
    from . import progress as progress_mod
    from . import render as render_mod
    from .queue import enqueue

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be re-rendered — this one did not finish rendering.")
    spec = get_spec(clip_id)
    if spec_needs_face_tracking(spec):
        from . import subscriptions as subscriptions_mod

        plan = subscriptions_mod.effective_plan(user_email or "")
        require_face_tracking(plan)
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="reframe_render",
    )
    progress_mod.JOBS[job["id"]]["reframe_render"] = {
        "clip_id": clip_id, "project_id": project_id,
        "reservation_id": reservation_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_reframe_render_job(job_id: str) -> None:
    """Queue-worker step: crop-only re-render with the saved spec.
    Renders to temp files; only on success replaces the clip's MP4
    + SRT and updates the record (reframe mode + fallback). A
    failure leaves the original clip untouched. The transcript is
    read from the stored analysis — nothing here transcribes."""
    from . import progress as progress_mod
    from . import render as render_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("reframe_render") or {}
    clip_id = spec.get("clip_id")
    project_id = spec.get("project_id")
    project = None
    try:
        from . import projects as projects_mod

        project = projects_mod.get_project(project_id) if project_id else None
    except Exception:  # noqa: BLE001
        project = None
    if project is None or not clip_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: clip not found.",
                                     error="Clip not found.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Re-rendering '{clip.get('title') or clip_id}' with the new framing.",
                                 current_clip=1, total_clips=1)
    try:
        source_path = str(render_mod._source_path(project))
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Re-render stopped: {e}", error=str(e))
        return
    from . import analysis as analysis_mod
    from . import ratios as ratios_mod

    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    plan_slug = project.get("plan_slug") or "starter"
    try:
        from . import subscriptions as subscriptions_mod
        if job.get("user_email"):
            plan_slug = subscriptions_mod.effective_plan(job["user_email"]).slug
    except Exception:  # noqa: BLE001 — fall back to the recorded plan
        pass
    ratio = ratios_mod.get_ratio(clip.get("ratio") or "9:16") or ratios_mod.get_default_ratio()
    caption_code = clip.get("caption_code") or "en"
    reframe_spec = get_spec(clip_id)
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = str(out_dir / f"{clip_id}.reframe.mp4")
    tmp_ass = str(out_dir / f"{clip_id}.reframe.ass")
    tmp_srt = str(out_dir / f"{clip_id}.reframe.srt")
    orig_mp4 = str(out_dir / f"{clip_id}.mp4")
    orig_srt = str(out_dir / f"{clip_id}.srt")
    started = time.monotonic()
    try:
        facts = render_mod.render_clip(
            source_path,
            {"start": float(clip.get("start") or 0), "end": float(clip.get("end") or 0),
             "title": clip.get("title") or clip_id},
            ratio, plan_slug, caption_code, segments, tmp_mp4, tmp_ass,
            user_email=job.get("user_email"),
            caption_lines=clip.get("caption_lines"),
            reframe=reframe_spec,
            # Phase 7 (§5.6): a workspace project's reframe render
            # applies the WORKSPACE brand kit, never the member's
            # personal kit.
            workspace_id=(project or {}).get("workspace_id"),
        )
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.record_render(
                job.get("user_email") or "", project_id, clip_id,
                clip.get("title") or clip_id, time.monotonic() - started,
                kind="rerender")
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001 — a failed re-render must not touch the original
        for p in (tmp_mp4, tmp_ass, tmp_srt):
            try:
                os.remove(p)
            except OSError:
                pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Re-render failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, orig_mp4)
    if os.path.exists(tmp_srt):
        os.replace(tmp_srt, orig_srt)
    try:
        os.remove(tmp_ass)
    except OSError:
        pass
    for c in clips:
        if c.get("id") == clip_id:
            c["duration_sec"] = facts["duration_sec"]
            c["width"] = facts["width"]
            c["height"] = facts["height"]
            c["size_bytes"] = facts["size_bytes"]
            c["has_audio"] = facts["has_audio"]
            c["watermark_on"] = facts.get("watermark_on", c.get("watermark_on"))
            c["watermark_kind"] = facts.get("watermark_kind", c.get("watermark_kind"))
            c["caption_mode"] = facts.get("caption_mode", "sentence")
            c["caption_fallback"] = facts.get("caption_fallback", "")
            c["reframe_mode"] = facts.get("reframe_mode", reframe_spec.get("mode"))
            c["reframe_fallback"] = facts.get("reframe_fallback")
            c["reframe_fallback_reason"] = facts.get("reframe_fallback_reason", "")
            c["reframed"] = True
            break
    render_mod._save_clips(project_id, clips)
    progress_mod.report_progress(job_id, "subtitles", stage_fraction=1.0,
                                 message=f"Re-rendered '{clip.get('title') or clip_id}' with the new framing.",
                                 current_clip=1, total_clips=1)
    progress_mod.mark_done(job_id, f"Re-rendered '{clip.get('title') or clip_id}' with the new framing.")


# --- preview render + preview frame ------------------------------------------

def render_preview(source_path: str, clip: dict, ratio, spec: dict,
                   out_path: str, preview_w: int = 360, preview_h: int = 640,
                   preview_seconds: float = 5.0) -> dict:
    """Render a LOW-RES tracked preview (no subtitles, no watermark):
    the first ``preview_seconds`` of the clip at preview_w x
    preview_h, with the spec's framing applied. Returns
    {width, height, duration_sec, size_bytes, has_audio}."""
    start = float(clip.get("start") or 0)
    end = float(clip.get("end") or 0)
    duration = min(max(end - start, 0.1), float(preview_seconds))
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", source_path],
        capture_output=True, text=True, timeout=60)
    import json as _json

    data = _json.loads(probe.stdout or "{}")
    vstream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if vstream is None:
        raise ValueError("Source video has no video stream.")
    src_w, src_h = int(vstream.get("width") or 0), int(vstream.get("height") or 0)
    if src_w <= 0 or src_h <= 0:
        raise ValueError("Source video has no usable dimensions.")
    has_audio = any(s.get("codec_type") == "audio" for s in data.get("streams", []))
    prefix, at_final = build_video_prefix(spec, src_w, src_h, ratio, preview_w, preview_h)
    chain = prefix
    if not at_final:
        stage_w, stage_h = _stage_dims(src_w, src_h, ratio)
        if (stage_w, stage_h) != (preview_w, preview_h):
            chain += f";[vr]scale={preview_w}:{preview_h}:flags=lanczos[vout]"
        else:
            chain += ";[vr]null[vout]"
    else:
        chain += ";[vr]null[vout]"
    cmd = ["ffmpeg", "-y", "-i", source_path,
           "-ss", str(start), "-t", str(round(duration, 3)),
           "-filter_complex", chain, "-map", "[vout]"]
    if has_audio:
        cmd += ["-map", "0:a"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p"]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", "96k"]
    cmd += ["-movflags", "+faststart", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"Preview render failed: {ffmpeg_error_summary(r.stderr)}")
    size = os.path.getsize(out_path)
    if size <= 0:
        raise RuntimeError("Preview render produced an empty file.")
    return {"width": preview_w, "height": preview_h,
            "duration_sec": round(duration, 2), "size_bytes": size,
            "has_audio": has_audio}


def preview_frame(source_path: str, clip: dict, ratio, spec: dict,
                  t: float, out_jpeg: str) -> dict:
    """Extract one still JPEG of the clip at clip-relative second
    ``t`` with the crop box drawn on it. Returns
    {path, width, height, t, boxes}."""
    from PIL import Image, ImageDraw

    start = float(clip.get("start") or 0)
    end = float(clip.get("end") or 0)
    duration = max(end - start, 0.1)
    t = max(0.0, min(float(t), duration))
    tmp = out_jpeg + ".raw.jpg"
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", str(round(start + t, 3)),
         "-i", source_path, "-frames:v", "1", "-q:v", "3", tmp],
        capture_output=True, text=True, timeout=60)
    if r.returncode != 0 or not os.path.exists(tmp):
        raise RuntimeError("Could not extract a preview frame from the source video.")
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", source_path],
        capture_output=True, text=True, timeout=60)
    import json as _json

    data = _json.loads(probe.stdout or "{}")
    vstream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    src_w = int((vstream or {}).get("width") or 0)
    src_h = int((vstream or {}).get("height") or 0)
    img = Image.open(tmp)
    img_w, img_h = img.size
    draw = ImageDraw.Draw(img)
    boxes = crop_boxes_at(spec, src_w, src_h, ratio, t) if src_w and src_h else []
    sx, sy = img_w / max(src_w, 1), img_h / max(src_h, 1)
    for box in boxes:
        x0, y0 = int(box["x"] * sx), int(box["y"] * sy)
        x1, y1 = int((box["x"] + box["w"]) * sx), int((box["y"] + box["h"]) * sy)
        draw.rectangle([x0, y0, x1, y1], outline=(255, 0, 0), width=4)
        draw.text((x0 + 6, y0 + 6), box.get("label") or "crop", fill=(255, 0, 0))
    img.save(out_jpeg, "JPEG", quality=88)
    try:
        os.remove(tmp)
    except OSError:
        pass
    return {"path": out_jpeg, "width": img_w, "height": img_h,
            "t": round(t, 2), "boxes": boxes}
