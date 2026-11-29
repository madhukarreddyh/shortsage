"""Phase 5 — clip editor (trim / reorder) + download centre (ZIP).

Trim re-renders ONE clip from the source video with new start/end
(the same ratio, caption language and plan quality cap as the
original render; the watermark is re-resolved from the user's LIVE
plan + current custom-logo state, and the clip record's watermark
metadata is refreshed from the re-render — never carried over from
the original render) and replaces the clip's MP4 + SRT in place — the
clip keeps its id, title and download URLs, so the frontend needs no
new links. The re-render goes to temp files first and only replaces
the originals on success, so a failed trim never corrupts the clip
you already have.

Reorder stores an explicit `order` on each clip record; the list
endpoint returns clips in that order (old clips without an order sort
after, by creation time).

Download-all builds one ZIP of every successfully rendered clip
(MP4 + SRT each, named `01 - Title.mp4`), rebuilt on every request
so it always matches the current clips. No clip is ever invented:
an empty project (nothing rendered) is a 422, never an empty ZIP.
"""
import json
import os
import time
import zipfile
from pathlib import Path

from . import analysis as analysis_mod
from . import caption_style as caption_style_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import ratios as ratios_mod
from . import render as render_mod
from . import watermark as watermark_mod
from . import xml_export as xml_export_mod
from .queue import enqueue

MIN_CLIP_SEC = 3.0
MAX_CLIP_SEC = 180.0  # user order 2026-11-22: clips may be up to 180s, not 120s


def validate_trim(start: float, end: float, duration: float) -> None:
    """Raise ValueError when the new range is not a real clip."""
    if start is None or end is None:
        raise ValueError("Trim needs both a start and an end (seconds).")
    try:
        start = float(start)
        end = float(end)
    except (TypeError, ValueError):
        raise ValueError("Trim start and end must be numbers (seconds).") from None
    if start < 0:
        raise ValueError("Trim start cannot be before 0s.")
    if end > duration:
        raise ValueError(f"Trim end ({end:g}s) is past the end of the video ({duration:g}s).")
    if end <= start:
        raise ValueError("Trim end must be after trim start.")
    if end - start < MIN_CLIP_SEC:
        raise ValueError(f"Trimmed clip must be at least {MIN_CLIP_SEC:g}s long.")
    if end - start > MAX_CLIP_SEC:
        raise ValueError(f"Trimmed clip must be at most {MAX_CLIP_SEC:g}s long.")


def _settle_reservation(reservation_id: str | None, minutes: float,
                        multiplier: float | None = None) -> None:
    """Phase 6: settle the credits hold for a trim/combine job.
    minutes == 0 releases the whole hold; otherwise the ACTUAL
    minutes are committed (no new clip is charged for a trim or a
    combine) and the rest released. Never raises — credits must
    never break the job itself.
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


def trigger_trim(clip_id: str, user_email: str | None, start: float, end: float,
                 reservation_id: str | None = None) -> dict:
    """Queue a trim for one rendered clip. Returns {job,
    queue_position, clip} or raises ValueError (API maps to 422).
    Phase 6: reservation_id is the minutes hold made before work
    started — committed only when the trim succeeds."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be trimmed — this one did not finish rendering.")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError("Project not found.")
    duration = float(project.get("duration_sec") or 0)
    if duration <= 0:
        raise ValueError("The source video has no duration — it cannot be trimmed.")
    validate_trim(start, end, duration)
    if float(start) == float(clip.get("start")) and float(end) == float(clip.get("end")):
        raise ValueError("Nothing to trim — the new range is the same as the current one.")

    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(end) - float(start),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="trim",
    )
    progress_mod.JOBS[job["id"]]["trim"] = {
        "clip_id": clip_id,
        "project_id": project_id,
        "start": float(start),
        "end": float(end),
        "reservation_id": reservation_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_trim_job(job_id: str) -> None:
    """Queue-worker step: re-render one clip with its new range.
    Renders to temp files; only on success replaces the clip's MP4 +
    SRT and updates the record. A failure leaves the original clip
    untouched and fails the job honestly (never mark_done)."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("trim") or {}
    clip_id = spec.get("clip_id")
    reservation_id = spec.get("reservation_id")
    project_id = spec.get("project_id")
    start = float(spec.get("start") or 0)
    end = float(spec.get("end") or 0)
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not clip_id:
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Trim stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Trim stopped: clip not found.",
                                     error="Clip not found.")
        return
    old_start, old_end = float(clip.get("start") or 0), float(clip.get("end") or 0)
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Trimming '{clip.get('title') or clip_id}' to {start:g}s–{end:g}s.",
                                 current_clip=1, total_clips=1)
    try:
        source_path = str(render_mod._source_path(project))
    except ValueError as e:
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Trim stopped: {e}", error=str(e))
        return
    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    # Phase 6: the plan comes from the user's live subscription, not
    # the plan recorded when the project was uploaded.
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
    tmp_mp4 = str(out_dir / f"{clip_id}.trim.mp4")
    tmp_ass = str(out_dir / f"{clip_id}.trim.ass")
    tmp_srt = str(out_dir / f"{clip_id}.trim.srt")
    orig_mp4 = str(out_dir / f"{clip_id}.mp4")
    orig_srt = str(out_dir / f"{clip_id}.srt")
    trim_started = time.monotonic()
    try:
        facts = render_mod.render_clip(
            source_path,
            {"start": start, "end": end, "title": clip.get("title") or clip_id},
            ratio, plan_slug, caption_code, segments, tmp_mp4, tmp_ass,
            user_email=job.get("user_email"),
            # Phase 7 (§5.6): a workspace project's trim applies the
            # WORKSPACE brand kit, never the member's personal kit.
            workspace_id=(project or {}).get("workspace_id"),
        )
        # Fair-use safety limits (2026-11-23): a trim is a re-render
        # of the same clip — record its real render time so the
        # per-clip re-render cap and the render-seconds budget see it.
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.record_render(
                job.get("user_email") or "", project_id, clip_id,
                clip.get("title") or clip_id, time.monotonic() - trim_started,
                kind="rerender")
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001 — a failed trim must not touch the original
        for p in (tmp_mp4, tmp_ass, tmp_srt):
            try:
                os.remove(p)
            except OSError:
                pass
        # Phase 6: a failed trim deducts nothing — release the hold.
        _settle_reservation(reservation_id, 0.0)
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Trim failed: {e}", error=str(e)[:300])
        return
    # Success: swap the new files in, then update the record.
    os.replace(tmp_mp4, orig_mp4)
    if os.path.exists(tmp_srt):
        os.replace(tmp_srt, orig_srt)
    try:
        os.remove(tmp_ass)
    except OSError:
        pass
    for c in clips:
        if c.get("id") == clip_id:
            c["start"] = start
            c["end"] = end
            c["duration_sec"] = facts["duration_sec"]
            c["width"] = facts["width"]
            c["height"] = facts["height"]
            c["size_bytes"] = facts["size_bytes"]
            c["has_audio"] = facts["has_audio"]
            # Watermark metadata is refreshed from THIS re-render,
            # never carried over from the original render: the user's
            # plan or custom logo may have changed since (downgrade,
            # logo disabled/removed), and the clip record must say
            # what is actually burned into the new file. Same
            # fallback as render.py when the facts lack the fields.
            c["watermark_on"] = facts.get("watermark_on", watermark_mod.watermark_applies(plan_slug))
            c["watermark_kind"] = facts.get(
                "watermark_kind",
                "shortsage" if watermark_mod.watermark_applies(plan_slug) else "none")
            c["trimmed"] = True
            c["trimmed_from"] = {"start": old_start, "end": old_end}
            # The clip range changed, so stored caption lines (made
            # for the old range) are cleared — the editor regenerates
            # them from the transcript.
            c.pop("caption_lines", None)
            break
    render_mod._save_clips(project_id, clips)
    # Phase 6: commit the actual trimmed minutes (no new clip charge).
    _settle_reservation(reservation_id, round(float(facts["duration_sec"]) / 60, 2))
    progress_mod.report_progress(job_id, "subtitles", stage_fraction=1.0,
                                 message=f"Trimmed '{clip.get('title') or clip_id}' — now {start:g}s–{end:g}s.",
                                 current_clip=1, total_clips=1)
    progress_mod.mark_done(job_id, f"Trimmed '{clip.get('title') or clip_id}' to {start:g}s–{end:g}s.")


def reorder_clips(project_id: str, clip_ids: list[str]) -> list[dict]:
    """Set the display order of a project's clips. `clip_ids` must be
    exactly the project's clip ids, in the new order — no missing, no
    extras, no duplicates. Returns the reordered list."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    if not isinstance(clip_ids, list) or not clip_ids:
        raise ValueError("Reorder needs the clip ids in the new order.")
    clips = render_mod._load_clips(project_id)
    current = [c.get("id") for c in clips]
    if len(clip_ids) != len(current) or len(set(clip_ids)) != len(clip_ids):
        raise ValueError("Reorder needs every clip exactly once — no duplicates, no missing clips.")
    if set(clip_ids) != set(current):
        raise ValueError("Reorder lists clips that do not belong to this project.")
    by_id = {c.get("id"): c for c in clips}
    ordered = []
    for i, cid in enumerate(clip_ids):
        record = by_id[cid]
        record["order"] = i
        ordered.append(record)
    render_mod._save_clips(project_id, ordered)
    return ordered


def build_download_zip(project_id: str) -> dict:
    """Build (rebuilding every time) one ZIP of the project's rendered
    clips: `{n:02d} - {title}.mp4` + `.srt` for each, plus the
    project timeline as a Final Cut Pro XML (same file the Export
    XML button downloads, so the folder unzips ready to open in an
    editor). Returns {path, filename, clips} or raises ValueError
    (422 when nothing rendered, 404 when the project is missing).
    The XML is a bonus — if it cannot be built, the ZIP still
    holds the clips."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    clips = [c for c in render_mod.list_clips(project_id) if (c.get("status") or "") == "done"]
    if not clips:
        raise ValueError("Nothing to download yet — no clips have rendered for this project.")
    out_dir = render_mod.CLIPS_DIR / project_id
    zip_path = out_dir / "all-clips.zip"
    filename = f"shortsage-{project_id}-clips.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, clip in enumerate(clips, start=1):
            base = xml_export_mod.clip_entry_name(i, clip)
            mp4 = out_dir / f"{clip['id']}.mp4"
            srt = out_dir / f"{clip['id']}.srt"
            if mp4.is_file():
                zf.write(mp4, base)
            if srt.is_file():
                zf.write(srt, base[:-4] + ".srt")
        try:
            made = xml_export_mod.export_project_xml(project_id)
            zf.writestr(made["filename"], made["xml"])
        except ValueError:
            pass
    return {"path": str(zip_path), "filename": filename, "clips": len(clips)}


# --- Caption editor + restyle (word-highlight captions) -------------------
# The editor works on clip-relative lines derived from the transcript
# (word-grouped when word timestamps are usable, sentence lines
# otherwise). Edits are stored on the clip record as `caption_lines`
# and used by the next render. A restyle re-renders ONE clip with a
# new caption style — render only, NEVER a re-transcription: the
# transcript is read from the stored analysis, the same as a trim.
# A trim changes the clip range, so it clears any stored caption
# lines (they belonged to the old range; the editor regenerates them
# from the transcript).

def get_caption_lines(clip_id: str) -> list[dict]:
    """Editable caption lines for a clip: the stored edit when one
    exists, else lines derived from the transcript. Raises
    ValueError when the clip is unknown."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    stored = clip.get("caption_lines")
    if isinstance(stored, list) and stored:
        return stored
    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    style = caption_style_mod.get_caption_style()
    if isinstance(clip.get("caption_style"), dict):
        style = {**style, **clip["caption_style"]}
    return caption_style_mod.caption_lines_for_clip(
        segments, float(clip.get("start") or 0), float(clip.get("end") or 0),
        int(style.get("max_words_per_line") or 4))


def validate_caption_lines(lines: list, clip_start: float, clip_end: float) -> list[dict]:
    """Validate edited caption lines. Times are clip-relative
    (0 = clip start). Raises ValueError on any bad line."""
    if not isinstance(lines, list) or not lines:
        raise ValueError("Caption lines need at least one line.")
    duration = clip_end - clip_start
    if duration <= 0:
        raise ValueError("This clip has no duration.")
    cleaned: list[dict] = []
    prev_end = -1.0
    for i, ln in enumerate(lines):
        if not isinstance(ln, dict):
            raise ValueError(f"Line {i + 1} is not an object.")
        try:
            start = float(ln.get("start"))
            end = float(ln.get("end"))
        except (TypeError, ValueError):
            raise ValueError(f"Line {i + 1} needs a start and an end (seconds).") from None
        text = str(ln.get("text") or "").strip()
        if not text:
            raise ValueError(f"Line {i + 1} has no text.")
        if start < 0 or end > duration + 0.05:
            raise ValueError(f"Line {i + 1} is outside the clip ({duration:.1f}s).")
        if end - start < 0.05:
            raise ValueError(f"Line {i + 1} is too short.")
        if start < prev_end - 0.05:
            raise ValueError(f"Line {i + 1} overlaps the previous line.")
        words = []
        for w in (ln.get("words") or []):
            try:
                ws, we = float(w.get("start")), float(w.get("end"))
            except (TypeError, ValueError):
                continue
            word = str(w.get("word") or "").strip()
            if word and we > ws and ws >= start - 0.05 and we <= end + 0.05:
                words.append({"start": round(ws, 3), "end": round(we, 3), "word": word})
        cleaned.append({
            "start": round(start, 3), "end": round(end, 3),
            "text": text, "words": words,
        })
        prev_end = end
    return cleaned


def save_caption_lines(clip_id: str, lines: list) -> list[dict]:
    """Save edited caption lines on the clip record. Returns the
    stored lines. Raises ValueError when the clip is unknown or the
    lines are invalid."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    cleaned = validate_caption_lines(
        lines, float(clip.get("start") or 0), float(clip.get("end") or 0))
    clips = render_mod._load_clips(project_id)
    for c in clips:
        if c.get("id") == clip_id:
            c["caption_lines"] = cleaned
            break
    render_mod._save_clips(project_id, clips)
    return cleaned


def trigger_restyle(clip_id: str, user_email: str | None, style: dict | None,
                    reservation_id: str | None = None) -> dict:
    """Queue a caption-style re-render for one rendered clip. The
    style is validated here; the worker re-renders from the stored
    transcript + the clip's saved caption lines — no transcription
    is ever started. Returns {job, queue_position, clip} or raises
    ValueError (API maps to 422)."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be restyled — this one did not finish rendering.")
    merged = caption_style_mod.validate_style(style or {})
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="restyle",
    )
    progress_mod.JOBS[job["id"]]["restyle"] = {
        "clip_id": clip_id,
        "project_id": project_id,
        "style": merged,
        "reservation_id": reservation_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_restyle_job(job_id: str) -> None:
    """Queue-worker step: re-render one clip with its new caption
    style. Renders to temp files; only on success replaces the
    clip's MP4 + SRT and updates the record. A failure leaves the
    original clip untouched and fails the job honestly. No
    transcription is started anywhere in this path — the transcript
    comes from the stored analysis."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("restyle") or {}
    clip_id = spec.get("clip_id")
    reservation_id = spec.get("reservation_id")
    project_id = spec.get("project_id")
    style = spec.get("style") or {}
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not clip_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Restyle stopped: project or clip not found.",
                                     error="Project or clip not found.")
        return
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Restyle stopped: clip not found.",
                                     error="Clip not found.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Re-rendering '{clip.get('title') or clip_id}' with the new caption style.",
                                 current_clip=1, total_clips=1)
    try:
        source_path = str(render_mod._source_path(project))
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Restyle stopped: {e}", error=str(e))
        return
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
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = str(out_dir / f"{clip_id}.restyle.mp4")
    tmp_ass = str(out_dir / f"{clip_id}.restyle.ass")
    tmp_srt = str(out_dir / f"{clip_id}.restyle.srt")
    orig_mp4 = str(out_dir / f"{clip_id}.mp4")
    orig_srt = str(out_dir / f"{clip_id}.srt")
    restyle_started = time.monotonic()
    try:
        facts = render_mod.render_clip(
            source_path,
            {"start": float(clip.get("start") or 0), "end": float(clip.get("end") or 0),
             "title": clip.get("title") or clip_id},
            ratio, plan_slug, caption_code, segments, tmp_mp4, tmp_ass,
            user_email=job.get("user_email"),
            caption_style=style,
            caption_lines=clip.get("caption_lines"),
            # Phase 7 (§5.6): a workspace project's restyle applies
            # the WORKSPACE brand kit, never the member's personal kit.
            workspace_id=(project or {}).get("workspace_id"),
        )
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.record_render(
                job.get("user_email") or "", project_id, clip_id,
                clip.get("title") or clip_id, time.monotonic() - restyle_started,
                kind="rerender")
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001 — a failed restyle must not touch the original
        for p in (tmp_mp4, tmp_ass, tmp_srt):
            try:
                os.remove(p)
            except OSError:
                pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Restyle failed: {e}", error=str(e)[:300])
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
            c["caption_font_status"] = facts.get("caption_font_status", "native")
            c["caption_font_note"] = facts.get("caption_font_note", "")
            c["caption_style"] = facts.get("caption_style")
            c["restyled"] = True
            break
    render_mod._save_clips(project_id, clips)
    progress_mod.report_progress(job_id, "subtitles", stage_fraction=1.0,
                                 message=f"Restyled '{clip.get('title') or clip_id}' — captions are now {facts.get('caption_mode', 'sentence')} mode.",
                                 current_clip=1, total_clips=1)
    progress_mod.mark_done(job_id, f"Restyled '{clip.get('title') or clip_id}' with the new caption style.")
