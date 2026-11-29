"""Face tracking for the Opus-style face-centred crop.

A vertical (9:16) crop of a wide video cuts off the sides. The old
render centre-cropped, so an off-centre speaker lost half their face.
This module finds where the speaker's face actually is in each clip
and returns a horizontal centre (0-1 across the source width) so the
crop follows the face instead of the middle of the frame.

How it works: OpenCV Haar cascade (frontal face) on up to 12 evenly
spaced frames inside the clip range; the largest face per frame wins;
the median centre-x across the frames with a face is the clip's
centre. No face found anywhere -> centre 0.5 (plain centre crop) and
``face_found`` False — the render never breaks, and the clip record
says honestly whether a face was tracked.

Limits (honest): Haar finds real human faces best; animated / drawn
faces (like the Ramayana episodes) are detected only sometimes. It
tracks ONE face (the largest) — a two-person scene centres on the
bigger face. v1 uses ONE centre per clip (the median), not a
frame-by-frame track — the crop does not swing around mid-clip.
NOTE (Step 3b): this static median is now only the fallback path.
Entitled plans (Studio Pro / Business) get the frame-by-frame
Kalman-tracked crop from ``tracking.py`` / ``reframe.analyze_framing``
wired into the default render (``render.tracked_reframe_spec``);
plans without the entitlement keep exactly this static render.
"""
import statistics

MAX_SAMPLES = 12
_MIN_FACE = (30, 30)

_classifier = None


def _get_classifier():
    """Lazy-load the Haar frontal-face cascade (comes with OpenCV)."""
    global _classifier
    if _classifier is None:
        import cv2

        path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        _classifier = cv2.CascadeClassifier(path)
        if _classifier.empty():
            raise RuntimeError("Face-detection model file is missing.")
    return _classifier


def detect_face_center(video_path: str, start_sec: float, end_sec: float,
                       max_samples: int = MAX_SAMPLES) -> dict:
    """Find the face centre-x (0-1) for a clip range. Never raises —
    any failure returns the centre-crop fallback so the render can
    continue. Returns {center_x, face_found, frames_checked,
    frames_with_face}."""
    fallback = {"center_x": 0.5, "face_found": False, "frames_checked": 0, "frames_with_face": 0}
    try:
        import cv2
    except ImportError:
        return fallback
    try:
        start = max(0.0, float(start_sec))
        end = max(start + 0.1, float(end_sec))
    except (TypeError, ValueError):
        return fallback
    try:
        clf = _get_classifier()
    except Exception:  # noqa: BLE001 - detection unavailable, fall back
        return fallback
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return fallback
    try:
        n = max(1, min(int(max_samples or 1), MAX_SAMPLES))
        # Evenly spaced sample times inside the range (avoid the very
        # first/last frame, which is often a fade or a cut).
        times = [start + (end - start) * (i + 1) / (n + 1) for i in range(n)]
        centres: list[float] = []
        checked = 0
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                continue
            checked += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = clf.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=_MIN_FACE)
            if len(faces) == 0:
                continue
            # Largest face wins (closest speaker).
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
            frame_w = frame.shape[1]
            if frame_w > 0:
                centres.append((x + w / 2.0) / frame_w)
        if not centres:
            return {**fallback, "frames_checked": checked}
        centre = float(statistics.median(centres))
        return {
            "center_x": max(0.0, min(1.0, centre)),
            "face_found": True,
            "frames_checked": checked,
            "frames_with_face": len(centres),
        }
    finally:
        cap.release()
