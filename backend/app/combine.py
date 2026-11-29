"""Clip combiner (user order, before Phase 6) — join rendered clips
into ONE video.

The user picks clips in an order and combines them: the worker joins
the real rendered MP4s with FFmpeg (concat demuxer + one re-encode,
so clips of different ratios all land undistorted in the first clip's
frame, pillar/letterboxed where needed) and concatenates their SRTs
with shifted timestamps, so the combined video has one subtitle file
too. The combined video is a NEW record — the original clips are
never changed or deleted. A failed combine leaves nothing behind
(temp files are removed, the job fails honestly, never mark_done).
"""
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

from . import progress as progress_mod
from . import projects as projects_mod
from . import render as render_mod
from .queue import enqueue

DATA_DIR = Path(os.environ["SHORTSAGE_DATA_DIR"]) if os.environ.get("SHORTSAGE_DATA_DIR") else Path(__file__).resolve().parent.parent / "data"
COMBINED_DIR = DATA_DIR / "combined"
MAX_COMBINE_CLIPS = 20

_SRT_TIME_RE = re.compile(
    r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)"
)


# --- Transitions (Opus-style features) --------------------------------------
# How one clip flows into the next inside a combined video. "cut" is
# the old behaviour — a hard join, no overlap, built with the concat
# demuxer exactly as before. The other three overlap the clips by
# TRANSITION_SEC and blend them with ffmpeg's xfade/acrossfade, so
# the combined video is shorter than the plain sum by
# (n-1) * TRANSITION_SEC and the SRT offsets shift by the same
# overlap. The transition is 0.5 s: long enough to feel smooth,
# short enough that a 2 s clip still keeps most of itself.
TRANSITIONS = ("cut", "crossfade", "dip", "slide")
TRANSITION_SEC = 0.5

TRANSITION_LABELS = {
    "cut": "Cut",
    "crossfade": "Fade between clips",
    "dip": "Fade to black",
    "slide": "Slide",
}

# ffmpeg xfade transition names (the user never sees these).
_XFADE_NAMES = {"crossfade": "fade", "dip": "fadeblack", "slide": "slideleft"}


def validate_transition(value: object) -> str:
    """Normalise a combine transition: None/"" -> "cut"; anything
    else must be a known transition (else ValueError — the endpoint
    answers 422)."""
    if value is None or str(value).strip() == "":
        return "cut"
    name = str(value).strip().lower()
    if name not in TRANSITIONS:
        raise ValueError(
            f"Unknown transition: {value}. Pick one of: " + ", ".join(TRANSITIONS) + ".")
    return name


def transition_offsets(durations: list[float], transition: str,
                       transition_sec: float = TRANSITION_SEC) -> list[float]:
    """Start offset of each clip in the combined timeline. For "cut"
    the offsets are plain cumulative sums; for a real transition
    each clip after the first starts ``transition_sec`` earlier
    (the overlap the blend eats). Pure — unit testable."""
    name = validate_transition(transition)
    offsets: list[float] = []
    pos = 0.0
    for i, d in enumerate(durations):
        offsets.append(round(pos, 3))
        pos += float(d)
        if name != "cut":
            pos -= float(transition_sec)
    return offsets


def combined_duration(durations: list[float], transition: str,
                      transition_sec: float = TRANSITION_SEC) -> float:
    """Length of the combined video: the plain sum for "cut", minus
    one transition per join for the rest."""
    name = validate_transition(transition)
    total = sum(float(d) for d in durations)
    if name != "cut" and len(durations) > 1:
        total -= (len(durations) - 1) * float(transition_sec)
    return round(total, 3)


def build_transition_filter(n: int, durations: list[float], out_w: int, out_h: int,
                            transition: str, fps: float,
                            audio_flags: list[bool],
                            transition_sec: float = TRANSITION_SEC) -> tuple[str, str, str | None]:
    """The ffmpeg -filter_complex string that joins ``n`` clips with
    ``transition`` (xfade for video, acrossfade for audio), plus the
    output video label and the output audio label (None when no clip
    has audio). Every input is first scaled+letterboxed into
    out_w x out_h at ``fps`` (xfade needs matching size and frame
    rate); every audio input is normalised to 44.1 kHz stereo and
    padded/trimmed to its clip's length, and a clip with no audio
    gets generated silence, so the acrossfade chain never breaks on
    a missing stream. Raises ValueError on a bad transition, fewer
    than 2 clips, a clip shorter than the transition, or bad dims.
    Pure — unit testable without a video file."""
    name = validate_transition(transition)
    if name == "cut":
        raise ValueError("build_transition_filter is only for real transitions, not 'cut'.")
    if n < 2 or len(durations) != n or len(audio_flags) != n:
        raise ValueError("A transition needs at least 2 clips with a duration and an audio flag each.")
    if out_w <= 0 or out_h <= 0:
        raise ValueError("A transition needs a real frame size.")
    if not (0 < float(fps) <= 120):
        raise ValueError("A transition needs a real frame rate.")
    for d in durations:
        if float(d) <= float(transition_sec):
            raise ValueError(
                f"Every clip must be longer than the {transition_sec}s transition.")
    t = float(transition_sec)
    xfade = _XFADE_NAMES[name]
    parts: list[str] = []
    # Video: scale+letterbox each input into the output frame, at one
    # frame rate, then chain the xfades. The xfade offset for the
    # join into clip k is the joined-so-far duration minus one
    # transition (the blend starts T before the previous part ends).
    for i in range(n):
        parts.append(
            f"[{i}:v]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
            f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps:g}[v{i}]")
    cur = "v0"
    joined = float(durations[0])
    for k in range(1, n):
        off = joined - t
        parts.append(
            f"[{cur}][v{k}]xfade=transition={xfade}:duration={t:g}:offset={off:.3f}[x{k}]")
        cur = f"x{k}"
        joined = joined + float(durations[k]) - t
    parts.append(f"[{cur}]format=yuv420p[vout]")
    # Audio: normalise each input (or generate silence for a clip
    # with no audio), then chain the acrossfades. acrossfade needs
    # no offset — it blends the last T seconds of the first input
    # with the first T of the second.
    audio_out: str | None = None
    if any(audio_flags):
        for i in range(n):
            dur = f"{float(durations[i]):.3f}"
            if audio_flags[i]:
                parts.append(
                    f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"apad,atrim=0:{dur}[a{i}]")
            else:
                parts.append(f"anullsrc=r=44100:cl=stereo,atrim=0:{dur}[a{i}]")
        cur_a = "a0"
        for k in range(1, n):
            parts.append(f"[{cur_a}][a{k}]acrossfade=d={t:g}[c{k}]")
            cur_a = f"c{k}"
        audio_out = f"[{cur_a}]"
    return (";".join(parts), "[vout]", audio_out)


def _combined_path(project_id: str) -> Path:
    return COMBINED_DIR / f"{project_id}.json"


def _load_combined(project_id: str) -> list[dict]:
    path = _combined_path(project_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return []
    return data if isinstance(data, list) else []


def _save_combined(project_id: str, items: list[dict]) -> None:
    COMBINED_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _combined_path(project_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2))
    os.replace(tmp, _combined_path(project_id))


def list_combined(project_id: str) -> list[dict]:
    """Combined videos for a project, newest first."""
    items = _load_combined(project_id)
    # Combined videos made before thumbnails existed carry no
    # thumbnail_url in their stored record — fill it in here.
    for it in items:
        if it.get("id"):
            it.setdefault("thumbnail_url", f"/api/combined/{it['id']}/thumbnail")
    items.sort(key=lambda c: c.get("created_at") or "", reverse=True)
    return items


def find_combined(combined_id: str) -> tuple[str, dict] | tuple[None, None]:
    """Search every project's combined file for one id."""
    if not COMBINED_DIR.exists():
        return None, None
    for path in COMBINED_DIR.glob("*.json"):
        try:
            items = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        for item in items if isinstance(items, list) else []:
            if item.get("id") == combined_id:
                return path.stem, item
    return None, None


def validate_combine(clip_ids: list) -> None:
    """Raise ValueError when the pick is not a real combine."""
    if not isinstance(clip_ids, list) or not clip_ids:
        raise ValueError("Pick at least 2 clips to combine.")
    if len(clip_ids) < 2:
        raise ValueError("Pick at least 2 clips to combine — one clip needs no combining.")
    if len(clip_ids) > MAX_COMBINE_CLIPS:
        raise ValueError(f"Combine at most {MAX_COMBINE_CLIPS} clips at once.")
    if len(set(clip_ids)) != len(clip_ids):
        raise ValueError("The same clip is picked twice — each clip can appear once.")


def _settle_reservation(reservation_id: str | None, minutes: float,
                        multiplier: float | None = None) -> None:
    """Phase 6: settle the credits hold for a combine job.
    minutes == 0 releases the whole hold; otherwise the ACTUAL
    minutes are committed (no new clip is charged for a combine)
    and the rest released. Never raises.
    Quality multiplier (2026-11-23: 4K = 2x minutes, 2K = 1.5x,
    720p/1080p = 1x): when ``multiplier`` is None the multiplier
    stored on the reservation at reserve time is used, so settle
    charges exactly what was held. ``minutes`` here is the RAW
    (unmultiplied) actual minutes."""
    if not reservation_id:
        return
    try:
        from . import credits as credits_mod
        if minutes <= 0:
            credits_mod.release(reservation_id)
        else:
            mult = multiplier if multiplier is not None else credits_mod.reservation_multiplier(reservation_id)
            credits_mod.commit(reservation_id, round(float(minutes) * float(mult), 2), 0)
    except Exception:  # noqa: BLE001
        pass


def trigger_combine(project_id: str, user_email: str | None,
                    clip_ids: list, title: str | None = None,
                    reservation_id: str | None = None,
                    transition: str | None = None) -> dict:
    """Queue a combine for rendered clips in the given order.
    Returns {job, queue_position, clips} or raises ValueError
    (API maps 'Project not found' to 404, the rest to 422).
    Phase 6: reservation_id is the minutes hold made before work
    started — committed only when the combine succeeds.
    ``transition`` (Opus-style features): how one clip flows into
    the next — "cut" (the old hard join) or crossfade/dip/slide.
    Validated here; an unknown value raises ValueError."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError("Project not found.")
    validate_combine(clip_ids)
    clips = render_mod.list_clips(project_id)
    by_id = {c.get("id"): c for c in clips}
    picked = []
    for cid in clip_ids:
        clip = by_id.get(cid)
        if clip is None:
            raise ValueError(f"Clip not found: {cid}.")
        if (clip.get("status") or "") != "done":
            raise ValueError(f"Clip '{clip.get('title') or cid}' did not finish rendering — only finished clips can be combined.")
        picked.append(clip)
    total = sum(float(c.get("duration_sec") or 0) for c in picked)
    job = progress_mod.create_job(
        video_name=(title or "Combined video"),
        user_email=user_email,
        project_id=project_id,
        duration_sec=total,
        size_mb=0,
        total_clips=len(picked),
        demo=False,
        kind="combine",
    )
    progress_mod.JOBS[job["id"]]["combine"] = {
        "project_id": project_id,
        "clip_ids": list(clip_ids),
        "title": (title or "").strip() or None,
        "reservation_id": reservation_id,
        "transition": validate_transition(transition),
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clips": picked}


def _fps_of(video_stream: dict) -> float:
    """Frame rate of a probed video stream ("30/1", "30000/1001"),
    falling back to 30 when the probe has nothing usable."""
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(video_stream.get(key) or "")
        if "/" in raw:
            num, den = raw.split("/", 1)
            try:
                if float(den) != 0:
                    fps = float(num) / float(den)
                    if 0 < fps <= 120:
                        return round(fps, 3)
            except ValueError:
                pass
    return 30.0


def _parse_srt_time(text: str) -> float:
    parts = text.replace(",", ".").split(":")
    h, m = int(parts[0]), int(parts[1])
    sec_ms = parts[2].split(".")
    return h * 3600 + m * 60 + int(sec_ms[0]) + int(sec_ms[1]) / 1000.0


def _shift_srt(srt_text: str, offset: float, start_index: int) -> tuple[str, int]:
    """Shift every entry in an SRT by `offset` seconds, renumbering
    from `start_index`. Returns (new_text, next_index)."""
    blocks = [b.strip() for b in srt_text.strip().split("\n\n") if b.strip()]
    out = []
    idx = start_index
    for block in blocks:
        lines = block.splitlines()
        if len(lines) < 2:
            continue
        m = _SRT_TIME_RE.search(lines[1])
        if not m:
            continue
        s = _parse_srt_time(f"{m.group(1)}:{m.group(2)}:{m.group(3)},{m.group(4)}") + offset
        e = _parse_srt_time(f"{m.group(5)}:{m.group(6)}:{m.group(7)},{m.group(8)}") + offset
        body = "\n".join(lines[2:])
        out.append(f"{idx}\n{render_mod._fmt_srt_time(s)} --> {render_mod._fmt_srt_time(e)}\n{body}")
        idx += 1
    return ("\n\n".join(out) + ("\n" if out else ""), idx)


def _join_srt_parts(parts: list[str]) -> str:
    """Join per-clip shifted SRT texts into one SRT, merging a cue
    split across a clip boundary. A transcript segment straddling the
    join lands at the end of one clip's SRT and the start of the next
    with the same text (clip_segments clips it to each clip's range),
    so the combined SRT showed the same caption twice in a row — the
    boundary cue at the join time. When the next cue has the same
    text as the previous one and starts at or before the previous
    cue's end, it is that same segment, so the two halves merge into
    one cue spanning both. Cues with a real gap between them, or
    different text, are never merged. Returns the joined SRT,
    renumbered from 1 (empty string when there are no cues)."""
    cues: list[tuple[float, float, str]] = []
    for part in parts:
        for block in (part or "").strip().split("\n\n"):
            block = block.strip()
            if not block:
                continue
            lines = block.splitlines()
            if len(lines) < 2:
                continue
            m = _SRT_TIME_RE.search(lines[1])
            if not m:
                continue
            s = _parse_srt_time(f"{m.group(1)}:{m.group(2)}:{m.group(3)},{m.group(4)}")
            e = _parse_srt_time(f"{m.group(5)}:{m.group(6)}:{m.group(7)},{m.group(8)}")
            cues.append((s, e, "\n".join(lines[2:])))
    merged: list[list] = []
    for s, e, text in cues:
        if (merged and text.strip() == merged[-1][2].strip()
                and s <= merged[-1][1] + 0.001):
            merged[-1][1] = max(merged[-1][1], e)
            continue
        merged.append([s, e, text])
    out = []
    for i, (s, e, text) in enumerate(merged, 1):
        out.append(f"{i}\n{render_mod._fmt_srt_time(s)} --> {render_mod._fmt_srt_time(e)}\n{text}")
    return ("\n\n".join(out) + "\n") if out else ""


def process_combine_job(job_id: str) -> None:
    """Queue-worker step: join the picked clips into one MP4 + one
    SRT. Renders to temp files; only on success are they moved into
    place and recorded. A failure removes the temps and fails the job
    honestly (never mark_done)."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("combine") or {}
    project_id = spec.get("project_id")
    reservation_id = spec.get("reservation_id")
    clip_ids = spec.get("clip_ids") or []
    title = spec.get("title") or "Combined video"
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not clip_ids:
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Combine stopped: project or clips not found.",
                                     error="Project or clips not found.")
        return
    # Storage quota: combining writes a new video file. A user already
    # at or over their plan limit gets no new combines — honest
    # failure, credits settled, nothing deleted. Demo/anonymous work
    # (no email on the job) is never gated.
    _user_email = job.get("user_email")
    if _user_email:
        from . import storage_usage as storage_usage_mod

        _ok, _msg = storage_usage_mod.check_render_allowed(
            _user_email, project.get("plan_slug") or "starter")
        if not _ok:
            _settle_reservation(reservation_id, 0.0)
            progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                         message=f"Combine stopped: {_msg}", error=_msg)
            return
    clips = render_mod.list_clips(project_id)
    by_id = {c.get("id"): c for c in clips}
    picked = [by_id.get(cid) for cid in clip_ids]
    if any(c is None or (c.get("status") or "") != "done" for c in picked):
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Combine stopped: a picked clip is missing or not finished.",
                                     error="A picked clip is missing or not finished.")
        return

    # A transition shorter than every clip is required — the blend
    # eats TRANSITION_SEC off each join, so a clip shorter than the
    # blend itself cannot join. Checked here (not only at trigger
    # time) because the stored durations are the truth.
    transition = validate_transition(spec.get("transition"))
    durations = [float(c.get("duration_sec") or 0) for c in picked]
    if transition != "cut" and any(d <= TRANSITION_SEC for d in durations):
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(
            job_id, "validating", stage_fraction=1.0,
            message=f"Combine stopped: every clip must be longer than the {TRANSITION_SEC}s transition.",
            error=f"Every clip must be longer than the {TRANSITION_SEC}s transition.")
        return
    combined_id = f"combined_{uuid.uuid4().hex[:12]}"
    project_dir = render_mod.CLIPS_DIR / project_id
    tmp_mp4 = project_dir / f"{combined_id}.tmp.mp4"
    tmp_srt = project_dir / f"{combined_id}.tmp.srt"
    final_mp4 = project_dir / f"{combined_id}.mp4"
    final_srt = project_dir / f"{combined_id}.srt"
    list_path = project_dir / f"{combined_id}.tmp.txt"
    try:
        progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                     message=f"Joining {len(picked)} clips into one video…")
        # First clip sets the frame; every clip is scaled+letterboxed
        # into it so nothing is stretched.
        first_probe = render_mod._ffprobe(str(project_dir / f"{picked[0]['id']}.mp4"))
        first_vs = render_mod._video_stream(first_probe)
        out_w = int(first_vs.get("width") or 0)
        out_h = int(first_vs.get("height") or 0)
        has_audio = render_mod._has_audio(first_probe)
        if out_w <= 0 or out_h <= 0:
            raise ValueError("First clip has no usable dimensions.")
        if transition == "cut":
            # The old path, unchanged: the concat demuxer joins the
            # files with a hard cut and no overlap.
            lines = []
            for clip in picked:
                path = str(project_dir / f"{clip['id']}.mp4")
                if not os.path.exists(path):
                    raise ValueError(f"Clip file missing: {clip.get('title') or clip['id']}.")
                lines.append("file '" + path.replace("'", "'\\''") + "'")
            list_path.write_text("\n".join(lines) + "\n")
            vf = (f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
                  f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,setsar=1")
            cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                   "-i", str(list_path), "-vf", vf,
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                   "-pix_fmt", "yuv420p"]
            if has_audio:
                cmd += ["-map", "0:v", "-map", "0:a", "-c:a", "aac", "-b:a", "128k"]
            else:
                cmd += ["-map", "0:v", "-an"]
            cmd += ["-movflags", "+faststart", str(tmp_mp4)]
        else:
            # Opus-style features: a real transition — xfade for
            # video, acrossfade for audio, with each clip overlapped
            # by TRANSITION_SEC. The frame rate comes from the first
            # clip (xfade needs one frame rate for all inputs).
            paths = []
            for clip in picked:
                path = str(project_dir / f"{clip['id']}.mp4")
                if not os.path.exists(path):
                    raise ValueError(f"Clip file missing: {clip.get('title') or clip['id']}.")
                paths.append(path)
            fps = _fps_of(first_vs)
            audio_flags = []
            for clip in picked:
                probe = render_mod._ffprobe(str(project_dir / f"{clip['id']}.mp4"))
                audio_flags.append(render_mod._has_audio(probe))
            has_audio = any(audio_flags)
            filter_complex, v_out, a_out = build_transition_filter(
                len(picked), durations, out_w, out_h, transition, fps, audio_flags)
            cmd = ["ffmpeg", "-y", "-v", "error"]
            for path in paths:
                cmd += ["-i", path]
            cmd += ["-filter_complex", filter_complex,
                    "-map", v_out, "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "20", "-pix_fmt", "yuv420p"]
            if a_out is not None:
                cmd += ["-map", a_out, "-c:a", "aac", "-b:a", "128k"]
            else:
                cmd += ["-an"]
            cmd += ["-movflags", "+faststart", str(tmp_mp4)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg combine failed: {(r.stderr or '').strip()[:300]}")
        # One SRT for the whole video: each clip's entries shifted by
        # that clip's start in the combined timeline (for a
        # transition the offsets already account for the overlap).
        # Each clip's shifted text ends with a single newline, so a
        # blank line is added between clips — without it the last cue
        # of one clip and the first cue of the next merge into one
        # malformed block (found by the Opus transition test).
        srt_parts = []
        offsets = transition_offsets(durations, transition)
        next_idx = 1
        for clip, offset in zip(picked, offsets):
            srt_file = project_dir / f"{clip['id']}.srt"
            if srt_file.exists():
                shifted, next_idx = _shift_srt(srt_file.read_text(), offset, next_idx)
                if shifted:
                    srt_parts.append(shifted)
        # Join + merge a cue split across the clip boundary (see
        # _join_srt_parts) so the combined SRT shows it once.
        tmp_srt.write_text(_join_srt_parts(srt_parts))
        # Validate the result before it replaces anything.
        probe = render_mod._ffprobe(str(tmp_mp4))
        vs = render_mod._video_stream(probe)
        fmt = probe.get("format", {})
        duration = float(fmt.get("duration") or 0)
        expected = combined_duration(durations, transition)
        if vs is None or int(vs.get("width") or 0) <= 0 or duration <= 0:
            raise RuntimeError("Combined video failed validation (no video stream).")
        if abs(duration - expected) > 1.0:
            raise RuntimeError(f"Combined video is {duration:.1f}s, expected about {expected:.1f}s.")
        os.replace(tmp_mp4, final_mp4)
        os.replace(tmp_srt, final_srt)
        record = {
            "id": combined_id,
            "project_id": project_id,
            "title": title,
            "clip_ids": list(clip_ids),
            "clip_titles": [c.get("title") or c["id"] for c in picked],
            "transition": transition,
            "status": "done",
            "duration_sec": round(duration, 2),
            "width": int(vs.get("width") or out_w),
            "height": int(vs.get("height") or out_h),
            "size_bytes": final_mp4.stat().st_size,
            "has_audio": has_audio,
            "video_url": f"/api/combined/{combined_id}/download",
            "srt_url": f"/api/combined/{combined_id}/srt",
            "thumbnail_url": f"/api/combined/{combined_id}/thumbnail",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        items = _load_combined(project_id)
        items.append(record)
        _save_combined(project_id, items)
        # Phase 6: commit the actual combined minutes (no new clip
        # charge); the rest of the hold is released.
        _settle_reservation(reservation_id, round(float(duration) / 60, 2))
        progress_mod.mark_done(job_id, f"Combined video ready — {len(picked)} clips, {duration:.0f}s.")
    except (ValueError, RuntimeError, subprocess.SubprocessError, OSError) as e:
        for p in (tmp_mp4, tmp_srt, list_path):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        # Phase 6: a failed combine deducts nothing — release the hold.
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Combine failed: {e}",
                                     error=str(e))
    finally:
        try:
            if list_path.exists():
                list_path.unlink()
        except OSError:
            pass
