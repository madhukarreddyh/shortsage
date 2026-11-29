"""Auto-edit: one-click clean-up of a whole video (project level).

The user presses "Auto-edit" and ShortSage removes silences, dead
air and filler words from the full source video and produces one
edited version they preview, then accept or discard. The original
video is never touched.

This reuses the Phase 2 clip-cleaning primitives
(`clip_clean.detect_silences`, `filler_intervals`,
`build_keep_segments`, `build_clean_source`, `remap_segments`) on
the whole-video window [0, duration] instead of one clip window —
no new cutting logic. Detection is FFmpeg silencedetect + the
stored transcript's word timestamps; no new provider, dependency
or AI call.

Like a clean/restyle, auto-edit never re-transcribes and never
charges processing minutes (the minutes were charged once, at
analyze). A render-safety claim is taken first (see main.py).

One active edited version per project: starting a new auto-edit
replaces the previous one (old file deleted). Accepting keeps the
edited version as the project's edited version — it does NOT
replace the project source and does NOT change existing clips or
the analysis.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import analysis as analysis_mod
from . import captions as captions_mod
from . import clip_clean as clip_clean_mod
from . import filler_words as filler_words_mod
from . import projects as projects_mod
from . import render as render_mod
from .queue import enqueue
from . import progress as progress_mod

# --- auto_edits store (JSON, like the other Phase 2 stores) -----------
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_AUTO_EDITS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "auto_edits.json"
FILES_DIR = DATA_DIR / "auto_edits"
_LOCK = threading.RLock()

_NOTHING_MSG = "Nothing to remove — no silences or filler words were found in this video."


def _video_path(project_id: str) -> Path:
    return FILES_DIR / f"{project_id}.mp4"


def _srt_path(project_id: str) -> Path:
    return FILES_DIR / f"{project_id}.srt"


def _load_all() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_all(records: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)
    os.replace(tmp, STORE_PATH)


def get_auto_edit(project_id: str) -> dict | None:
    """The project's current edited version, or None."""
    with _LOCK:
        return _load_all().get(project_id)


def _save_record(record: dict) -> dict:
    with _LOCK:
        records = _load_all()
        records[record["project_id"]] = record
        _save_all(records)
    return record


def _delete_files(project_id: str) -> None:
    for p in (_video_path(project_id), _srt_path(project_id)):
        try:
            os.remove(p)
        except OSError:
            pass


def _delete_record(project_id: str) -> bool:
    with _LOCK:
        records = _load_all()
        if project_id not in records:
            return False
        del records[project_id]
        _save_all(records)
    _delete_files(project_id)
    return True


def record_view(record: dict) -> dict:
    """Public shape: stats + preview/download URLs. Never leaks a
    local file path."""
    pid = record["project_id"]
    return {
        "project_id": pid,
        "status": record.get("status") or "preview",
        "video_url": f"/api/projects/{pid}/auto-edit/video",
        "srt_url": f"/api/projects/{pid}/auto-edit/srt",
        "language": record.get("language") or "en",
        "filler_beta": bool(record.get("filler_beta")),
        "original_seconds": record.get("original_seconds"),
        "silence_seconds": record.get("silence_seconds"),
        "filler_seconds": record.get("filler_seconds"),
        "removed_seconds": record.get("removed_seconds"),
        "cleaned_seconds": record.get("cleaned_seconds"),
        "removed_share": record.get("removed_share"),
        "capped": bool(record.get("capped")),
        "skipped_seconds": record.get("skipped_seconds"),
        "warnings": record.get("warnings") or [],
        "strength": record.get("strength") or "normal",
        "caption_font_status": record.get("caption_font_status") or "",
        "caption_font_note": record.get("caption_font_note") or "",
        "created_at": record.get("created_at"),
    }


# --- detection -----------------------------------------------------------

def _plan(project_id: str, remove_silence: bool, remove_fillers: bool,
          strength: str = "normal") -> dict:
    """Detection only: what would be removed from the whole video.
    Returns the preview fields plus the keep segments and the
    (re-timed-ready) transcript segments. Raises ValueError on bad
    input (no project / no duration / no analysis yet)."""
    if not remove_silence and not remove_fillers:
        raise ValueError("Turn on 'Remove silences' or 'Remove filler words' first.")
    cfg = clip_clean_mod._strength_settings(strength)
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    duration = float(project.get("duration_sec") or 0)
    if duration <= 0:
        raise ValueError("This project has no duration yet — the video is still being prepared.")
    analysis = analysis_mod.load_analysis(project_id)
    if not analysis:
        raise ValueError("Analyze the video first — auto-edit needs the transcript to find silences and filler words.")
    segments = analysis.get("segments") or []
    language = str(analysis.get("language") or "en").lower()
    words = []
    for seg in segments:
        words.extend(seg.get("words") or [])
    remove: list[tuple[float, float]] = []
    silence_seconds = 0.0
    filler_seconds = 0.0
    if remove_silence:
        source_path = str(render_mod._source_path(project))
        raw = clip_clean_mod.detect_silences(
            source_path, cfg["silence_threshold_db"], cfg["silence_min_seconds"], 0, duration)
        pad = cfg["silence_padding_seconds"]
        padded = []
        for s, e in raw:
            ns, ne = s + pad, e - pad
            if ne - ns >= 0.05:
                padded.append((round(ns, 3), round(ne, 3)))
        silence_seconds = round(sum(e - s for s, e in padded), 3)
        remove.extend(padded)
    if remove_fillers:
        found = clip_clean_mod.filler_intervals(words, language, cfg["filler_min_duration"])
        filler_seconds = round(sum(e - s for s, e in found), 3)
        remove.extend(found)
    built = clip_clean_mod.build_keep_segments(0, duration, remove, cfg["max_remove_share"])
    warnings: list[str] = []
    if built["cleaned_seconds"] < cfg["min_clip_seconds"]:
        warnings.append(
            f"The edited video would be {built['cleaned_seconds']:.1f} seconds — shorter than the "
            f"{cfg['min_clip_seconds']:.0f}-second minimum. You can still make it, but it may be too short to be useful.")
    if built["capped"]:
        warnings.append(
            f"Only {built['removed_seconds']:.1f} of {built['removed_seconds'] + built['skipped_seconds']:.1f} removable "
            f"seconds fit under the {int(cfg['max_remove_share'] * 100)}% cap — the rest stays in.")
    sample_text = " ".join(str(seg.get("text") or "") for seg in segments)[:500]
    font = captions_mod.resolve_caption_font(language, sample_text)
    return {
        "project_id": project_id,
        "language": language,
        "filler_beta": filler_words_mod.is_beta(language),
        "original_seconds": round(duration, 3),
        "silence_seconds": silence_seconds,
        "filler_seconds": filler_seconds,
        "removed_seconds": built["removed_seconds"],
        "cleaned_seconds": built["cleaned_seconds"],
        "removed_share": round(built["removed_seconds"] / duration, 3) if duration else 0,
        "capped": built["capped"],
        "skipped_seconds": built["skipped_seconds"],
        "warnings": warnings,
        "strength": cfg["name"],
        "caption_font_status": font.get("status") or "",
        "caption_font_note": font.get("message") or "",
        "message": _NOTHING_MSG if built["removed_seconds"] < 0.05 else "",
        # Internal (not part of the public preview): the cut plan.
        "keep": built["keep"],
        "segments": segments,
    }


def preview_auto_edit(project_id: str, remove_silence: bool,
                      remove_fillers: bool, strength: str = "normal") -> dict:
    """Detection only: how much would be removed, and what would be
    left. No render, no new file, no minutes. Raises ValueError on
    bad input."""
    plan = _plan(project_id, remove_silence, remove_fillers, strength)
    return {k: v for k, v in plan.items() if k not in ("keep", "segments")}


# --- trigger + worker ------------------------------------------------------

def trigger_auto_edit(project_id: str, user_email: str | None, remove_silence: bool,
                      remove_fillers: bool, strength: str = "normal") -> dict:
    """Queue an auto-edit job for a project. Returns
    {job, queue_position, auto_edit} or raises ValueError (API: 422).
    Starting while a job is already running for this project returns
    the running job instead of a second one (two full-video renders
    on one small instance stall each other). Starting when an edited
    version already exists replaces it — the old file is deleted, so
    only one edited version exists per project."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError(f"Project not found: {project_id}.")
    if not remove_silence and not remove_fillers:
        raise ValueError("Turn on 'Remove silences' or 'Remove filler words' first.")
    clip_clean_mod._strength_settings(strength)  # validates the strength name
    # Fail fast when there is nothing to remove: run detection once
    # here so the user gets a plain 422 instead of a queued job that
    # fails in the worker (the worker re-detects anyway for the cut,
    # and keeps its own nothing-to-remove guard for races).
    plan = _plan(project_id, remove_silence, remove_fillers, strength)
    if plan["removed_seconds"] < 0.05:
        raise ValueError(_NOTHING_MSG)
    for job in list(progress_mod.JOBS.values()):
        spec = (job or {}).get("auto_edit") or {}
        if (job.get("kind") == "auto_edit" and spec.get("project_id") == project_id
                and (job.get("status") or "") not in ("done", "failed", "cancelled")):
            return {"job": job, "queue_position": 0, "auto_edit": None}
    # A fresh run replaces the previous edited version, if any.
    _delete_record(project_id)
    duration = float(project.get("duration_sec") or 0)
    job = progress_mod.create_job(
        video_name=f"Auto-edit: {project.get('name') or project_id}",
        user_email=user_email,
        project_id=project_id,
        duration_sec=duration,
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="auto_edit",
    )
    progress_mod.JOBS[job["id"]]["auto_edit"] = {
        "project_id": project_id,
        "remove_silence": bool(remove_silence),
        "remove_fillers": bool(remove_fillers),
        "strength": (strength or "normal").strip().lower(),
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "auto_edit": None}


def process_auto_edit_job(job_id: str) -> None:
    """Queue-worker step: detect, cut and build the edited video.
    The original is never touched; on any failure the job fails
    honestly and no record is created. No transcription is started
    anywhere in this path, and no minutes are charged."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("auto_edit") or {}
    project_id = spec.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None or not project_id:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Auto-edit stopped: project not found.",
                                     error="Project not found.")
        return
    try:
        plan = _plan(project_id, bool(spec.get("remove_silence")), bool(spec.get("remove_fillers")),
                     str(spec.get("strength") or "normal"))
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Auto-edit stopped: {e}", error=str(e))
        return
    if plan["removed_seconds"] < 0.05:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=_NOTHING_MSG, error="Nothing to remove.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Auto-editing — removing {plan['removed_seconds']:.1f}s "
                                         f"from {plan['original_seconds']:.1f}s.",
                                 current_clip=1, total_clips=1)
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = str(FILES_DIR / f"{project_id}.tmp.mp4")
    tmp_srt = str(FILES_DIR / f"{project_id}.tmp.srt")
    try:
        source_path = str(render_mod._source_path(project))
        clip_clean_mod.build_clean_source(source_path, plan["keep"], tmp_mp4, timeout=1800)
        remapped = clip_clean_mod.remap_segments(plan["segments"], plan["keep"])
        with open(tmp_srt, "w", encoding="utf-8") as f:
            f.write(render_mod.build_srt(remapped, 0, plan["cleaned_seconds"]))
        facts = render_mod._ffprobe(tmp_mp4)
        duration = float(facts.get("format", {}).get("duration") or 0)
        if duration <= 0:
            raise RuntimeError("Edited video has no duration.")
        if abs(duration - plan["cleaned_seconds"]) > 0.75:
            raise RuntimeError(
                f"Edited video is {duration:.1f}s but {plan['cleaned_seconds']:.1f}s was expected — validation failed.")
    except Exception as e:  # noqa: BLE001 — a failed auto-edit must not touch the original
        for p in (tmp_mp4, tmp_srt):
            try:
                os.remove(p)
            except OSError:
                pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Auto-edit failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, _video_path(project_id))
    os.replace(tmp_srt, _srt_path(project_id))
    record = {
        "project_id": project_id,
        "status": "preview",
        "language": plan["language"],
        "filler_beta": plan["filler_beta"],
        "original_seconds": plan["original_seconds"],
        "silence_seconds": plan["silence_seconds"],
        "filler_seconds": plan["filler_seconds"],
        "removed_seconds": plan["removed_seconds"],
        "cleaned_seconds": plan["cleaned_seconds"],
        "removed_share": plan["removed_share"],
        "capped": plan["capped"],
        "skipped_seconds": plan["skipped_seconds"],
        "warnings": plan["warnings"],
        "strength": plan["strength"],
        "caption_font_status": plan["caption_font_status"],
        "caption_font_note": plan["caption_font_note"],
        "remove_silence": bool(spec.get("remove_silence")),
        "remove_fillers": bool(spec.get("remove_fillers")),
        "job_id": job_id,
        "created_at": int(time.time()),
    }
    _save_record(record)
    msg = (f"Edited video ready — {plan['removed_seconds']:.1f}s removed, "
           f"{plan['original_seconds']:.1f}s became {plan['cleaned_seconds']:.1f}s. "
           f"Preview it, then keep it or discard it.")
    if plan["warnings"]:
        msg += " " + " ".join(plan["warnings"])
    progress_mod.mark_done(job_id, msg)


# --- accept / discard ------------------------------------------------------

def accept_auto_edit(project_id: str, user_email: str | None) -> dict:
    """Keep the edited version: status "preview" -> "accepted".
    Raises ValueError (API: 422/404) when there is nothing to keep."""
    record = get_auto_edit(project_id)
    if record is None:
        raise ValueError("There is no edited version for this project yet — run Auto-edit first.")
    if not _video_path(project_id).is_file():
        raise ValueError("The edited video file is gone — run Auto-edit again.")
    if record.get("status") == "accepted":
        return {"auto_edit": record_view(record)}
    record["status"] = "accepted"
    _save_record(record)
    return {"auto_edit": record_view(record)}


def discard_auto_edit(project_id: str, user_email: str | None) -> dict:
    """Discard the edited version: delete the file, the subtitles
    and the record. The original video is never touched. Raises
    ValueError (API: 422) when there is nothing to discard."""
    if get_auto_edit(project_id) is None:
        raise ValueError("There is no edited version for this project to discard.")
    _delete_record(project_id)
    return {"discarded": True}
