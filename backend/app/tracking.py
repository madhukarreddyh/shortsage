"""Step 3b — tracking v2: multi-detector + Kalman multi-object tracker.

Replaces the Phase 4 engine's nearest-centre association (``reframe.py``)
with a real tracker that keeps an identity per subject across samples:

- Detector: OpenCV Haar cascades, frontal-first. The frontal-default
  cascade runs every sample; when it finds nothing, the alt2 frontal
  cascade and then the profile cascade (both orientations, via a
  horizontally flipped frame) run as a rescue pass, so a turned head
  is still found. All boxes are de-duplicated by non-maximum
  suppression. No new dependency: the DNN face detector has no model
  weights on this VM, ``cv2.legacy`` (CSRT/KCF/MOSSE) is not built
  into the installed OpenCV 4.10, and there is no scipy for Hungarian
  assignment — so association is a greedy nearest-cost match and the
  motion model is a hand-rolled Kalman filter (numpy only).
- Tracker: one Kalman filter (constant-velocity, state
  [cx, cy, w, h, vx, vy, vw, vh]) per subject, greedy cost
  association (centre distance + IoU, same-kind only), a track
  confirmed after 2 hits, kept alive through occlusion for up to
  ``OCCLUSION_MAX_MISSES`` samples on Kalman prediction alone, and
  re-identified by proximity when the subject returns — the same id
  survives a brief leave-frame. A track gone longer than that is
  dropped; a later reappearance is honestly a new id.
- Active speaker: for every detected face the mouth region (lower
  part of the face box) is scored by frame-difference energy against
  the previous sampled frame. When the clip's audio is speech in a
  window (``reframe.audio_activity``) AND one face's mouth energy is
  distinctly the highest, that face is the speaker. Still photos
  (no mouth movement at all) honestly yield no speaker pick.
- Dynamic zoom: the crop width follows the subject's size — a small
  / distant subject gets a tighter crop (zoom < 1) so it fills the
  vertical frame, a large subject keeps the full crop (zoom 1).
  Zoom is a per-sample value, smoothed, clamped to [0.5, 1.0].
- Non-face following: when no face is found, the largest moving
  blob (delayed frame-difference foreground) is fed to the same
  tracker as an ``object`` track, so a prominent moving subject
  is followed instead of falling back to the centre crop.

All boxes are (x, y, w, h) as fractions of the frame (0-1). Nothing
here raises for a video problem — helpers return empty / None and the
caller falls back. No fake numbers: every score is measured from the
frames or audio actually read.
"""

import math

# --- tuning (config values, not hardcoded magic in the call sites) ----
DETECT_MIN_SIZE = (30, 30)      # min face box, px, on the downscaled frame
DETECT_SCALE_FACTOR = 1.1       # Haar scale step: 1.2 MISSES the moving
                                # test face (measured: 0/5 frames at 1.2
                                # vs 5/5 at 1.1) — recall beats speed here
DETECT_MIN_NEIGHBORS = 5
NMS_IOU = 0.4                   # boxes overlapping more than this are one face
ASSOC_MAX_DIST = 0.30           # max centre travel (frame fractions) to match
ASSOC_MIN_IOU = 0.02            # ... or this IoU, for a slow large subject
CONFIRM_HITS = 2                # hits before a track counts as confirmed
OCCLUSION_MAX_MISSES = 8        # samples a track survives with no detection
MOUTH_MIN_ENERGY = 0.08         # mean |diff|/255 in the mouth ROI that counts
MOUTH_MIN_MARGIN = 0.03         # ... and by this much over the runner-up
MOUTH_MIN_RATIO = 1.5           # ... and 1.5x the runner-up
OBJECT_MIN_AREA = 0.005         # motion blob must cover >= 0.5% of the frame
OBJECT_MAX_AREA = 0.35          # ... and <= 35% (a whole-scene change is not a subject)
OBJECT_MAX_FG_FRACTION = 0.15   # changed pixels must be <= 15% of the
                                # frame — a single subject on a static
                                # background; a busy pattern / panning
                                # camera is far above this and is rejected
OBJECT_DELAY_SAMPLES = 2        # compare against the frame 2 samples ago
                                # (0.25s at 8 fps): the motion spans the
                                # object's leading + trailing edges
OBJECT_DIFF_THRESH = 25         # absdiff grey level that counts as motion
ZOOM_MIN = 0.5                  # tightest crop (half the base crop width)
ZOOM_MAX = 1.0                  # full base crop width
ZOOM_TARGET_FACE_SHARE = 0.38   # face width as a share of the crop width

_FACE_CASCADES = (
    "haarcascade_frontalface_default.xml",
    "haarcascade_frontalface_alt2.xml",
    "haarcascade_profileface.xml",
)

_classifiers = {}


def _get_classifier(name: str):
    """Lazy-load one Haar cascade (comes with OpenCV)."""
    clf = _classifiers.get(name)
    if clf is None:
        import cv2

        clf = cv2.CascadeClassifier(cv2.data.haarcascades + name)
        _classifiers[name] = clf
    if clf.empty():
        raise RuntimeError(f"Face-detection model file is missing: {name}.")
    return clf


# --- geometry helpers (pure python, no cv2/numpy) -------------------------

def iou(a: tuple, b: tuple) -> float:
    """Intersection-over-union of two (x, y, w, h) boxes, 0-1."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x0, y0 = max(ax, bx), max(ay, by)
    x1, y1 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def centre_dist(a: tuple, b: tuple) -> float:
    """Centre distance of two (x, y, w, h) boxes, frame fractions."""
    return math.hypot((a[0] + a[2] / 2) - (b[0] + b[2] / 2),
                      (a[1] + a[3] / 2) - (b[1] + b[3] / 2))


def nms(boxes: list, iou_thresh: float = NMS_IOU) -> list:
    """De-duplicate overlapping boxes, largest first. ``boxes`` are
    dicts with x/y/w/h (fractions). Returns the kept boxes."""
    ordered = sorted(boxes, key=lambda b: b["w"] * b["h"], reverse=True)
    kept: list = []
    for box in ordered:
        a = (box["x"], box["y"], box["w"], box["h"])
        if all(iou(a, (k["x"], k["y"], k["w"], k["h"])) <= iou_thresh for k in kept):
            kept.append(box)
    return kept


# --- detection ---------------------------------------------------------------

def detect_faces(gray, frame_w: int, frame_h: int) -> list:
    """All faces in a downscaled greyscale frame. Frontal-default
    first; alt2 + profile (both orientations) only as a rescue pass
    when frontal finds nothing — the rescue costs ~2x the time, so
    it runs only where it can add a face. Returns [{x, y, w, h,
    kind: "face"}] in frame fractions. Never raises."""
    try:
        import cv2
    except ImportError:
        return []
    try:
        boxes: list = []

        def _run(clf, img, mirror: bool = False):
            found = clf.detectMultiScale(
                img, scaleFactor=DETECT_SCALE_FACTOR,
                minNeighbors=DETECT_MIN_NEIGHBORS, minSize=DETECT_MIN_SIZE)
            for x, y, w, h in found:
                fx = float(x) / frame_w
                if mirror:
                    fx = 1.0 - fx - float(w) / frame_w
                boxes.append({"x": fx, "y": float(y) / frame_h,
                              "w": float(w) / frame_w, "h": float(h) / frame_h,
                              "kind": "face"})

        _run(_get_classifier(_FACE_CASCADES[0]), gray)
        if not boxes:
            _run(_get_classifier(_FACE_CASCADES[1]), gray)
        if not boxes:
            profile = _get_classifier(_FACE_CASCADES[2])
            _run(profile, gray)
            _run(profile, cv2.flip(gray, 1), mirror=True)
        return nms(boxes)
    except Exception:  # noqa: BLE001 - detection unavailable, no faces
        return []


def mouth_motion_energy(prev_gray, gray, box: dict) -> float:
    """Mean absolute frame difference in the mouth region (lower
    middle of the face box), 0-1. ~0 for a still photo (compression
    noise only); clearly > 0 when lips actually move between the
    two sampled frames. 0.0 when there is no previous frame."""
    if prev_gray is None or gray is None:
        return 0.0
    try:
        import cv2

        h, w = gray.shape[:2]
        x0 = int(max(0, (box["x"] + box["w"] * 0.20) * w))
        x1 = int(min(w, (box["x"] + box["w"] * 0.80) * w))
        y0 = int(max(0, (box["y"] + box["h"] * 0.62) * h))
        y1 = int(min(h, (box["y"] + box["h"] * 0.95) * h))
        if x1 <= x0 or y1 <= y0:
            return 0.0
        diff = cv2.absdiff(prev_gray[y0:y1, x0:x1], gray[y0:y1, x0:x1])
        return float(diff.mean()) / 255.0
    except Exception:  # noqa: BLE001 - no mouth score, not a failure
        return 0.0


class MovingObjectDetector:
    """A prominent moving subject, from frame differencing against a
    DELAYED reference (the sampled frame 2 samples / 0.25s ago).
    A background model (MOG2) was tried first and rejected by
    measurement: it absorbs a slow object's interior within ~8
    frames, leaving only a thin leading strip (11px wide, aspect
    0.19) — not the subject. The delayed difference keeps BOTH
    edges forever: the changed pixels are the object's leading edge
    (where it is now) plus its trailing edge (where it was 0.25s
    ago), so the 2nd–98th percentile span of the changed pixels is
    the subject (plus a few pixels of motion). Percentiles (not
    min/max) keep one stray pixel from stretching the box. A busy
    pattern or a panning camera changes most of the frame, which
    the changed-fraction gate rejects outright; a static scene
    changes nothing and gives None. ``detect`` must be called on
    EVERY sampled frame (even when a face is present) to keep the
    reference fresh; the caller only USES the result when no face
    is found. ``reset`` on a scene cut (the old reference is
    meaningless)."""

    def __init__(self):
        self._history: list = []

    def reset(self) -> None:
        self._history = []

    def detect(self, gray) -> dict | None:
        if gray is None:
            return None
        try:
            import cv2
            import numpy as np

            self._history.append(gray)
            if len(self._history) > OBJECT_DELAY_SAMPLES + 1:
                self._history.pop(0)
            if len(self._history) <= OBJECT_DELAY_SAMPLES:
                return None
            ref = self._history[0]
            if ref.shape != gray.shape:
                return None
            diff = cv2.absdiff(ref, gray)
            _, mask = cv2.threshold(diff, OBJECT_DIFF_THRESH, 255, cv2.THRESH_BINARY)
            changed = mask > 0
            changed_fraction = float(changed.mean())
            if changed_fraction > OBJECT_MAX_FG_FRACTION:
                return None
            if changed_fraction < OBJECT_MIN_AREA:
                return None
            ys, xs = np.where(changed)
            if len(xs) < 20:
                return None
            x0, x1 = np.percentile(xs, [2, 98])
            y0, y1 = np.percentile(ys, [2, 98])
            h, w = gray.shape[:2]
            bw, bh = max(1.0, x1 - x0), max(1.0, y1 - y0)
            if not (OBJECT_MIN_AREA <= float(bw * bh) / float(h * w) <= OBJECT_MAX_AREA):
                return None
            aspect = bw / max(bh, 1.0)
            if not (0.2 <= aspect <= 5.0):
                return None
            return {"x": float(x0) / w, "y": float(y0) / h,
                    "w": float(bw) / w, "h": float(bh) / h,
                    "kind": "object"}
        except Exception:  # noqa: BLE001 - no object, not a failure
            return None


# --- active-speaker selection (pure function, unit-testable) -----------------

def select_speaker(energies: dict, speech_active: bool) -> tuple:
    """Pick the speaking track from {track_id: mouth energy}.
    Returns (track_id | None, confidence 0-1, reason). A pick needs
    speech in the window AND one face's mouth energy clearly above
    the rest; otherwise (None, 0.0, reason) — never a guess."""
    if not speech_active:
        return None, 0.0, "no speech in this window"
    if not energies:
        return None, 0.0, "no faces with a mouth score"
    ranked = sorted(energies.items(), key=lambda kv: kv[1], reverse=True)
    best_id, best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if best < MOUTH_MIN_ENERGY:
        return None, 0.0, "no face showed mouth movement while speech was present"
    if best - second < MOUTH_MIN_MARGIN or best < MOUTH_MIN_RATIO * max(second, 1e-6):
        return None, 0.0, "mouth movement did not single out one face"
    confidence = round(min(1.0, best / (MOUTH_MIN_ENERGY * 3.0)), 2)
    return best_id, confidence, "mouth movement while speech was present"


# --- dynamic zoom (pure function, unit-testable) ------------------------------

def dynamic_zoom(subject_w_frac: float, crop_w_frac: float,
                 target_share: float = ZOOM_TARGET_FACE_SHARE) -> float:
    """Crop-width scale for a subject of width ``subject_w_frac``
    (frame fractions) in a base crop of width ``crop_w_frac``. The
    subject should fill ``target_share`` of the crop width: a small
    / distant subject gets a tighter crop (zoom < 1), a subject
    already that big or bigger keeps the full crop (zoom 1)."""
    if subject_w_frac <= 0 or crop_w_frac <= 0:
        return 1.0
    desired_crop = subject_w_frac / max(target_share, 1e-6)
    zoom = desired_crop / crop_w_frac
    return round(max(ZOOM_MIN, min(ZOOM_MAX, zoom)), 3)


# --- Kalman multi-object tracker ----------------------------------------------

class _KalmanBox:
    """Constant-velocity Kalman filter over [cx, cy, w, h]. Numpy is
    imported lazily so this module stays importable without it."""

    def __init__(self, box: tuple, dt: float = 0.125):
        import numpy as np

        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        self._np = np
        self.x = np.array([cx, cy, box[2], box[3], 0, 0, 0, 0], dtype=float)
        self.P = np.eye(8) * 0.05
        self._dt = dt
        self._build(dt)

    def _build(self, dt: float):
        np = self._np
        self._dt = dt
        F = np.eye(8)
        for i in range(4):
            F[i, i + 4] = dt
        self.F = F
        q = np.array([1e-3, 1e-3, 1e-3, 1e-3, 1e-2, 1e-2, 1e-2, 1e-2])
        self.Q = np.diag(q)
        self.H = np.zeros((4, 8))
        self.H[0, 0] = self.H[1, 1] = self.H[2, 2] = self.H[3, 3] = 1.0
        self.R = np.eye(4) * 0.01

    def predict(self, dt: float):
        np = self._np
        if abs(dt - self._dt) > 1e-9:
            self._build(dt)
        self.x = self.F @ self.x
        self.P = self.F @ self.P @ self.F.T + self.Q

    def update(self, box: tuple):
        np = self._np
        z = np.array([box[0] + box[2] / 2, box[1] + box[3] / 2,
                      box[2], box[3]], dtype=float)
        y = z - self.H @ self.x
        S = self.H @ self.P @ self.H.T + self.R
        K = self.P @ self.H.T @ np.linalg.inv(S)
        self.x = self.x + K @ y
        self.P = (np.eye(8) - K @ self.H) @ self.P

    def box(self) -> tuple:
        cx, cy, w, h = (float(v) for v in self.x[:4])
        return (max(0.0, cx - w / 2), max(0.0, cy - h / 2),
                max(0.01, w), max(0.01, h))


class Track:
    """One subject: its Kalman filter, identity and hit history."""

    def __init__(self, track_id: int, box: tuple, kind: str, t: float):
        self.id = track_id
        self.kind = kind
        self.kf = _KalmanBox(box)
        self.box = box
        self.hits = 1
        self.misses = 0
        self.age = 1
        self.last_t = t
        self.first_t = t

    @property
    def confirmed(self) -> bool:
        return self.hits >= CONFIRM_HITS

    @property
    def centre(self) -> tuple:
        b = self.box
        return (b[0] + b[2] / 2, b[1] + b[3] / 2)


class MultiObjectTracker:
    """Greedy-association multi-object tracker with identity
    persistence. ``update(detections, t)`` returns (tracks,
    assignment) where tracks are the live Track objects (predicted
    boxes for occluded ones included) and assignment maps
    detection index -> track id."""

    def __init__(self):
        self.tracks: list[Track] = []
        self._next_id = 1

    def reset(self) -> None:
        """Scene cut: identities do not survive a cut."""
        self.tracks = []

    def update(self, detections: list, t: float, dt: float = 0.125) -> tuple:
        for tr in self.tracks:
            tr.kf.predict(dt)
            tr.box = tr.kf.box()
            tr.age += 1
        # Greedy assignment: cheapest (distance + IoU) pair first.
        pairs = []
        for ti, tr in enumerate(self.tracks):
            for di, det in enumerate(detections):
                if det.get("kind", "face") != tr.kind:
                    continue
                dbox = (det["x"], det["y"], det["w"], det["h"])
                dist = centre_dist(tr.box, dbox)
                overlap = iou(tr.box, dbox)
                if dist < ASSOC_MAX_DIST or overlap > ASSOC_MIN_IOU:
                    pairs.append((dist + (1.0 - overlap) * 0.5, ti, di))
        pairs.sort()
        used_tracks: set = set()
        used_dets: set = set()
        assignment: dict = {}
        for _cost, ti, di in pairs:
            if ti in used_tracks or di in used_dets:
                continue
            used_tracks.add(ti)
            used_dets.add(di)
            assignment[di] = self.tracks[ti].id
            tr = self.tracks[ti]
            det = detections[di]
            tr.kf.update((det["x"], det["y"], det["w"], det["h"]))
            tr.box = tr.kf.box()
            tr.hits += 1
            tr.misses = 0
            tr.last_t = t
        for ti, tr in enumerate(self.tracks):
            if ti not in used_tracks:
                tr.misses += 1
        self.tracks = [tr for tr in self.tracks if tr.misses <= OCCLUSION_MAX_MISSES]
        for di, det in enumerate(detections):
            if di in used_dets:
                continue
            tr = Track(self._next_id, (det["x"], det["y"], det["w"], det["h"]),
                       det.get("kind", "face"), t)
            self._next_id += 1
            self.tracks.append(tr)
            assignment[di] = tr.id
        return list(self.tracks), assignment

    def main_track(self, prefer_id: int | None = None) -> Track | None:
        """The subject to centre on: the preferred (speaking) track
        when it is live, else the largest confirmed face, else the
        largest live face, else the largest live object. None when
        no track is live."""
        live = [tr for tr in self.tracks if tr.misses == 0 or tr.misses <= OCCLUSION_MAX_MISSES]
        if not live:
            return None
        if prefer_id is not None:
            for tr in live:
                if tr.id == prefer_id:
                    return tr
        faces = [tr for tr in live if tr.kind == "face"]
        pool = faces or live
        confirmed = [tr for tr in pool if tr.confirmed] or pool
        return max(confirmed, key=lambda tr: tr.box[2] * tr.box[3])
