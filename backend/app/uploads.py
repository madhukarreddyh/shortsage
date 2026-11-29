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
    workspace_id: str | None = None,
) -> dict:
    """Stream an upload to storage, create the project + real job, and
    enqueue the job for validation. Raises ValueError (422 in the API)
    for a bad file or an unknown plan. Returns
    {"project": ..., "job": ..., "queue_position": ...}. With
    workspace_id (Phase 7) the project lands in that workspace and
    the OWNER's plan caps + the workspace storage quota apply."""
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}.")
    # Phase 7: a workspace upload is Editor+ work — checked BEFORE
    # any byte streams, so a non-member never gets to upload.
    if workspace_id:
        from . import workspaces as workspaces_mod

        try:
            workspaces_mod.require_member(workspace_id, user_email or "", "editor")
        except workspaces_mod.WorkspaceError as e:
            raise ValueError(e.detail) from e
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

    # The file is on disk now — the rest is identical to a link
    # import (see link_import.py): validate, quota, store, project,
    # probe, job, enqueue. This function owns tmp_path and deletes
    # it; accept_stored_file never deletes its input.
    try:
        return accept_stored_file(
            tmp_path, filename, content_type, size_bytes, name, plan_slug,
            user_email=user_email, workspace_id=workspace_id,
            download_seconds=_upload_seconds,
        )
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def accept_stored_file(
    tmp_path: str,
    filename: str,
    content_type: str,
    size_bytes: int,
    name: str | None,
    plan_slug: str,
    user_email: str | None = None,
    workspace_id: str | None = None,
    download_seconds: float = 0.0,
) -> dict:
    """Take a video file that is ALREADY on disk at ``tmp_path`` and
    run the exact same intake as :func:`accept_upload`: validate
    (extension + MIME + plan size cap), storage quota, store under a
    generated key, create the project, probe it, create the real
    validation job and enqueue it. The caller owns ``tmp_path`` and
    must delete it afterwards. Raises ValueError (422 in the API)
    for a bad file or an unknown plan. Returns the same dict as
    ``accept_upload``. Used by paste-link import, where the file
    arrives from a download instead of a multipart upload — nothing
    downstream of this point knows or cares where the bytes came
    from."""
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}.")
    # Phase 7: a workspace upload is Editor+ work; its storage
    # quota is the workspace's (owner plan limit), checked after
    # the stream lands, beside the personal check below.
    if workspace_id:
        from . import workspaces as workspaces_mod

        try:
            workspaces_mod.require_member(workspace_id, user_email or "", "editor")
        except workspaces_mod.WorkspaceError as e:
            raise ValueError(e.detail) from e

    checked = security_mod.validate_upload_file(filename, content_type, size_bytes, plan.max_upload_mb)

    # Storage quota (server-side, plan storage_gb): reject BEFORE the
    # project is created or any byte lands in user storage. A user
    # over quota (e.g. after a downgrade) gets an honest message
    # naming the limit and their current usage — nothing of theirs
    # is deleted. Anonymous uploads (no email) cannot be attributed
    # to an account, so they are not quota-checked.
    if user_email:
        from . import storage_usage as storage_usage_mod

        if workspace_id:
            # Phase 7: the workspace quota (owner plan limit),
            # not the member's personal quota.
            usage = storage_usage_mod.compute_workspace_usage(workspace_id, plan)
            if usage["usage_bytes"] + size_bytes > usage["limit_bytes"]:
                raise ValueError(
                    "Storage full. Delete old projects or upgrade for more space.")
        else:
            allowed, message, _usage = storage_usage_mod.check_upload_allowed(
                user_email, plan, size_bytes
            )
            if not allowed:
                raise ValueError(message)

    project_id = str(uuid.uuid4())
    project_name = (name or "").strip() or os.path.splitext(filename)[0][:200] or "Untitled video"
    project = projects_mod.create_project(
        project_id, project_name[:200], plan_slug, user_email=user_email,
        workspace_id=workspace_id,
    )
    storage = storage_mod.get_storage()
    key = _storage_key(project_id, checked["extension"])
    storage.save_file(key, tmp_path)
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
    # Benchmark: the upload/download stream measured above is this
    # job's `download_upload` stage (the bytes landing on disk).
    job_timings_mod.record_stage(
        job["id"], "download_upload", download_seconds,
        meta={"size_mb": round(size_bytes / (1024 * 1024), 2)},
        kind="upload", project_id=project_id, user_email=user_email,
        video_name=project_name)
    queued = queue_mod.enqueue(job["id"])
    # Storage warning (plans-spec §3): the 202 response carries the
    # user's post-upload usage — including the 80% warning flag +
    # message when the upload pushed them into the warn band — so the
    # upload form can show it immediately. A usage-compute failure
    # here never fails the upload (the dashboard meter reads the same
    # endpoint live anyway).
    storage_usage = None
    if user_email:
        try:
            from . import storage_usage as storage_usage_mod

            if workspace_id:
                storage_usage = storage_usage_mod.compute_workspace_usage(workspace_id, plan)
            else:
                storage_usage = storage_usage_mod.compute_usage(user_email, plan)
        except Exception:  # noqa: BLE001 — usage is advisory on upload
            storage_usage = None
    return {
        "project": projects_mod.get_project(project_id),
        "job": job,
        "queue_position": queued["position"],
        "storage_backend": storage.name,
        "storage": storage_usage,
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
        elif job.get("kind") == "auto_edit":
            from . import auto_edit as auto_edit_mod

            auto_edit_mod.process_auto_edit_job(job_id)
        elif job.get("kind") == "enhance_clip":
            from . import speech_enhance as speech_enhance_mod

            speech_enhance_mod.process_enhance_clip_job(job_id)
        elif job.get("kind") == "enhance_project":
            from . import speech_enhance as speech_enhance_mod

            speech_enhance_mod.process_enhance_project_job(job_id)
        elif job.get("kind") == "library_apply_clip":
            from . import media_library as media_library_mod

            media_library_mod.process_apply_clip_job(job_id)
        elif job.get("kind") == "library_apply_project":
            from . import media_library as media_library_mod

            media_library_mod.process_apply_project_job(job_id)
        elif job.get("kind") == "combine":
            from . import combine as combine_mod

            combine_mod.process_combine_job(job_id)
        elif job.get("kind") == "live_cut":
            from . import live_watch_capture as live_watch_capture_mod

            live_watch_capture_mod.process_live_cut_job(job_id)
        elif job.get("kind") == "reframe_analyze":
            from . import reframe as reframe_mod

            reframe_mod.process_reframe_analyze_job(job_id)
        elif job.get("kind") == "reframe_render":
            from . import reframe as reframe_mod

            reframe_mod.process_reframe_render_job(job_id)
        elif job.get("kind") == "translate":
            from . import translation as translation_mod

            translation_mod.process_translate_job(job_id)
        elif job.get("kind") == "translation_render":
            from . import translation as translation_mod

            translation_mod.process_translation_render_job(job_id)
        elif job.get("kind") == "broll_suggest":
            from . import broll as broll_mod

            broll_mod.process_broll_suggest_job(job_id)
        elif job.get("kind") == "broll_render":
            from . import broll as broll_mod

            broll_mod.process_broll_render_job(job_id)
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
