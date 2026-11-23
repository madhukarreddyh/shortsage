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

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
COMBINED_DIR = DATA_DIR / "combined"
MAX_COMBINE_CLIPS = 20

_SRT_TIME_RE = re.compile(
    r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)"
)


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
                    reservation_id: str | None = None) -> dict:
    """Queue a combine for rendered clips in the given order.
    Returns {job, queue_position, clips} or raises ValueError
    (API maps 'Project not found' to 404, the rest to 422).
    Phase 6: reservation_id is the minutes hold made before work
    started — committed only when the combine succeeds."""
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
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clips": picked}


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
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg combine failed: {(r.stderr or '').strip()[:300]}")
        # One SRT for the whole video: each clip's entries shifted by
        # the clips before it.
        srt_parts = []
        offset = 0.0
        next_idx = 1
        for clip in picked:
            srt_file = project_dir / f"{clip['id']}.srt"
            if srt_file.exists():
                shifted, next_idx = _shift_srt(srt_file.read_text(), offset, next_idx)
                if shifted:
                    srt_parts.append(shifted)
            offset += float(clip.get("duration_sec") or 0)
        tmp_srt.write_text("".join(srt_parts))
        # Validate the result before it replaces anything.
        probe = render_mod._ffprobe(str(tmp_mp4))
        vs = render_mod._video_stream(probe)
        fmt = probe.get("format", {})
        duration = float(fmt.get("duration") or 0)
        expected = sum(float(c.get("duration_sec") or 0) for c in picked)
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
            "status": "done",
            "duration_sec": round(duration, 2),
            "width": int(vs.get("width") or out_w),
            "height": int(vs.get("height") or out_h),
            "size_bytes": final_mp4.stat().st_size,
            "has_audio": has_audio,
            "video_url": f"/api/combined/{combined_id}/download",
            "srt_url": f"/api/combined/{combined_id}/srt",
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
