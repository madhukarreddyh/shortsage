"""Filler-word and silence removal for rendered clips (Phase 2).

A per-clip option, OFF by default. The user toggles "Remove
silences" and/or "Remove filler words" in the clip editor, sees a
preview (how many seconds will be removed, original vs cleaned
length), and presses Clean. Cleaning re-renders ONLY — it never
re-transcribes and never charges processing minutes.

How it works:
- Silence: FFmpeg silencedetect on the source video (threshold and
  minimum length from admin settings). 0.25 s of the silence is kept
  at each cut so speech never sounds clipped.
- Filler words: the word-level timestamps faster-whisper already
  produced (the same ones the animated captions use). Only words on
  the per-language filler list are removed — never anything else.
  Hindi and Telugu lists start empty ("Beta") and remove nothing.
- Cutting: the keep-segments list is rendered with FFmpeg
  (trim/concat + a 30 ms crossfade at each joint, audio AND video,
  so the two never drift). Captions are re-timed onto the shortened
  clip by mapping original word times to new times.
- Safeguards: never more than max_remove_share (default 35%) of a
  clip; a cleaned clip shorter than min_clip_seconds warns the user.
- The cleaned clip is a NEW clip record whose original_clip_id
  points at the source clip; the original stays untouched, and
  "Undo / use original" deletes the cleaned copy.
- Every output is ffprobe-validated (duration, dimensions, audio);
  a failed validation fails the job and keeps the previous version.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import analysis as analysis_mod
from . import caption_style as caption_style_mod
from . import filler_words as filler_words_mod
from . import projects as projects_mod
from . import publish_settings as publish_settings_mod
from . import ratios as ratios_mod
from . import render as render_mod
from .queue import enqueue
from . import progress as progress_mod

# 30 ms crossfade at each joint (audio acrossfade + video xfade).
CROSSFADE_SEC = 0.03
# Keep-segments shorter than this are not worth cutting around.
_MIN_KEEP_SEC = 0.1

# Strength presets: how aggressively to cut. "normal" uses the admin
# silence defaults; gentle only takes long silences and clear
# fillers; strong takes shorter silences and every listed filler.
STRENGTHS = {
    "gentle": {"silence_min_seconds": 1.2, "filler_min_duration": 0.30},
    "normal": {"silence_min_seconds": None, "filler_min_duration": 0.15},
    "strong": {"silence_min_seconds": 0.4, "filler_min_duration": 0.0},
}

# --- clip_edits store (JSON, like the other Phase 2 stores) ---------
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_CLIP_EDITS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
EDITS_PATH = DATA_DIR / "clip_edits.json"
_LOCK = threading.RLock()


def _load_edits() -> dict:
    if EDITS_PATH.exists():
        try:
            with open(EDITS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_edits(edits: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = EDITS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(edits, f, indent=2)
    os.replace(tmp, EDITS_PATH)


def save_edit(record: dict) -> dict:
    """Store one clip_edits row (keyed by the cleaned clip id)."""
    with _LOCK:
        edits = _load_edits()
        edits[record["clip_id"]] = record
        _save_edits(edits)
    return record


def get_edit(clip_id: str) -> dict | None:
    with _LOCK:
        return _load_edits().get(clip_id)


def delete_edit(clip_id: str) -> bool:
    with _LOCK:
        edits = _load_edits()
        if clip_id not in edits:
            return False
        del edits[clip_id]
        _save_edits(edits)
    return True


def _strength_settings(strength: str) -> dict:
    name = (strength or "normal").strip().lower()
    if name not in STRENGTHS:
        raise ValueError("Strength must be gentle, normal or strong.")
    settings = publish_settings_mod.get_settings()
    preset = STRENGTHS[name]
    min_silence = preset["silence_min_seconds"]
    if min_silence is None:
        min_silence = float(settings.get("silence_min_seconds") or 0.7)
    return {
        "name": name,
        "silence_min_seconds": float(min_silence),
        "silence_threshold_db": float(settings.get("silence_threshold_db") or -35),
        "silence_padding_seconds": float(settings.get("silence_padding_seconds") or 0.25),
        "filler_min_duration": float(preset["filler_min_duration"]),
        "max_remove_share": float(settings.get("max_remove_share") or 0.35),
        "min_clip_seconds": float(settings.get("min_clip_seconds") or 5.0),
    }


# --- detection ---------------------------------------------------------

_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)")


def detect_silences(source_path: str, threshold_db: float, min_silence: float,
                    win_start: float, win_end: float, timeout: int = 300) -> list[tuple[float, float]]:
    """Silence intervals inside [win_start, win_end] (source time).
    Runs FFmpeg silencedetect over the file and clips the results to
    the window. Raises ValueError when FFmpeg cannot read the file."""
    cmd = ["ffmpeg", "-hide_banner", "-i", str(source_path),
           "-af", f"silencedetect=noise={threshold_db}dB:d={min_silence}",
           "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise ValueError("Silence detection timed out — the video is too long to scan.") from e
    except FileNotFoundError as e:
        raise ValueError("FFmpeg is not available on this server.") from e
    stderr = proc.stderr or ""
    intervals: list[tuple[float, float]] = []
    open_start: float | None = None
    for line in stderr.splitlines():
        m = _SILENCE_START_RE.search(line)
        if m:
            open_start = float(m.group(1))
            continue
        m = _SILENCE_END_RE.search(line)
        if m and open_start is not None:
            intervals.append((open_start, float(m.group(1))))
            open_start = None
    if open_start is not None:
        # File ended mid-silence: close it at the window end.
        intervals.append((open_start, win_end))
    clipped = []
    for s, e in intervals:
        s = max(s, win_start)
        e = min(e, win_end)
        if e - s >= 0.05:
            clipped.append((round(s, 3), round(e, 3)))
    return clipped


def filler_intervals(words: list[dict], language: str, min_duration: float) -> list[tuple[float, float]]:
    """Intervals to cut for filler words: only words on the
    language's list, at least min_duration long. An empty list (Hindi
    / Telugu before an admin adds words) removes nothing."""
    out = []
    for w in words:
        text = str(w.get("word") or "")
        if not filler_words_mod.is_filler(text, language):
            continue
        s = float(w.get("start") or 0)
        e = float(w.get("end") or 0)
        if e - s < min_duration:
            continue
        if e > s:
            out.append((round(s, 3), round(e, 3)))
    return out


def _merge(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Merge overlapping/touching intervals, sorted."""
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged = [list(ordered[0])]
    for s, e in ordered[1:]:
        if s <= merged[-1][1] + 0.001:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(round(s, 3), round(e, 3)) for s, e in merged]


def build_keep_segments(win_start: float, win_end: float,
                        remove: list[tuple[float, float]],
                        max_remove_share: float) -> dict:
    """Complement of the remove intervals inside the window, with the
    removal cap enforced (largest intervals first) and slivers
    shorter than 0.1 s dropped. Returns {keep, removed, removed_seconds,
    cleaned_seconds, capped, skipped_seconds} — times are source time
    for keep/removed; cleaned_seconds is the output length (the 30 ms
    crossfade at each joint shortens it slightly)."""
    window = max(0.0, win_end - win_start)
    merged = _merge([(max(s, win_start), min(e, win_end)) for s, e in remove
                     if min(e, win_end) - max(s, win_start) > 0])
    total_remove = sum(e - s for s, e in merged)
    allowance = window * max_remove_share
    capped = False
    skipped_seconds = 0.0
    applied = merged
    if total_remove > allowance and merged:
        capped = True
        # Largest intervals first until the allowance runs out. An
        # interval bigger than the remaining allowance is TRUNCATED
        # to it (from its start) instead of skipped — otherwise a
        # single long silence would remove nothing at all.
        ordered = sorted(merged, key=lambda iv: iv[1] - iv[0], reverse=True)
        kept: list[tuple[float, float]] = []
        used = 0.0
        for s, e in ordered:
            if used >= allowance:
                break
            take = min(e - s, allowance - used)
            if take > 0:
                kept.append((s, s + take))
                used += take
        skipped_seconds = round(total_remove - used, 3)
        applied = _merge(kept)
    # Complement -> keep segments; drop slivers by folding them into
    # the removal (a 0.05 s kept sliver is not worth a cut around).
    changed = True
    keep = _complement(win_start, win_end, applied)
    while changed:
        changed = False
        for s, e in keep:
            if e - s < _MIN_KEEP_SEC:
                applied = _merge(applied + [(s, e)])
                keep = _complement(win_start, win_end, applied)
                changed = True
                break
    removed_seconds = round(sum(e - s for s, e in applied), 3)
    joints = max(0, len(keep) - 1)
    cleaned_seconds = round(max(0.0, window - removed_seconds - CROSSFADE_SEC * joints), 3)
    # The reported removal is the TOTAL shortening (the cuts plus the
    # 30 ms crossfade overlap at each joint), so the preview numbers
    # are self-consistent: original - removed == cleaned. The
    # per-source breakdowns (silence_seconds / filler_seconds) are
    # the cut sums only.
    removed_seconds = round(window - cleaned_seconds, 3)
    return {
        "keep": keep,
        "removed": applied,
        "removed_seconds": removed_seconds,
        "cleaned_seconds": cleaned_seconds,
        "capped": capped,
        "skipped_seconds": skipped_seconds,
    }


def _complement(win_start: float, win_end: float, remove: list[tuple[float, float]]) -> list[tuple[float, float]]:
    keep: list[tuple[float, float]] = []
    cursor = win_start
    for s, e in _merge(remove):
        if s > cursor:
            keep.append((round(cursor, 3), round(s, 3)))
        cursor = max(cursor, e)
    if cursor < win_end:
        keep.append((round(cursor, 3), round(win_end, 3)))
    return [(s, e) for s, e in keep if e - s > 0]


# --- caption re-timing ---------------------------------------------------

def remap_time(t: float, keep: list[tuple[float, float]]) -> float | None:
    """Map an original source time onto the cleaned timeline (None
    when the time was removed). Each joint before it shortens the
    output by the 30 ms crossfade."""
    offset = 0.0
    for i, (s, e) in enumerate(keep):
        if s <= t <= e:
            return round(offset + (t - s), 3)
        offset += (e - s) - CROSSFADE_SEC
    return None


def _clamped_remap(t: float, keep: list[tuple[float, float]], is_start: bool) -> float | None:
    """Remap a word edge, clamping to the nearest kept edge when the
    edge itself was removed (a word straddling a cut keeps the part
    that survives)."""
    direct = remap_time(t, keep)
    if direct is not None:
        return direct
    if is_start:
        for s, _e in keep:
            if s > t:
                return remap_time(s, keep)
        return None
    for s, e in reversed(keep):
        if e < t:
            return remap_time(e, keep)
    return None


def remap_segments(segments: list, keep: list[tuple[float, float]]) -> list[dict]:
    """Rebuild transcript segments on the cleaned timeline: words
    inside removed intervals are dropped, the rest are re-timed, and
    each sentence keeps its surviving words (in order)."""
    out = []
    for seg in segments or []:
        words = []
        for w in (seg.get("words") or []):
            ws = float(w.get("start") or 0)
            we = float(w.get("end") or 0)
            ns = _clamped_remap(ws, keep, True)
            ne = _clamped_remap(we, keep, False)
            if ns is None or ne is None or ne <= ns:
                continue
            words.append({"start": ns, "end": ne, "word": str(w.get("word") or "")})
        if not words:
            continue
        out.append({
            "start": words[0]["start"],
            "end": words[-1]["end"],
            "text": " ".join(w["word"] for w in words).strip(),
            "words": words,
        })
    return out


def _source_fps(probe: dict) -> float | None:
    """Frame rate of the source video (for the crossfade length)."""
    vstream = render_mod._video_stream(probe) if probe else None
    if not vstream:
        return None
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(vstream.get(key) or "")
        if "/" not in raw:
            continue
        try:
            num, den = raw.split("/", 1)
            fps = float(num) / float(den)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if fps > 0:
            return fps
    return None


# --- FFmpeg: build the cleaned source ------------------------------------

def build_clean_source(source_path: str, keep: list[tuple[float, float]], out_path: str,
                       timeout: int = 600) -> dict:
    """Concatenate the keep segments into one video with a 30 ms
    crossfade at each joint (audio acrossfade + video xfade, so audio
    and video stay in sync). Raises ValueError/RuntimeError on any
    failure. Returns ffprobe facts for the output."""
    if not keep:
        raise ValueError("Nothing to keep — the whole clip would be removed.")
    probe = render_mod._ffprobe(source_path)
    has_audio = render_mod._has_audio(probe)
    # The crossfade must last at least one video frame. A 30 ms video
    # dissolve is sub-frame at <=33 fps and ffmpeg's xfade then drops
    # the second input entirely (measured on a 25 fps source: a 0.03 s
    # xfade gave a 3.0 s video from a 4.87 s join, audio correct). So
    # the effective transition is max(30 ms, one frame). The audio
    # acrossfade uses the SAME duration, so audio and video stay in
    # sync. (The 30 ms nominal value is kept for the preview math and
    # caption re-timing; the difference is <=10 ms per joint.)
    fps = _source_fps(probe) or 25.0
    xf = max(CROSSFADE_SEC, round(1.0 / fps, 3))
    filters: list[str] = []
    for i, (s, e) in enumerate(keep):
        filters.append(f"[0:v]trim=start={s}:end={e},setpts=PTS-STARTPTS,format=yuv420p[v{i}]")
        if has_audio:
            filters.append(f"[0:a]atrim=start={s}:end={e},asetpts=PTS-STARTPTS[a{i}]")
    if len(keep) == 1:
        v_out = "[v0]"
        a_out = "[a0]" if has_audio else None
    else:
        # Video: chained xfade (one frame per joint, at least).
        v_out = "[v0]"
        running = keep[0][1] - keep[0][0]
        for j in range(1, len(keep)):
            offset = round(running - xf * j, 3)
            filters.append(f"{v_out}[v{j}]xfade=transition=fade:duration={xf}:offset={offset}[vx{j}]")
            v_out = f"[vx{j}]"
            running += keep[j][1] - keep[j][0]
        # Audio: chained acrossfade (same duration, so A/V stay in sync).
        a_out = "[a0]"
        for j in range(1, len(keep)):
            filters.append(f"{a_out}[a{j}]acrossfade=d={xf}:c1=tri:c2=tri[ax{j}]")
            a_out = f"[ax{j}]"
    chain = ";".join(filters)
    cmd = ["ffmpeg", "-hide_banner", "-y", "-i", str(source_path),
           "-filter_complex", chain,
           "-map", v_out]
    if has_audio and a_out:
        cmd += ["-map", a_out]
    cmd += ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out_path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise ValueError("Cleaning timed out — the clip is too long to clean.") from e
    if proc.returncode != 0:
        detail = (proc.stderr or "")[-500:]
        raise RuntimeError(f"Cleaning failed in FFmpeg. Detail: {detail}")
    facts = render_mod._ffprobe(str(out_path))
    vstream = render_mod._video_stream(facts)
    if vstream is None:
        raise RuntimeError("Cleaned clip has no video stream.")
    duration = float(facts.get("format", {}).get("duration") or 0)
    if duration <= 0:
        raise RuntimeError("Cleaned clip has no duration.")
    return {
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "duration_sec": round(duration, 3),
        "has_audio": render_mod._has_audio(facts),
    }


# --- preview (detection only, no render) ----------------------------------

def _load_clip_context(project_id: str, clip_id: str) -> tuple[dict, dict, list]:
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a finished clip can be cleaned.")
    if clip.get("cleaned"):
        raise ValueError("This clip is already cleaned — undo it to clean again from the original.")
    analysis = analysis_mod.load_analysis(project_id) or {}
    return project, clip, analysis.get("segments") or []


def preview_clean(project_id: str, clip_id: str, remove_silence: bool,
                  remove_fillers: bool, strength: str = "normal") -> dict:
    """Detection only: how much would be removed, and what would be
    left. No render, no new clip. Raises ValueError on bad input."""
    if not remove_silence and not remove_fillers:
        raise ValueError("Turn on 'Remove silences' or 'Remove filler words' first.")
    cfg = _strength_settings(strength)
    project, clip, segments = _load_clip_context(project_id, clip_id)
    win_start = float(clip.get("start") or 0)
    win_end = float(clip.get("end") or 0)
    if win_end <= win_start:
        raise ValueError("This clip has no duration.")
    window = win_end - win_start
    # Filler words are in the SPOKEN language (what the transcriber
    # heard), not the caption language the user picked for display —
    # so the analysis language leads and the caption code is only a
    # fallback. An unlisted/mis-detected language has an empty list,
    # so nothing is removed (Beta) — never the wrong list.
    language = ((analysis_mod.load_analysis(project_id) or {}).get("language")
                or clip.get("caption_code") or "en").lower()
    words = caption_style_mod.clip_words(segments, win_start, win_end)
    remove: list[tuple[float, float]] = []
    silence_seconds = 0.0
    filler_seconds = 0.0
    if remove_silence:
        try:
            source_path = str(render_mod._source_path(project))
        except ValueError as e:
            raise ValueError(str(e)) from e
        raw = detect_silences(source_path, cfg["silence_threshold_db"], cfg["silence_min_seconds"], win_start, win_end)
        pad = cfg["silence_padding_seconds"]
        padded = []
        for s, e in raw:
            ns, ne = s + pad, e - pad
            if ne - ns >= 0.05:
                padded.append((round(ns, 3), round(ne, 3)))
        silence_seconds = round(sum(e - s for s, e in padded), 3)
        remove.extend(padded)
    if remove_fillers:
        found = filler_intervals(words, language, cfg["filler_min_duration"])
        filler_seconds = round(sum(e - s for s, e in found), 3)
        remove.extend(found)
    built = build_keep_segments(win_start, win_end, remove, cfg["max_remove_share"])
    warnings: list[str] = []
    if built["cleaned_seconds"] < cfg["min_clip_seconds"]:
        warnings.append(
            f"The cleaned clip would be {built['cleaned_seconds']:.1f} seconds — shorter than the "
            f"{cfg['min_clip_seconds']:.0f}-second minimum. You can still clean it, but it may be too short to post.")
    if built["capped"]:
        warnings.append(
            f"Only {built['removed_seconds']:.1f} of {built['removed_seconds'] + built['skipped_seconds']:.1f} removable "
            f"seconds fit under the {int(cfg['max_remove_share'] * 100)}% cap — the rest stays in.")
    return {
        "clip_id": clip_id,
        "language": language,
        "filler_beta": filler_words_mod.is_beta(language),
        "original_seconds": round(window, 3),
        "silence_seconds": silence_seconds,
        "filler_seconds": filler_seconds,
        "removed_seconds": built["removed_seconds"],
        "cleaned_seconds": built["cleaned_seconds"],
        "removed_share": round(built["removed_seconds"] / window, 3) if window else 0,
        "capped": built["capped"],
        "skipped_seconds": built["skipped_seconds"],
        "warnings": warnings,
        "strength": cfg["name"],
    }


# --- clean job (re-render only, never re-transcribe, no minutes) ----------

def trigger_clean(clip_id: str, user_email: str | None, remove_silence: bool,
                  remove_fillers: bool, strength: str = "normal") -> dict:
    """Queue a clean job for one rendered clip. Returns
    {job, queue_position, clip} or raises ValueError (API: 422)."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be cleaned — this one did not finish rendering.")
    if clip.get("cleaned"):
        raise ValueError("This clip is already cleaned — undo it to clean again from the original.")
    if not remove_silence and not remove_fillers:
        raise ValueError("Turn on 'Remove silences' or 'Remove filler words' first.")
    _strength_settings(strength)  # validates the strength name
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="clean",
    )
    progress_mod.JOBS[job["id"]]["clean"] = {
        "clip_id": clip_id,
        "project_id": project_id,
        "remove_silence": bool(remove_silence),
        "remove_fillers": bool(remove_fillers),
        "strength": (strength or "normal").strip().lower(),
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_clean_job(job_id: str) -> None:
    """Queue-worker step: detect, cut and re-render one clip. The
    cleaned clip is a NEW clip record (original untouched); on any
    failure the job fails honestly and no clip is created. No
    transcription is started anywhere in this path."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("clean") or {}
    clip_id = spec.get("clip_id")
    project_id = spec.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not clip_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Cleaning stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    try:
        preview = preview_clean(project_id, clip_id,
                                bool(spec.get("remove_silence")), bool(spec.get("remove_fillers")),
                                str(spec.get("strength") or "normal"))
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Cleaning stopped: {e}", error=str(e))
        return
    if preview["removed_seconds"] < 0.05:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Nothing to remove — no silences or filler words were found in this clip.",
                                     error="Nothing to remove.")
        return
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Cleaning stopped: clip not found.", error="Clip not found.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Cleaning '{clip.get('title') or clip_id}' — removing {preview['removed_seconds']:.1f}s.",
                                 current_clip=1, total_clips=1)
    win_start = float(clip.get("start") or 0)
    win_end = float(clip.get("end") or 0)
    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    # Spoken language first (see preview_clean): filler words are in
    # what the transcriber heard, not the caption display language.
    language = (analysis.get("language") or clip.get("caption_code") or "en").lower()
    cfg = _strength_settings(str(spec.get("strength") or "normal"))
    words = caption_style_mod.clip_words(segments, win_start, win_end)
    remove: list[tuple[float, float]] = []
    if spec.get("remove_silence"):
        source_path = str(render_mod._source_path(project))
        raw = detect_silences(source_path, cfg["silence_threshold_db"], cfg["silence_min_seconds"], win_start, win_end)
        pad = cfg["silence_padding_seconds"]
        for s, e in raw:
            ns, ne = s + pad, e - pad
            if ne - ns >= 0.05:
                remove.append((round(ns, 3), round(ne, 3)))
    if spec.get("remove_fillers"):
        remove.extend(filler_intervals(words, language, cfg["filler_min_duration"]))
    built = build_keep_segments(win_start, win_end, remove, cfg["max_remove_share"])
    keep = built["keep"]
    plan_slug = project.get("plan_slug") or "starter"
    try:
        from . import subscriptions as subscriptions_mod
        if job.get("user_email"):
            plan_slug = subscriptions_mod.effective_plan(job["user_email"]).slug
    except Exception:  # noqa: BLE001 — fall back to the recorded plan
        pass
    ratio = ratios_mod.get_ratio(clip.get("ratio") or "9:16") or ratios_mod.get_default_ratio()
    caption_code = clip.get("caption_code") or "en"
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    new_id = f"clip_{uuid.uuid4().hex[:12]}"
    tmp_source = str(out_dir / f"{new_id}.clean-source.mp4")
    tmp_mp4 = str(out_dir / f"{new_id}.tmp.mp4")
    tmp_ass = str(out_dir / f"{new_id}.tmp.ass")
    final_mp4 = str(out_dir / f"{new_id}.mp4")
    final_srt = str(out_dir / f"{new_id}.srt")
    clean_started = time.monotonic()
    try:
        source_path = str(render_mod._source_path(project))
        build_clean_source(source_path, keep, tmp_source)
        remapped = remap_segments(segments, keep)
        caption_lines = None
        if clip.get("caption_lines"):
            caption_lines = remap_segments(
                [{"start": float(ln.get("start") or 0), "end": float(ln.get("end") or 0),
                  "text": str(ln.get("text") or ""), "words": ln.get("words") or []}
                 for ln in clip["caption_lines"]], keep)
        facts = render_mod.render_clip(
            tmp_source,
            {"start": 0, "end": built["cleaned_seconds"], "title": clip.get("title") or clip_id},
            ratio, plan_slug, caption_code, remapped, tmp_mp4, tmp_ass,
            user_email=job.get("user_email"),
            caption_lines=caption_lines,
            job_id=job_id, clip_id=new_id,
            # Phase 7 (§5.6): a workspace project's clean applies the
            # WORKSPACE brand kit, never the member's personal kit.
            workspace_id=(project or {}).get("workspace_id"),
        )
        if abs(float(facts.get("duration_sec") or 0) - built["cleaned_seconds"]) > 0.75:
            raise RuntimeError(
                f"Cleaned clip is {facts.get('duration_sec')}s but {built['cleaned_seconds']}s was expected — validation failed.")
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.record_render(
                job.get("user_email") or "", project_id, new_id,
                clip.get("title") or clip_id, time.monotonic() - clean_started,
                kind="rerender")
        except Exception:  # noqa: BLE001 — render-time accounting never breaks a clean
            pass
    except Exception as e:  # noqa: BLE001 — a failed clean must not touch the original
        for p in (tmp_source, tmp_mp4, tmp_ass, str(Path(tmp_mp4).with_suffix(".srt"))):
            try:
                os.remove(p)
            except OSError:
                pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Cleaning failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, final_mp4)
    tmp_srt = str(Path(tmp_mp4).with_suffix(".srt"))
    if os.path.exists(tmp_srt):
        os.replace(tmp_srt, final_srt)
    for p in (tmp_source, tmp_ass):
        try:
            os.remove(p)
        except OSError:
            pass
    new_clip = dict(clip)
    # The editable caption lines must be re-timed too: store the
    # remapped lines on the new clip so the caption editor shows
    # lines that match the shortened clip (clip-relative, 0 = the
    # cleaned clip's start) — not the original's timeline. The
    # user's own edited lines (when they exist) are remapped; otherwise
    # the lines are derived from the remapped segments.
    if caption_lines:
        new_lines = [{
            "start": float(ln.get("start") or 0), "end": float(ln.get("end") or 0),
            "text": str(ln.get("text") or ""),
            "words": [{
                "start": float(w.get("start") or 0), "end": float(w.get("end") or 0),
                "word": str(w.get("word") or ""),
            } for w in (ln.get("words") or [])],
        } for ln in caption_lines]
    else:
        _style = caption_style_mod.get_caption_style()
        new_lines = caption_style_mod.caption_lines_for_clip(
            remapped, 0, built["cleaned_seconds"],
            int(_style.get("max_words_per_line") or 4))
    new_clip.update({
        "id": new_id,
        "status": "done",
        "duration_sec": facts["duration_sec"],
        "width": facts["width"],
        "height": facts["height"],
        "cleaned": True,
        "caption_lines": new_lines,
        # The new clip is its own file: it must NOT inherit the
        # original's download/subtitle URLs (they embed the original
        # clip id) or its size/render facts — the UI would otherwise
        # download the ORIGINAL video and subtitles for a cleaned clip.
        "video_url": f"/api/clips/{new_id}/download",
        "srt_url": f"/api/clips/{new_id}/srt",
        "size_bytes": facts.get("size_bytes", new_clip.get("size_bytes")),
        "has_audio": facts.get("has_audio", new_clip.get("has_audio")),
        "watermark_on": facts.get("watermark_on", new_clip.get("watermark_on")),
        "watermark_kind": facts.get("watermark_kind", new_clip.get("watermark_kind")),
        "face_center_x": facts.get("face_center_x", new_clip.get("face_center_x")),
        "face_found": facts.get("face_found", new_clip.get("face_found")),
        "caption_mode": facts.get("caption_mode", new_clip.get("caption_mode")),
        "caption_fallback": facts.get("caption_fallback", new_clip.get("caption_fallback")),
        "clean": {
            "remove_silence": bool(spec.get("remove_silence")),
            "remove_fillers": bool(spec.get("remove_fillers")),
            "strength": str(spec.get("strength") or "normal"),
            "seconds_removed": preview["removed_seconds"],
            "original_clip_id": clip_id,
            "removed_share": preview["removed_share"],
            "capped": preview["capped"],
        },
    })
    clips.append(new_clip)
    render_mod._save_clips(project_id, clips)
    save_edit({
        "clip_id": new_id,
        "remove_silence": bool(spec.get("remove_silence")),
        "remove_fillers": bool(spec.get("remove_fillers")),
        "strength": str(spec.get("strength") or "normal"),
        "seconds_removed": preview["removed_seconds"],
        "original_clip_id": clip_id,
        "created_at": int(time.time()),
    })
    progress_mod.JOBS[job_id]["clean"]["cleaned_clip_id"] = new_id
    progress_mod._save()
    msg = (f"Cleaned '{clip.get('title') or clip_id}' — {preview['removed_seconds']:.1f}s removed, "
           f"{preview['original_seconds']:.1f}s became {preview['cleaned_seconds']:.1f}s.")
    if preview["warnings"]:
        msg += " " + " ".join(preview["warnings"])
    progress_mod.mark_done(job_id, msg)


def undo_clean(cleaned_clip_id: str, user_email: str | None) -> dict:
    """Delete a cleaned clip and return its original. The original
    clip is never touched. Raises ValueError (API: 422/404)."""
    project_id, clip = render_mod.find_clip(cleaned_clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {cleaned_clip_id}.")
    clean = clip.get("clean") or {}
    original_id = clean.get("original_clip_id")
    if not clip.get("cleaned") or not original_id:
        raise ValueError("This clip is not a cleaned copy — there is nothing to undo.")
    clips = render_mod._load_clips(project_id)
    original = next((c for c in clips if c.get("id") == original_id), None)
    if original is None:
        raise ValueError("The original clip is gone — nothing to go back to.")
    out_dir = render_mod.CLIPS_DIR / project_id
    for suffix in (".mp4", ".srt", ".ass"):
        try:
            os.remove(out_dir / f"{cleaned_clip_id}{suffix}")
        except OSError:
            pass
    clips = [c for c in clips if c.get("id") != cleaned_clip_id]
    render_mod._save_clips(project_id, clips)
    delete_edit(cleaned_clip_id)
    return {"undone": True, "original_clip": original}
