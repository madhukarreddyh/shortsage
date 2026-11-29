"""Video analysis for ShortSage (Phase 3): audio -> transcript -> AI highlights.

One analysis job per project, run by the queue worker:
1. ``extracting_audio`` — ffmpeg pulls 16 kHz mono audio from the
   stored video (real file, local disk today, temp download from R2
   when configured).
2. ``transcribing`` — faster-whisper transcribes it locally (free),
   detecting the language from the audio itself (Telugu/Hindi/
   English and more) — unless the user forced one. A detection below
   the admin-configurable confidence threshold (default 0.80) does NOT
   proceed: the analysis is saved flagged ``needs_language_choice``
   with the transcript kept and no highlights, and the job fails
   honestly so the user can pick the language and re-run (benchmark3:
   small mis-detected clean English as Welsh at 0.595).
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
import logging
import os
import tempfile
import threading
from datetime import datetime, timezone

from . import ai_providers as ai_mod
from . import audio as audio_mod
from . import clip_duration as clip_duration_mod
from . import emotions as emotions_mod
from . import flags as flags_mod
from . import hybrid_stt as hybrid_mod
from . import job_timings as job_timings_mod
from . import plans as plans_mod
from . import pro_wait as pro_wait_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod
from . import storage as storage_mod
from . import stt as stt_mod
from . import transcription_settings as transcription_mod
from . import virality as virality_mod
from . import visual as visual_mod

# SHORTSAGE_DATA_DIR (tests only) redirects the analysis store to
# an isolated temp dir — the None-aware form, same as render.py /
# progress.py. Without it every test analyze wrote its transcript
# into the LIVE backend/data/analysis/ directory.
DATA_DIR = os.environ.get("SHORTSAGE_DATA_DIR") or os.path.join(os.path.dirname(__file__), "..", "data")
ANALYSIS_DIR = os.path.join(DATA_DIR, "analysis")

logger = logging.getLogger("shortsage.analysis")

# Transcription must never hang silently (live incident 2026-11-23:
# a 62 s Telugu clip stalled after language detection and the job sat
# at "Transcribing 37%" forever). The decode budget SCALES with video
# length (benchmark3 safeguards): model-load allowance + video minutes
# × measured seconds-per-minute × 1.5, floored and capped — see
# transcription_settings.compute_transcription_timeout. The 30-minute
# cap is a wall-clock safety bound, not a guarantee of the full
# allowance: a 60-minute video at small's pipeline rate (60 s/min) would
# need 120 + 60 × 60 × 1.5 = 5520 s, which the cap cuts to 1800 s. Raising
# the cap is NOT safe on this host: only max_heavy_jobs (default 1)
# heavy jobs run at once, so one hung decode would hold all the
# processing capacity for hours. A clip that cannot finish in its
# scaled window fails honestly ("Transcription timed out — please
# retry") so the user can retry instead of watching a frozen bar.
# The constants below are the settings defaults (the live values come
# from transcription_settings.get_settings()); keep them in sync.
TRANSCRIBE_TIMEOUT_MIN_SEC = 120.0
TRANSCRIBE_TIMEOUT_PER_SEC = 4.0  # legacy fixed rate — superseded by the scaled formula
TRANSCRIBE_TIMEOUT_MAX_SEC = 1800.0


def transcribe_timeout_sec(duration_sec: float | None, model_name: str | None = None) -> float:
    """Scaled transcription budget for a clip of this length: load
    allowance + video minutes × measured s/min × 1.5, clamped to
    [min, max]. ``model_name`` defaults to the configured STT model."""
    if model_name is None:
        model_name = stt_mod.DEFAULT_MODEL
    return transcription_mod.compute_transcription_timeout(duration_sec, model_name)


# Serialises the duplicate check + job creation in trigger_analysis
# so two simultaneous analyze requests for one project cannot both
# slip past the check and start two transcriptions.
_TRIGGER_LOCK = threading.Lock()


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


def trigger_analysis(project_id: str, user_email: str | None = None,
                     reserve_id: str | None = None, language: str | None = None,
                     transcription_quality: str | None = None) -> dict:
    """Start an analysis job for a validated ('ready') project.
    Raises ValueError when the project is unknown or not ready yet.
    When an analysis job is ALREADY running for this project, the
    running job is returned instead of starting a second one — two
    overlapping transcriptions on one small instance stall each
    other (live incident 2026-11-23). A finished/failed/cancelled
    job does not block a re-run. Returns {job, analysis} — the new
    (or reused running) job + any previous analysis (so a re-run
    keeps the old transcript visible until the new one lands).
    reserve_id (optional): the usage reserve for this analysis —
    attached to the job record BEFORE it is enqueued, so a worker
    thread that settles the job instantly can never find the
    reserve missing (previously the attach ran after this call
    returned, and an instantly-settling job orphaned the reserve).
    language (optional): force transcription in this language
    (validated against the app's supported list — unknown codes raise
    ValueError, mapped to 422 by the API). Detection is bypassed
    entirely and the low-confidence guard does not apply. This is also
    how a flagged low-confidence detection is corrected: re-run with
    the chosen language. Returns the scaled transcription timeout
    (``transcription_timeout_sec``) so the caller can show it.
    transcription_quality (optional): "standard" | "pro" from the
    picker (None = server default: Pro for paid, Standard for
    free). Resolved + enforced here so a free user who already
    spent their one Pro taste gets the 402 upgrade refusal BEFORE
    a job is queued (ProUpgradeRequiredError, mapped to 402 by the
    API); the worker enforces it again at transcription time in
    case the taste was spent between queueing and running. A reused
    running job keeps the quality it started with — a new request's
    choice cannot change an engine mid-transcription."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError("Project not found.")
    if project.get("status") != "ready" and project.get("status") != "analysed":
        raise ValueError(
            f"This video is not ready to analyse yet (status: {project.get('status')}). "
            "Wait for the upload check to finish first."
        )
    forced_language = transcription_mod.validate_language(language)
    # No language gate: all plans include all languages (user
    # decision 2026-11-25) — a forced language is never refused for
    # language on any plan. validate_language above only rejects
    # codes the app does not support at all (same for every plan).
    # Quality picker: resolved server-side (paid -> Pro, free ->
    # Standard when nothing was sent); a free Pro pick after the
    # taste was spent refuses here with 402, before any job starts.
    quality = hybrid_mod.resolve_quality(
        transcription_quality, user_email or project.get("user_email") or "")
    hybrid_mod.enforce_pro_allowed(
        user_email or project.get("user_email") or "", quality)
    timeout_sec = transcribe_timeout_sec(project.get("duration_sec"))
    with _TRIGGER_LOCK:
        existing = progress_mod.active_job_for(project_id, kind="analyze")
        if existing is not None:
            return {"job": existing, "queue_position": 0,
                    "analysis": load_analysis(project_id), "reused": True,
                    "transcription_timeout_sec": timeout_sec}
        job = progress_mod.create_job(
            project.get("name") or "Untitled video",
            user_email=user_email or project.get("user_email"),
            project_id=project_id,
            duration_sec=project.get("duration_sec"),
            size_mb=round((project.get("size_bytes") or 0) / (1024 * 1024), 2) or None,
            demo=False,
            kind="analyze",
        )
        if forced_language:
            progress_mod.set_job_fields(job["id"], forced_language=forced_language)
            job["forced_language"] = forced_language
        progress_mod.set_job_fields(job["id"], transcription_quality=quality)
        job["transcription_quality"] = quality
        if reserve_id:
            # Attach the usage reserve BEFORE the job is enqueued:
            # the queue worker can settle a job the moment it is
            # visible, and settle_job looks the reserve up by
            # job_id — attaching after enqueue orphaned the reserve
            # (user over-charged until the daily window ended).
            from . import usage_limits as _ul
            _ul.attach_job_to_reserve(reserve_id, job["id"])
            job["usage_reservation_id"] = reserve_id
            progress_mod._save()
        queued = queue_mod.enqueue(job["id"])
    return {"job": job, "queue_position": queued["position"], "analysis": load_analysis(project_id),
            "transcription_timeout_sec": timeout_sec, "transcription_quality": quality}


def process_analysis_job(job_id: str) -> None:
    """Queue-worker step for one analysis job. Runs in a worker
    thread — never on a request. Failures fail the job with the real
    reason; the project stays 'ready' so analysis can be retried —
    the video itself is fine. The ``finally`` closes out the job's
    timing record on every path (success or failure) so failed jobs
    are timed too."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    try:
        _process_analysis_job_inner(job_id)
    finally:
        job_timings_mod.finish_job(job_id)


def _process_analysis_job_inner(job_id: str) -> None:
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
    # Multimodal (Step 3a) state, filled after transcription while
    # the video file is still available. Defaults mean "visual
    # scoring did not run" — text-only scores are used then.
    visual_scores: dict = {}
    visual_reasons: dict = {}
    visual_info = {"status": "skipped", "frames_extracted": 0,
                   "frames_requested": 0, "frames_skipped": 0,
                   "scene_cuts": 0, "frames_sent": 0,
                   "weight": virality_mod.get_visual_weight(),
                   "error": None, "scores": {}}
    # Emotions (Opus-style features): detected from the audio
    # itself, best-effort like the visual pass — any failure falls
    # back to no emotion signal and never fails the analysis.
    emotion_result: dict = {}
    emotion_info = {"status": "skipped", "moments": [],
                    "segment_emotions": {},
                    "weight": virality_mod.get_emotion_weight(),
                    "error": None}
    try:
        # Benchmark: fetching the source video (a real download on
        # remote backends, a path lookup on local disk).
        with job_timings_mod.stage_timer(job_id, "download_upload",
                                         backend=getattr(storage, "name", "local")):
            if isinstance(storage, storage_mod.LocalStorage):
                video_path = str(storage.path_for(key))
            else:
                fd, tmp_video = tempfile.mkstemp(prefix="shortsage-analyse-", suffix=".tmp")
                with os.fdopen(fd, "wb") as out:
                    out.write(storage.read_bytes(key))
                video_path = tmp_video
        progress_mod.report_progress(job_id, "extracting_audio", stage_fraction=0.5,
                                     message="Pulling the audio out of your video…")
        with job_timings_mod.stage_timer(job_id, "audio_extraction"):
            wav_path = audio_mod.extract_audio(video_path)
        progress_mod.report_progress(job_id, "extracting_audio", stage_fraction=1.0)
        progress_mod.report_progress(job_id, "transcribing", stage_fraction=0.5,
                                     message="Transcribing your video…")
        # Bounded decode: a hung transcription fails honestly instead
        # of freezing the job at its last percent forever. The budget
        # scales with video length (see transcribe_timeout_sec).
        # ``forced_language`` (from the analyze request) bypasses
        # detection entirely; otherwise the language-confidence guard
        # below stops a low-confidence detection from proceeding.
        forced_language = (job.get("forced_language")
                           or progress_mod.JOBS.get(job_id, {}).get("forced_language"))
        quality = (job.get("transcription_quality")
                   or progress_mod.JOBS.get(job_id, {}).get("transcription_quality"))
        timeout_sec = transcribe_timeout_sec(project.get("duration_sec"))
        # Pro wait (user decision 2026-11-26): a Pro job NEVER
        # silently falls back to Standard. When Pro is unavailable
        # the job pauses HERE — before any transcription runs — and
        # the user chooses: wait for Pro, or use Standard now (with
        # an accuracy note). The usage reserve stays held across the
        # wait (reserves never expire); cancelling releases it.
        _pro_email = job.get("user_email") or project.get("user_email") or ""
        if quality == hybrid_mod.QUALITY_PRO and flags_mod.is_enabled("pro_wait"):
            _pro_minutes = None
            try:
                _pro_minutes = max(0.01, round(float(project.get("duration_sec") or 0) / 60.0, 2))
            except (TypeError, ValueError):
                _pro_minutes = None
            _ok, _reason = hybrid_mod.pro_available(_pro_email, _pro_minutes)
            if not _ok:
                if _reason == "pro_unavailable":
                    # Pro is disabled or unconfigured — a wait that can
                    # never resolve on its own. Fail honestly instead
                    # of pausing forever; only pro_limit/pro_error can
                    # resolve, so only those still pause below.
                    progress_mod.report_progress(
                        job_id, "transcribing",
                        error="ShortSage Pro is not set up yet, so this video cannot use Pro quality. Use Standard quality instead, or ask the admin to set up Pro.")
                    return
                pro_wait_mod.pause_job(job_id, project_id, _pro_email, _reason,
                                       forced_language=forced_language)
                return
        with job_timings_mod.stage_timer(job_id, "transcription") as trans_timer:
            transcript = hybrid_mod.transcribe_for_user(
                wav_path, user_email=job.get("user_email") or project.get("user_email") or "",
                timeout_sec=timeout_sec, language=forced_language,
                duration_sec=project.get("duration_sec"),
                transcription_quality=quality)
            trans_timer.set_meta(model=transcript.get("model"),
                                 language=transcript.get("language"),
                                 provider=transcript.get("provider"),
                                 model_fallback=transcript.get("model_fallback"))
        # Mid-call Pro failure: transcribe_for_user already fell back
        # to Standard — discard that transcript and pause instead of
        # analysing with it. The user picks: wait, or Standard now.
        if (quality == hybrid_mod.QUALITY_PRO and flags_mod.is_enabled("pro_wait")
                and transcript.get("fallback_reason")):
            _reason = hybrid_mod.public_fallback_reason(transcript.get("fallback_reason"))
            if _reason == "pro_unavailable":
                # See the pre-check above: unconfigured Pro never
                # resolves, so fail honestly instead of pausing.
                progress_mod.report_progress(
                    job_id, "transcribing",
                    error="ShortSage Pro is not set up yet, so this video cannot use Pro quality. Use Standard quality instead, or ask the admin to set up Pro.")
                return
            if _reason in ("pro_limit", "pro_error"):
                pro_wait_mod.pause_job(job_id, project_id, _pro_email, _reason,
                                       forced_language=forced_language)
                return
        # Language-confidence guard (benchmark3): small mis-detected
        # clean English as Welsh at 0.595 — a detection below the
        # threshold must NOT silently proceed to highlights/render.
        # Save the transcript flagged needs_language_choice (no
        # highlights) and fail the job honestly; the project stays
        # 'ready' so the user can pick the language and re-analyse
        # (the failed job also releases its usage reserve). A forced
        # language never triggers this — detection was bypassed.
        threshold = float(transcription_mod.get_settings()["language_confidence_threshold"])
        guard = stt_mod.language_confidence_check(transcript, threshold)
        if guard["needs_language_choice"]:
            save_analysis(project_id, {
                "language": transcript["language"],
                "language_probability": transcript["language_probability"],
                "language_confidence_threshold": threshold,
                "needs_language_choice": True,
                "language_forced": False,
                "language_note": transcript.get("language_note"),
                "model": hybrid_mod.public_quality_label(
                    transcript.get("provider"), transcript.get("model")),
                "stt_provider": hybrid_mod.public_quality_label(
                    transcript.get("provider"), transcript.get("model")),
                "stt_fallback_reason": hybrid_mod.public_fallback_reason(
                    transcript.get("fallback_reason")),
                "segments": transcript["segments"],
                "text": transcript["text"],
                "highlights": [],
                "selected": [],
                "ai_status": "language_choice_needed",
                "ai_error": None,
                "max_clips": 0,
                "transcription_timeout_sec": timeout_sec,
                "visual": visual_info,
                # Pro wait: a Lite-now run flags the script so the UI
                # can say it may not be fully accurate.
                "lite_accuracy_notice": bool(job.get("lite_accuracy_notice")),
            })
            progress_mod.set_job_fields(
                job_id, needs_language_choice=True,
                language=transcript["language"],
                language_probability=transcript["language_probability"])
            progress_mod.report_progress(
                job_id, "transcribing",
                error=f"Language detection was uncertain — detected {transcript['language']} "
                      f"at {transcript['language_probability']:.2f} confidence, below the "
                      f"{threshold:.2f} threshold. Choose the language and re-analyse.")
            return
        job_timings_mod.set_job_meta(job_id, transcription_model=transcript.get("model"),
                                     model_fallback=transcript.get("model_fallback"),
                                     language=transcript.get("language"))
        progress_mod.report_progress(job_id, "transcribing", stage_fraction=1.0,
                                     message=f"Transcript ready — detected language: {transcript['language']}.")
        # Multimodal (Step 3a): stills aligned to the transcript
        # segments, scored by the vision model. Best-effort ONLY —
        # any failure here (no frames, no provider, a 429) falls
        # back to text-only scoring and never fails the analysis.
        # Runs here, inside the try, because the source video file
        # (tmp_video for remote storage) is deleted in the finally
        # below. Frame temp files are cleaned up in this block.
        progress_mod.report_progress(job_id, "analysing", stage_fraction=0.2,
                                     message="Checking the visuals…")
        frame_set = None
        try:
            frame_set = visual_mod.extract_frames(
                video_path, transcript["segments"],
                float(project.get("duration_sec") or 0))
            cuts: list = []
            try:
                cuts = visual_mod.detect_scene_cuts(video_path)
                visual_mod.mark_scene_cuts(frame_set, cuts, transcript["segments"])
            except Exception as e:  # noqa: BLE001 — scene cuts are enrichment only
                logger.warning("scene-cut detection failed for %s: %s", project_id, e)
            visual_info.update({
                "frames_extracted": len(frame_set["frames"]),
                "frames_requested": frame_set.get("requested", 0),
                "frames_skipped": frame_set.get("skipped", 0),
                "scene_cuts": len(cuts),
            })
            result = visual_mod.score_segments_visual(frame_set, transcript["segments"])
            visual_info.update({
                "status": result["status"],
                "frames_sent": result.get("frames_sent", 0),
                "error": result.get("error"),
                "scores": {str(k): v for k, v in result["scores"].items()},
            })
            visual_scores = dict(result["scores"])
            visual_reasons = dict(result["reasons"])
        except Exception as e:  # noqa: BLE001 — visual failure never fails analysis
            logger.warning("visual analysis failed for %s: %s", project_id, e)
            visual_info.update({"status": "unavailable", "error": str(e)})
        finally:
            visual_mod.cleanup_frame_set(frame_set)
        # Emotions (Opus-style features): the 60 detected
        # emotions (applause, cheering, laughter, crying,
        # whispering, shouting, excitement, joy, sadness, anger,
        # fear, surprise, disgust, calm, confusion, tension,
        # pride, love, boredom) from the audio itself, mapped onto
        # the transcript segments. Best-effort like the visual pass —
        # any failure falls back to no emotion signal and never
        # fails the analysis. Runs here, inside the try, because
        # the extracted WAV is deleted in the finally below.
        progress_mod.report_progress(job_id, "analysing", stage_fraction=0.35,
                                     message="Listening for the moments people reacted to…")
        try:
            emotion_result = emotions_mod.detect_emotion_moments(
                wav_path, transcript["segments"],
                float(project.get("duration_sec") or 0))
            emotion_info.update({
                "status": emotion_result.get("status") or "ok",
                "moments": emotion_result.get("moments") or [],
                "segment_emotions": emotion_result.get("segment_emotions") or {},
                "error": emotion_result.get("error"),
            })
        except Exception as e:  # noqa: BLE001 — emotion failure never fails analysis
            logger.warning("emotion detection failed for %s: %s", project_id, e)
            emotion_info.update({"status": "failed", "error": str(e)})
    except Exception as e:  # noqa: BLE001 — any extract/transcribe failure fails the job, never hangs it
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
    max_clips = plan.max_clips_per_video if plan else 3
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
    try:
        progress_mod.report_progress(job_id, "analysing", stage_fraction=0.5,
                                     message="Finding the best moments…")
        with job_timings_mod.stage_timer(job_id, "ai_highlight_selection") as hl_timer:
            highlights, source, ai_error = ai_mod.suggest_highlights_with_fallback(
                transcript["segments"], float(project.get("duration_sec") or 0), max_clips, max_clip_sec,
                visual_scores=visual_scores, visual_reasons=visual_reasons,
                segment_emotions=emotion_info.get("segment_emotions") or {},
            )
            hl_timer.set_meta(source=source, highlights=len(highlights))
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
            "language_confidence_threshold": threshold,
            "needs_language_choice": False,
            "language_forced": bool(transcript.get("language_forced")),
            "language_note": transcript.get("language_note"),
            "model": hybrid_mod.public_quality_label(
                transcript.get("provider"), transcript.get("model")),
            "stt_provider": hybrid_mod.public_quality_label(
                transcript.get("provider"), transcript.get("model")),
            "stt_fallback_reason": hybrid_mod.public_fallback_reason(
                transcript.get("fallback_reason")),
            "segments": transcript["segments"],
            "text": transcript["text"],
            "highlights": highlights,
            "selected": highlights,  # user edits this list; starts as the AI suggestion
            "ai_status": ai_status,
            "ai_error": ai_error,
            "max_clips": max_clips,
            "transcription_timeout_sec": timeout_sec,
            # Pro wait: a Lite-now run flags the script so the UI
            # can say it may not be fully accurate.
            "lite_accuracy_notice": bool(job.get("lite_accuracy_notice")),
            # Multimodal (Step 3a): frame extraction + vision
            # scoring outcome for this video (status, frame counts,
            # per-segment visual scores, admin visual weight).
            "visual": visual_info,
            # Emotions (Opus-style features): applause / laughter /
            # excitement moments from the audio (status, moments,
            # per-segment emotions, admin emotion weight).
            "emotions": emotion_info,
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
    except Exception as e:  # noqa: BLE001 — the tail must never hang the job either
        logger.exception("analysis job %s failed in highlight/save step", job_id)
        progress_mod.report_progress(
            job_id, "analysing",
            error=f"Analysis failed unexpectedly — please retry. Detail: {e}")
        return
