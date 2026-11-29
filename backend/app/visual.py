"""Multimodal highlights for ShortSage (Step 3a).

Until now analysis was audio-only: ffmpeg pulled the audio
(``audio.py``), only transcript segments reached highlight
selection, and every AI prompt was text-only. This module adds
the visual half:

1. ``extract_frames`` — one still per transcript segment, taken at
   the segment midpoint with real ffmpeg, so every frame's
   timestamp is ALIGNED to the segment it illustrates. Bounded:
   at most ``max_frames`` frames (default 24); when a video has
   more segments than that, evenly-spaced segments are sampled.
   Frames are downscaled (default 320 px wide, JPEG quality 5)
   so a vision call stays cheap. Frames live in a temp dir the
   caller owns — call ``cleanup_frame_set`` when done.
2. ``detect_scene_cuts`` — ffmpeg scene detection
   (``select='gt(scene,threshold)'``) returning cut timestamps.
   A cut inside a segment is recorded on its frame: a visual
   change mid-segment is signal, not noise.
3. ``score_segments_visual`` — sends the frames + their segment
   text to the Gemini vision model (``ai_providers.GeminiProvider.
   generate_with_images``: stored key via SDK, else the connected
   Gemini credential via ``gemini_connector``) and returns a
   per-segment visual sub-score 0-100. A 429 or any provider
   failure NEVER raises out of here: it returns status
   "rate_limited" / "failed" and the caller falls back to
   text-only scoring — the analysis still delivers highlights.

The scores are fused into virality by
``virality.apply_visual_to_highlights`` (called from
``ai_providers.suggest_highlights_with_fallback``). Fusion changes
scores, never which clips are picked.

Nothing here is faked: a frame is a real ffmpeg still, a score is
a real model reply (or an honest "unavailable" status), and every
failure is reported, never silently replaced with a number.
"""
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile

logger = logging.getLogger("shortsage.visual")

# Bounds: keep the vision call cheap. 24 frames max per video
# (one per segment, sampled down when there are more segments),
# 320 px wide JPEGs, at most 16 images actually sent to the model
# (evenly sub-sampled when more were extracted).
DEFAULT_MAX_FRAMES = 24
DEFAULT_FRAME_WIDTH = 320
DEFAULT_JPEG_QUALITY = 5  # ffmpeg -q:v (2 best … 31 worst)
VISION_MAX_IMAGES = 16
FFMPEG_TIMEOUT_SECONDS = 300
SCENE_CUT_THRESHOLD = 0.4
SCENE_CUT_MIN_GAP_SEC = 2.0


def _ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _pick_segment_indices(n_segments: int, max_frames: int) -> list[int]:
    """Evenly-spaced segment indices, at most max_frames of them,
    always including the first and last segment when there is more
    than one. Deterministic — the same transcript always yields
    the same frames."""
    if n_segments <= 0 or max_frames <= 0:
        return []
    if n_segments <= max_frames:
        return list(range(n_segments))
    if max_frames == 1:
        return [0]
    indices: list[int] = []
    for k in range(max_frames):
        idx = round(k * (n_segments - 1) / (max_frames - 1))
        if not indices or idx > indices[-1]:
            indices.append(idx)
    return indices


def _segment_midpoint(seg: dict, duration_sec: float) -> float | None:
    try:
        start = float(seg.get("start") or 0)
        end = float(seg.get("end") or 0)
    except (TypeError, ValueError):
        return None
    if end <= start:
        return None
    mid = (start + end) / 2.0
    if duration_sec and duration_sec > 0:
        mid = max(0.05, min(mid, duration_sec - 0.05))
    return max(0.05, mid)


def extract_frames(video_path: str, segments: list[dict], duration_sec: float,
                   max_frames: int = DEFAULT_MAX_FRAMES,
                   width: int = DEFAULT_FRAME_WIDTH) -> dict:
    """Extract one still per sampled transcript segment at the
    segment midpoint. Returns {"frames": [...], "tmpdir": str,
    "requested": int, "skipped": int} where each frame is
    {"timestamp", "segment_index", "path", "scene_cut": bool}.
    Raises ValueError when the video cannot be read or ffmpeg is
    missing. Individual frame failures are counted in "skipped"
    (a corrupt seek position must not kill the whole analysis);
    when NO frame at all could be extracted, ValueError is raised.
    The caller owns the temp dir — call ``cleanup_frame_set``."""
    if not os.path.exists(video_path):
        raise ValueError("Could not read the video file for visual analysis.")
    if not _ffmpeg_available():
        raise ValueError("Visual analysis is unavailable — ffmpeg is not installed on this server.")
    segments = [s for s in (segments or []) if isinstance(s, dict)]
    if not segments:
        raise ValueError("Visual analysis needs transcript segments to align frames to.")
    try:
        max_frames = int(max_frames)
    except (TypeError, ValueError):
        max_frames = DEFAULT_MAX_FRAMES
    max_frames = max(1, min(max_frames, 64))
    try:
        width = int(width)
    except (TypeError, ValueError):
        width = DEFAULT_FRAME_WIDTH
    width = max(160, min(width, 640))
    indices = _pick_segment_indices(len(segments), max_frames)
    tmpdir = tempfile.mkdtemp(prefix="shortsage-frames-")
    frames: list[dict] = []
    skipped = 0
    try:
        for pos, idx in enumerate(indices):
            mid = _segment_midpoint(segments[idx], float(duration_sec or 0))
            if mid is None:
                skipped += 1
                continue
            out_path = os.path.join(tmpdir, f"frame_{pos:03d}_seg{idx:04d}.jpg")
            try:
                proc = subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-y",
                        "-ss", f"{mid:.3f}",
                        "-i", video_path,
                        "-frames:v", "1",
                        "-q:v", str(DEFAULT_JPEG_QUALITY),
                        "-vf", f"scale={width}:-1",
                        out_path,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=FFMPEG_TIMEOUT_SECONDS,
                )
            except (subprocess.TimeoutExpired, OSError):
                skipped += 1
                continue
            if proc.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
                skipped += 1
                continue
            frames.append({
                "timestamp": round(mid, 3),
                "segment_index": idx,
                "path": out_path,
                "scene_cut": False,
            })
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    if not frames:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise ValueError("Could not extract any frames from this video.")
    return {"frames": frames, "tmpdir": tmpdir,
            "requested": len(indices), "skipped": skipped}


def cleanup_frame_set(frame_set: dict | None) -> None:
    """Delete a frame set's temp dir. Safe to call with None or an
    already-cleaned set."""
    if not frame_set:
        return
    tmpdir = frame_set.get("tmpdir")
    if tmpdir:
        shutil.rmtree(tmpdir, ignore_errors=True)


def detect_scene_cuts(video_path: str, threshold: float = SCENE_CUT_THRESHOLD,
                      min_gap_sec: float = SCENE_CUT_MIN_GAP_SEC) -> list[float]:
    """Scene-cut timestamps via ffmpeg's scene filter. Returns a
    sorted list of seconds (cuts closer than ``min_gap_sec`` apart
    are merged — a flash frame is not a scene change). Raises
    ValueError when the video cannot be read or ffmpeg is missing;
    returns [] when the video has no detectable cuts."""
    if not os.path.exists(video_path):
        raise ValueError("Could not read the video file for scene detection.")
    if not _ffmpeg_available():
        raise ValueError("Scene detection is unavailable — ffmpeg is not installed on this server.")
    try:
        threshold = float(threshold)
    except (TypeError, ValueError):
        threshold = SCENE_CUT_THRESHOLD
    threshold = max(0.1, min(threshold, 0.9))
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "info", "-i", video_path,
                "-vf", f"select='gt(scene,{threshold:.2f})',showinfo",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as e:
        raise ValueError("Scene detection is unavailable — ffmpeg is not installed on this server.") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError("Scene detection timed out — the video may be too long or damaged.") from e
    cuts: list[float] = []
    for match in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr or ""):
        try:
            cuts.append(float(match.group(1)))
        except ValueError:
            continue
    cuts.sort()
    merged: list[float] = []
    for cut in cuts:
        if not merged or cut - merged[-1] >= min_gap_sec:
            merged.append(round(cut, 3))
    return merged


def mark_scene_cuts(frame_set: dict, cuts: list[float], segments: list[dict]) -> dict:
    """Flag frames whose segment contains a scene cut. A cut inside
    a segment means the picture changes mid-segment — the vision
    prompt gets that flag, and the analysis record keeps it.
    Returns the same frame set (frames updated in place)."""
    if not frame_set or not cuts:
        return frame_set
    for frame in frame_set.get("frames") or []:
        idx = frame.get("segment_index")
        if idx is None or idx >= len(segments or []):
            continue
        try:
            start = float(segments[idx].get("start") or 0)
            end = float(segments[idx].get("end") or 0)
        except (TypeError, ValueError):
            continue
        frame["scene_cut"] = any(start <= c < end for c in cuts)
    return frame_set


_VISION_PROMPT = """You are an editor judging how VISUALLY engaging short video moments are — not the words, the PICTURE.
Below are still frames from a video, each labelled with its timestamp and the words spoken at that moment.
For EACH frame, give a visual_score 0-100 plus a one-line visual_reason:
- 90+: striking picture — clear action, strong facial expression or emotion, a visible demonstration, on-screen text/graphics that carry the point, a dramatic scene change.
- 70-89: lively picture — movement, a face on camera with expression, a visible object or location change.
- 50-69: ordinary picture — a person talking to camera, a static scene, nothing moves or changes.
- Below 50: weak picture — empty frame, blurry or dark shot, a static slide, a frozen face, dead visual.
Score ONLY what you see in the frame — never the words. A gripping sentence over a static talking head is a LOW visual score; a plain sentence over a dramatic visual is a HIGH one.
Answer with JSON ONLY: a list like [{{"segment_index": 0, "visual_score": 82, "visual_reason": "Close-up, strong expression, hand gesture"}}].
No markdown fences, no extra text.
Frames:
{frames}
"""


def build_vision_prompt(frames: list[dict], segments: list[dict]) -> str:
    """The vision prompt: one line per frame with its timestamp,
    segment index, spoken text, and whether its segment contains
    a scene cut. Pure — unit-testable without a key."""
    lines = []
    for frame in frames:
        idx = frame.get("segment_index")
        text = ""
        if isinstance(idx, int) and 0 <= idx < len(segments or []):
            text = str(segments[idx].get("text") or "").strip()
        cut_note = " [scene changes inside this segment]" if frame.get("scene_cut") else ""
        lines.append(
            f"- Frame at {float(frame.get('timestamp') or 0):.1f}s "
            f"(segment {idx}): \"{text[:200]}\"{cut_note}"
        )
    return _VISION_PROMPT.format(frames="\n".join(lines))


def parse_visual_scores(text: str, n_segments: int) -> tuple[dict[int, int], dict[int, str]]:
    """Parse the vision model's JSON reply into ({segment_index:
    visual_score}, {segment_index: reason}). Tolerant of markdown
    fences; clamps scores to 0-100; drops entries with a missing /
    out-of-range segment index or an unusable score. Pure."""
    scores: dict[int, int] = {}
    reasons: dict[int, str] = {}
    if not text:
        return scores, reasons
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip())
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        raw = json.loads(cleaned)
    except ValueError:
        return scores, reasons
    if not isinstance(raw, list):
        return scores, reasons
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("segment_index"))
            score = int(round(float(item.get("visual_score"))))
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= n_segments:
            continue
        scores[idx] = max(0, min(100, score))
        reason = str(item.get("visual_reason") or "").strip()
        if reason:
            reasons[idx] = reason[:200]
    return scores, reasons


def _subsample_frames(frames: list[dict], max_images: int) -> list[dict]:
    """Evenly sub-sample frames to at most max_images for the
    vision call (token/cost bound). Keeps first and last."""
    if len(frames) <= max_images:
        return list(frames)
    picked: list[dict] = []
    for k in range(max_images):
        idx = round(k * (len(frames) - 1) / (max_images - 1))
        if not picked or picked[-1] is not frames[idx]:
            picked.append(frames[idx])
    return picked


def score_segments_visual(frame_set: dict | None, segments: list[dict],
                          provider=None, max_images: int = VISION_MAX_IMAGES) -> dict:
    """Score the extracted frames with the vision model. Returns
    {"scores": {segment_index: 0-100}, "reasons": {...},
    "status": str, "error": str|None, "frames_sent": int}.
    Status is "ok", "not_configured" (no AI provider at all),
    "rate_limited" (Google 429 — caller falls back to text-only,
    never retries), "failed" (provider error / unreadable reply),
    or "skipped" (no frames / no segments). Never raises for
    provider failures — a visual failure must not fail analysis."""
    segments = [s for s in (segments or []) if isinstance(s, dict)]
    frames = (frame_set or {}).get("frames") or []
    if not frames or not segments:
        return {"scores": {}, "reasons": {}, "status": "skipped",
                "error": "No frames or no transcript segments to score.",
                "frames_sent": 0}
    if provider is None:
        try:
            from . import ai_providers as ai_mod
            provider = ai_mod.get_provider()
        except Exception as e:  # noqa: BLE001 - provider import failure is "not configured"
            logger.warning("visual scoring unavailable: %s", e)
            return {"scores": {}, "reasons": {}, "status": "not_configured",
                    "error": "AI visual scoring is not set up yet.",
                    "frames_sent": 0}
    try:
        configured = provider.configured()
    except Exception:  # noqa: BLE001
        configured = False
    if not configured:
        return {"scores": {}, "reasons": {}, "status": "not_configured",
                "error": None, "frames_sent": 0}
    send = _subsample_frames(frames, max_images)
    images: list[tuple[str, bytes]] = []
    for frame in send:
        try:
            with open(frame["path"], "rb") as f:
                raw = f.read()
        except OSError:
            continue
        if raw:
            images.append(("image/jpeg", raw))
    if not images:
        return {"scores": {}, "reasons": {}, "status": "failed",
                "error": "No frame files could be read for visual scoring.",
                "frames_sent": 0}
    prompt = build_vision_prompt(send, segments)
    try:
        text = provider.generate_with_images(prompt, images)
    except ValueError as e:
        message = str(e)
        if "rate-limit" in message.lower():
            logger.warning("visual scoring rate-limited, falling back to text-only")
            return {"scores": {}, "reasons": {}, "status": "rate_limited",
                    "error": message, "frames_sent": len(images)}
        logger.warning("visual scoring failed: %s", message)
        return {"scores": {}, "reasons": {}, "status": "failed",
                "error": message, "frames_sent": len(images)}
    except Exception as e:  # noqa: BLE001 - any other vision failure is a fallback, not a job failure
        logger.warning("visual scoring failed: %s", e)
        return {"scores": {}, "reasons": {}, "status": "failed",
                "error": str(e), "frames_sent": len(images)}
    scores, reasons = parse_visual_scores(text or "", len(segments))
    if not scores:
        return {"scores": {}, "reasons": {}, "status": "failed",
                "error": "The vision reply had no usable per-segment scores.",
                "frames_sent": len(images)}
    return {"scores": scores, "reasons": reasons, "status": "ok",
            "error": None, "frames_sent": len(images)}
