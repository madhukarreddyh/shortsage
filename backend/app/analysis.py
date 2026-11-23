"""Video analysis for ShortSage (Phase 3): audio -> transcript -> AI highlights.

One analysis job per project, run by the queue worker:
1. ``extracting_audio`` — ffmpeg pulls 16 kHz mono audio from the
   stored video (real file, local disk today, temp download from R2
   when configured).
2. ``transcribing`` — faster-whisper transcribes it locally (free),
   detecting the language from the audio itself (Telugu/Hindi/
   English and more).
3. ``analysing`` — the AI provider suggests the best moments as
   highlight clips; the suggestions are validated, clamped to the
   real video length and deduped. When no AI provider key is
   configured the transcript is still delivered and highlights are
   honestly marked unavailable — never faked.

Results are stored durably in ``backend/data/analysis/<project_id>.json``
(transcript segments + word timestamps, language, highlights,
provider status) so they survive restarts; the project carries
only summary fields (language, highlight count). The user picks /
edits the final clips from the suggestions (Phase 4 renders them).
"""
import json
import os
import tempfile
from datetime import datetime, timezone

from . import ai_providers as ai_mod
from . import audio as audio_mod
from . import clip_duration as clip_duration_mod
from . import plans as plans_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod
from . import storage as storage_mod
from . import stt as stt_mod

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
ANALYSIS_DIR = os.path.join(DATA_DIR, "analysis")


def _analysis_path(project_id: str) -> str:
    return os.path.join(ANALYSIS_DIR, f"{project_id}.json")


def save_analysis(project_id: str, data: dict) -> dict:
    os.makedirs(ANALYSIS_DIR, exist_ok=True)
    data = dict(data)
    data["project_id"] = project_id
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    with open(_analysis_path(project_id), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return data


def load_analysis(project_id: str) -> dict | None:
    try:
        with open(_analysis_path(project_id), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def trigger_analysis(project_id: str, user_email: str | None = None) -> dict:
    """Start an analysis job for a validated ('ready') project.
    Raises ValueError when the project is unknown or not ready yet.
    Returns {job, analysis} — the new real job + any previous
    analysis (so a re-run keeps the old transcript visible until
    the new one lands)."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError("Project not found.")
    if project.get("status") != "ready" and project.get("status") != "analysed":
        raise ValueError(
            f"This video is not ready to analyse yet (status: {project.get('status')}). "
            "Wait for the upload check to finish first."
        )
    job = progress_mod.create_job(
        project.get("name") or "Untitled video",
        user_email=user_email or project.get("user_email"),
        project_id=project_id,
        duration_sec=project.get("duration_sec"),
        size_mb=round((project.get("size_bytes") or 0) / (1024 * 1024), 2) or None,
        demo=False,
        kind="analyze",
    )
    queued = queue_mod.enqueue(job["id"])
    return {"job": job, "queue_position": queued["position"], "analysis": load_analysis(project_id)}


def process_analysis_job(job_id: str) -> None:
    """Queue-worker step for one analysis job. Runs in a worker
    thread — never on a request. Failures fail the job with the real
    reason; the project stays 'ready' so analysis can be retried —
    the video itself is fine."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    project_id = job.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None:
        progress_mod.report_progress(job_id, "extracting_audio", error="Project not found for this analysis.")
        return
    # The video was already validated by the upload job.
    progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                 message="Video already checked — starting transcription.")
    storage = storage_mod.get_storage()
    key = project.get("storage_key")
    if not key:
        progress_mod.report_progress(job_id, "extracting_audio", error="No stored video found for this project.")
        return
    tmp_video = None
    wav_path = None
    try:
        if isinstance(storage, storage_mod.LocalStorage):
            video_path = str(storage.path_for(key))
        else:
            fd, tmp_video = tempfile.mkstemp(prefix="shortsage-analyse-", suffix=".tmp")
            with os.fdopen(fd, "wb") as out:
                out.write(storage.read_bytes(key))
            video_path = tmp_video
        progress_mod.report_progress(job_id, "extracting_audio", stage_fraction=0.5,
                                     message="Pulling the audio out of your video…")
        wav_path = audio_mod.extract_audio(video_path)
        progress_mod.report_progress(job_id, "extracting_audio", stage_fraction=1.0)
        progress_mod.report_progress(job_id, "transcribing", stage_fraction=0.5,
                                     message="Transcribing your video…")
        transcript = stt_mod.transcribe(wav_path)
        progress_mod.report_progress(job_id, "transcribing", stage_fraction=1.0,
                                     message=f"Transcript ready — detected language: {transcript['language']}.")
    except ValueError as e:
        progress_mod.report_progress(job_id, "extracting_audio" if wav_path is None else "transcribing", error=str(e))
        return
    finally:
        if wav_path:
            try:
                os.unlink(wav_path)
            except OSError:
                pass
        if tmp_video:
            try:
                os.unlink(tmp_video)
            except OSError:
                pass
    plan = plans_mod.get_plan(project.get("plan_slug") or "starter")
    max_clips = plan.clips_per_video if plan else 3
    # Clip length: the project's chosen max (default 60s), enforced
    # server-side in the prompt, the picker and the validator. The
    # recommendation is computed from THIS video's own transcript —
    # segment lengths, speech rate, hook density — and stored with
    # the analysis so the UI can show it next to the picker.
    max_clip_sec = clip_duration_mod.effective_max_clip_sec(project)
    rec_sec, rec_reason = clip_duration_mod.recommend_max_clip_sec(
        transcript["segments"], float(project.get("duration_sec") or 0)
    )
    # Highlight chain: primary AI -> free fallback AI (OpenRouter,
    # when the admin configured a key) -> local rule picker. A rate
    # limit never retries the same provider; it switches. ai_status
    # is "fallback" when the rule picker ran, so the UI can say so
    # honestly.
    progress_mod.report_progress(job_id, "analysing", stage_fraction=0.5,
                                 message="Finding the best moments…")
    highlights, source, ai_error = ai_mod.suggest_highlights_with_fallback(
        transcript["segments"], float(project.get("duration_sec") or 0), max_clips, max_clip_sec
    )
    ai_status = (
        "configured" if source in ("ai", "openrouter") or source.startswith("custom:")
        else "fallback" if source == "local"
        else "not_configured"
    )
    progress_mod.report_progress(job_id, "analysing", stage_fraction=1.0,
                                 message=f"Found {len(highlights)} highlights." if highlights else
                                 ("AI highlights are not set up yet — transcript is ready, pick clips yourself." if ai_status == "not_configured" else "AI highlights failed — transcript is ready, pick clips yourself."))
    analysis = save_analysis(project_id, {
        "language": transcript["language"],
        "language_probability": transcript["language_probability"],
        "model": transcript["model"],
        "segments": transcript["segments"],
        "text": transcript["text"],
        "highlights": highlights,
        "selected": highlights,  # user edits this list; starts as the AI suggestion
        "ai_status": ai_status,
        "ai_error": ai_error,
        "max_clips": max_clips,
        # The max clip length this analysis used, plus the
        # best-accuracy recommendation computed from this video.
        "max_clip_sec": max_clip_sec,
        "recommended_max_clip_sec": rec_sec,
        "recommended_reason": rec_reason,
    })
    projects_mod.attach_source(
        project_id,
        language=transcript["language"],
        highlight_count=len(highlights),
        has_transcript=True,
    )
    projects_mod.set_status(project_id, "analysed")
    progress_mod.mark_done(job_id, "Analysis complete — transcript and highlights are ready.")
