"""Video upload + validation pipeline for ShortSage (Phase 2).

Flow (all real, nothing faked):
1. ``POST /api/upload`` streams the file to disk in chunks (never
   held whole in RAM), checking the plan's size cap AS the bytes
   arrive — an over-limit upload is stopped and deleted mid-stream,
   not after the whole file landed.
2. Extension + MIME are validated by ``security.validate_upload_file``
   (mp4/mov/webm only, extension must match MIME, no double
   extensions, no path traversal). A bad file is a 422 and nothing
   is stored.
3. The file is stored under a generated key
   (``projects/<project_id>/source.<ext>``) on the active storage
   backend (local disk today; R2 when configured — see storage.py),
   a project is created, and a REAL job (``demo=False``) is created
   and put on the in-memory queue. The endpoint answers 202 with
   the project + job — the file is stored, the pipeline has started.
4. A queue worker thread then runs ``process_upload_job``:
   - reports the ``uploading`` stage complete (the bytes ARE on
     disk — that is the upload finishing, honestly reported),
   - runs real ffprobe on the stored file (``validating`` stage),
   - enforces the plan's max duration from ffprobe's real duration.
   A corrupt file or a too-long video FAILS the job with the real
   reason, deletes the stored file, and marks the project failed —
   the user is never told a bad upload succeeded.
   - on success the job rests at stage ``validating``, 15% (queued 2
     + uploading 8 + validating 5), status ``queued`` — the pipeline
     continues in Phase 3 (transcription, highlights, rendering).
     The percent sits still until Phase 3 work actually happens.
"""
import logging
import os
import tempfile
import time
import uuid

from fastapi import UploadFile

from . import job_timings as job_timings_mod
from . import media as media_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod

logger = logging.getLogger("shortsage.uploads")
from . import security as security_mod
from . import storage as storage_mod
from .plans import get_plan

CHUNK_SIZE = 1024 * 1024  # 1 MB chunks while streaming the upload in


def _storage_key(project_id: str, extension: str) -> str:
    return f"projects/{project_id}/source.{extension}"


async def accept_upload(
    upload: UploadFile,
    name: str | None,
    plan_slug: str,
    user_email: str | None = None,
) -> dict:
    """Stream an upload to storage, create the project + real job, and
    enqueue the job for validation. Raises ValueError (422 in the API)
    for a bad file or an unknown plan. Returns
    {"project": ..., "job": ..., "queue_position": ...}."""
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}.")
    filename = (upload.filename or "").strip()
    content_type = upload.content_type or ""

    # Stream to a temp file, enforcing the size cap as bytes arrive.
    # (validate_upload_file also checks the final size — this is the
    # early stop so a 5 GB upload does not have to finish first.)
    # The stream time is the job's `download_upload` stage — recorded
    # on the job below, once the job exists.
    max_bytes = plan.max_upload_mb * 1024 * 1024
    tmp_fd, tmp_path = tempfile.mkstemp(prefix="shortsage-upload-", suffix=".tmp")
    size_bytes = 0
    _upload_t0 = time.monotonic()
    try:
        with os.fdopen(tmp_fd, "wb") as out:
            while True:
                chunk = await upload.read(CHUNK_SIZE)
                if not chunk:
                    break
                size_bytes += len(chunk)
                if size_bytes > max_bytes:
                    raise ValueError(
                        f"File is too big: over {plan.max_upload_mb} MB "
                        f"(max {plan.max_upload_mb} MB on the {plan.name} plan)."
                    )
                out.write(chunk)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    _upload_seconds = time.monotonic() - _upload_t0

    try:
        checked = security_mod.validate_upload_file(filename, content_type, size_bytes, plan.max_upload_mb)
    except ValueError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    # Storage quota (server-side, plan storage_gb): reject BEFORE the
    # project is created or any byte lands in user storage. A user
    # over quota (e.g. after a downgrade) gets an honest message
    # naming the limit and their current usage — nothing of theirs
    # is deleted. Anonymous uploads (no email) cannot be attributed
    # to an account, so they are not quota-checked.
    if user_email:
        try:
            from . import storage_usage as storage_usage_mod

            allowed, message, _usage = storage_usage_mod.check_upload_allowed(
                user_email, plan, size_bytes
            )
            if not allowed:
                raise ValueError(message)
        except ValueError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    project_id = str(uuid.uuid4())
    project_name = (name or "").strip() or os.path.splitext(filename)[0][:200] or "Untitled video"
    project = projects_mod.create_project(
        project_id, project_name[:200], plan_slug, user_email=user_email
    )
    storage = storage_mod.get_storage()
    key = _storage_key(project_id, checked["extension"])
    try:
        storage.save_file(key, tmp_path)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    projects_mod.attach_source(
        project_id,
        storage_key=key,
        storage_backend=storage.name,
        original_filename=filename,
        size_bytes=size_bytes,
        mime=checked["content_type"],
    )
    # Real-quality notice (user order 2026-11-23): probe the stored
    # file NOW (local disk only — a remote backend leaves this to the
    # validation job) so the upload response already carries the true
    # source resolution. A probe failure here never fails the upload:
    # the async validation job probes again and reports honestly.
    _local = _local_path_for(storage, key)
    if _local is not None:
        try:
            _probe = media_mod.probe_video(_local)
            projects_mod.attach_source(
                project_id,
                duration_sec=_probe["duration_sec"],
                width=_probe["width"],
                height=_probe["height"],
            )
        except ValueError:
            pass
    job = progress_mod.create_job(
        project_name,
        user_email=user_email,
        project_id=project_id,
        size_mb=round(size_bytes / (1024 * 1024), 2),
        demo=False,
    )
    projects_mod.attach_source(project_id, job_id=job["id"])
    # Benchmark: the upload stream measured above is this job's
    # `download_upload` stage (the bytes landing on disk).
    job_timings_mod.record_stage(
        job["id"], "download_upload", _upload_seconds,
        meta={"size_mb": round(size_bytes / (1024 * 1024), 2)},
        kind="upload", project_id=project_id, user_email=user_email,
        video_name=project_name)
    queued = queue_mod.enqueue(job["id"])
    return {
        "project": projects_mod.get_project(project_id),
        "job": job,
        "queue_position": queued["position"],
        "storage_backend": storage.name,
    }


def _local_path_for(storage: object, key: str) -> str | None:
    """A real filesystem path for the stored file when the backend is
    local disk, else None (R2 files are downloaded to a temp file)."""
    if isinstance(storage, storage_mod.LocalStorage):
        return str(storage.path_for(key))
    return None


def process_upload_job(job_id: str) -> None:
    """Queue-worker step for one uploaded video: report the upload
    done, ffprobe the stored file, enforce the plan duration cap.
    Runs in a worker thread — never on a request. Failures fail the
    job with the real reason and clean up the stored file. The
    ``finally`` closes out the job's timing record on every path
    (success or failure) so failed jobs are timed too."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    try:
        _process_upload_job_inner(job_id)
    finally:
        job_timings_mod.finish_job(job_id)


def _process_upload_job_inner(job_id: str) -> None:
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    project_id = job.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None:
        progress_mod.report_progress(job_id, "validating", error="Project not found for this upload.")
        return
    storage = storage_mod.get_storage()
    key = project.get("storage_key")
    if not key:
        progress_mod.report_progress(job_id, "validating", error="No stored video found for this project.")
        projects_mod.set_status(project_id, "failed")
        return
    # Uploading is genuinely finished: the bytes are on the backend.
    progress_mod.report_progress(job_id, "uploading", stage_fraction=1.0)
    tmp_path = None
    try:
        local_path = _local_path_for(storage, key)
        if local_path is None:
            tmp_fd, tmp_path = tempfile.mkstemp(prefix="shortsage-probe-", suffix=".tmp")
            with os.fdopen(tmp_fd, "wb") as out:
                out.write(storage.read_bytes(key))
            local_path = tmp_path
        # Benchmark: the source download (remote backends) is part of
        # the ffprobe stage's wall time only when a download happens;
        # the probe itself is timed here.
        with job_timings_mod.stage_timer(job_id, "ffprobe"):
            probe = media_mod.probe_video(local_path)
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", error=str(e))
        storage.delete(key)
        projects_mod.set_status(project_id, "failed")
        return
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    plan = get_plan(project.get("plan_slug") or "starter")
    with job_timings_mod.stage_timer(job_id, "validation"):
        try:
            media_mod.check_duration(
                probe["duration_sec"], plan.max_video_minutes if plan else 15,
                plan.name if plan else "Free",
            )
        except ValueError as e:
            progress_mod.report_progress(job_id, "validating", error=str(e))
            storage.delete(key)
            projects_mod.set_status(project_id, "failed")
            return
        progress_mod.update_job_media(job_id, probe["duration_sec"], round(probe["size_bytes"] / (1024 * 1024), 2))
        projects_mod.attach_source(
            project_id,
            duration_sec=probe["duration_sec"],
            width=probe["width"],
            height=probe["height"],
        )
    projects_mod.set_status(project_id, "ready")
    progress_mod.report_progress(
        job_id,
        "validating",
        stage_fraction=1.0,
        message="Video checked — ready for transcription.",
    )
    # The worker finishes here: mark the job done (never leave it
    # sitting at "validating" 15% forever — the same mark_done rule
    # as analysis/render/trim/combine). The project is already "ready".
    progress_mod.mark_done(job_id, "Video checked — ready for transcription.")


def process_job(job_id: str) -> None:
    """Queue-worker dispatcher: routes by the job's kind. Upload jobs
    are validated (Phase 2); analysis jobs are transcribed and
    highlighted (Phase 3). Any unexpected exception from a worker
    step fails the job with the real reason — a worker thread must
    never die silently and leave a job frozen at its last percent
    (live incident 2026-11-23: a stalled transcription left the job
    at "Transcribing 37%" forever with no error anywhere)."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    try:
        if job.get("kind") == "analyze":
            from . import analysis as analysis_mod

            analysis_mod.process_analysis_job(job_id)
        elif job.get("kind") == "render":
            from . import render as render_mod

            render_mod.process_render_job(job_id)
        elif job.get("kind") == "trim":
            from . import clips_editor as clips_editor_mod

            clips_editor_mod.process_trim_job(job_id)
        elif job.get("kind") == "restyle":
            from . import clips_editor as clips_editor_mod

            clips_editor_mod.process_restyle_job(job_id)
        elif job.get("kind") == "clean":
            from . import clip_clean as clip_clean_mod

            clip_clean_mod.process_clean_job(job_id)
        elif job.get("kind") == "combine":
            from . import combine as combine_mod

            combine_mod.process_combine_job(job_id)
        elif job.get("kind") == "live_cut":
            from . import live_watch_capture as live_watch_capture_mod

            live_watch_capture_mod.process_live_cut_job(job_id)
        else:
            process_upload_job(job_id)
    except Exception as e:  # noqa: BLE001 — fail the job honestly, never hang it
        logger.exception("job %s failed unexpectedly", job_id)
        current = progress_mod.JOBS.get(job_id)
        stage = (current or {}).get("stage") or "queued"
        if stage not in progress_mod._STAGE_INDEX:
            stage = "queued"
        progress_mod.report_progress(
            job_id, stage,
            error=f"Processing failed unexpectedly — please retry. Detail: {e}",
        )


# The queue workers call this handler for every enqueued job.
queue_mod.register_handler(process_job)
