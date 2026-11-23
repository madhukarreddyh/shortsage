"""Real-time live progress for video processing jobs (Phase 1/2).

HONEST-PROGRESS RULE — the percent shown to a user only ever moves when
a real stage completes or the real worker reports it:
- Each stage has a fixed weight (below). A job's percent is
  ``stage_start + stage_fraction * stage_weight``.
- ``stage_fraction`` is set ONLY by ``report_progress()`` — called by the
  Phase 2/3 worker when it actually finishes part of a stage (e.g. a clip
  rendered, a transcription chunk done) — or by ``advance()`` on a DEMO
  job, so the UI can be tested end-to-end.
- There is NO timer, NO fake increment, NO setInterval that nudges the
  percent in production code. If the worker is silent, the bar sits
  still and says so (the stage message + elapsed time keep updating,
  the percent does not move). A stuck job is visible, not papered over.

Local dev store: in-memory dict mirrored to ``backend/data/jobs.json``
(lost on restart in production — Postgres ``processing_jobs`` is the
source of truth there, per docs/ARCHITECTURE.md)."""

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from threading import Lock

logger = logging.getLogger("shortsage.progress")

_SAVE_LOCK = Lock()
# SHORTSAGE_DATA_DIR (tests only) redirects the jobs store to an
# isolated temp dir; production always uses backend/data.
DATA_DIR = os.environ.get("SHORTSAGE_DATA_DIR") or os.path.join(os.path.dirname(__file__), "..", "data")
JOBS_FILE = os.path.join(DATA_DIR, "jobs.json")

# (stage key, plain-words label, weight in percent points). Weights sum to 100.
STAGES: list[tuple[str, str, float]] = [
    ("queued", "Waiting in the queue…", 2),
    ("uploading", "Uploading your video…", 8),
    ("validating", "Checking your video…", 5),
    ("extracting_audio", "Extracting audio…", 7),
    ("transcribing", "Transcribing your video…", 30),
    ("analysing", "AI is finding highlights…", 16),
    ("rendering", "Rendering clips…", 20),
    ("subtitles", "Adding subtitles…", 7),
    ("finalising", "Finalising your Shorts…", 5),
]
TERMINAL = {"done", "failed", "cancelled"}
TERMINAL_LABELS = {
    "done": "Done — your Shorts are ready!",
    "failed": "Something went wrong",
    "cancelled": "Cancelled",
}

_STAGE_INDEX = {key: i for i, (key, _label, _w) in enumerate(STAGES)}
_STAGE_START: dict[str, float] = {}
_acc = 0.0
for _key, _label, _weight in STAGES:
    _STAGE_START[_key] = _acc
    _acc += _weight


def stage_label(stage: str) -> str:
    for key, label, _w in STAGES:
        if key == stage:
            return label
    return TERMINAL_LABELS.get(stage, stage)


def _percent_for(stage: str, fraction: float) -> float:
    if stage == "done":
        return 100.0
    if stage in TERMINAL:
        # failed/cancelled: freeze at the last real percent.
        return None  # type: ignore[return-value]
    start = _STAGE_START[stage]
    weight = STAGES[_STAGE_INDEX[stage]][2]
    return round(start + max(0.0, min(1.0, fraction)) * weight, 1)


def _estimate_total_seconds(duration_sec: float | None, size_mb: float | None) -> float:
    """Rough total-processing estimate (seconds) — clearly an estimate,
    only ever used for the ETA display. CPU transcribe + render run at
    roughly half real-time; uploads scale with file size."""
    total = 20.0
    if duration_sec:
        total += duration_sec * 0.6
    if size_mb:
        total += size_mb * 0.15
    return total


def _save() -> None:
    # The queue worker threads report progress too — serialise the
    # mirror-file writes so two threads can never interleave a save.
    with _SAVE_LOCK:
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(JOBS_FILE, "w", encoding="utf-8") as f:
                json.dump({"jobs": list(JOBS.values())}, f, indent=2)
        except OSError:
            pass  # local-dev mirror is best-effort; memory is the live store


def _load() -> dict[str, dict]:
    try:
        with open(JOBS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {j["id"]: j for j in data.get("jobs", []) if isinstance(j, dict) and "id" in j}
    except (OSError, ValueError, KeyError):
        return {}


JOBS: dict[str, dict] = _load()


def _public(job: dict) -> dict:
    """The snapshot the frontend polls/streams. Percent + ETA are derived
    here, never stored, so they can never drift from the stage."""
    now = time.time()
    elapsed = round(now - job["started_at"], 1)
    if job["status"] == "done":
        eta = 0.0
    else:
        total = _estimate_total_seconds(job.get("duration_sec"), job.get("size_mb"))
        eta = round(max(0.0, total * (100.0 - job["percent"]) / 100.0), 0)
    return {
        "id": job["id"],
        "project_id": job.get("project_id"),
        "kind": job.get("kind", "upload"),
        "video_name": job.get("video_name"),
        "user_email": job.get("user_email"),
        "demo": job.get("demo", False),
        "status": job["status"],
        "stage": job["stage"],
        "stage_label": stage_label(job["stage"]),
        "percent": job["percent"],
        "message": job["message"],
        "current_clip": job.get("current_clip"),
        "total_clips": job.get("total_clips"),
        "error": job.get("error"),
        "elapsed_seconds": elapsed,
        "eta_seconds": eta,
        "eta_is_estimate": True,
        "stages": [
            {
                "key": key,
                "label": label,
                "state": (
                    "done"
                    if _STAGE_INDEX[key] < _STAGE_INDEX.get(job["stage"], 0) or job["status"] == "done"
                    else "active"
                    if key == job["stage"]
                    else "waiting"
                ),
            }
            for key, label, _w in STAGES
        ],
        "updated_at": job["updated_at"],
    }


def create_job(
    video_name: str,
    user_email: str | None = None,
    project_id: str | None = None,
    duration_sec: float | None = None,
    size_mb: float | None = None,
    total_clips: int | None = None,
    demo: bool = False,
    kind: str = "upload",
) -> dict:
    """Create a job. ``demo=True`` (the default for this endpoint) means
    the job is a local-dev demo: its stages only move via /advance.
    The Phase 2 worker creates real jobs with ``demo=False`` and moves
    them with ``report_progress()`` — never with a timer.
    ``kind`` routes the queue worker: "upload" (validate a new video)
    or "analyze" (transcribe + highlights for a validated project)."""
    job = {
        "id": str(uuid.uuid4()),
        "project_id": project_id,
        "kind": kind or "upload",
        "video_name": video_name.strip() or "Untitled video",
        "user_email": (user_email or "").strip().lower() or None,
        "demo": demo,
        "status": "queued",
        "stage": "queued",
        "stage_fraction": 0.0,
        "percent": 0.0,
        "message": "Waiting in the queue…",
        "current_clip": None,
        "total_clips": total_clips,
        "error": None,
        "duration_sec": duration_sec,
        "size_mb": size_mb,
        "started_at": time.time(),
        "updated_at": time.time(),
    }
    JOBS[job["id"]] = job
    _save()
    return _public(job)


def get_job(job_id: str) -> dict | None:
    job = JOBS.get(job_id)
    return _public(job) if job else None


def list_jobs(status: str | None = None, limit: int = 50) -> list[dict]:
    """All jobs, newest first — what GET /api/jobs returns. Optional
    status filter (queued / done / failed / cancelled)."""
    jobs = sorted(JOBS.values(), key=lambda j: j.get("started_at") or 0, reverse=True)
    if status:
        jobs = [j for j in jobs if j.get("status") == status]
    return [_public(j) for j in jobs[: max(1, min(limit, 200))]]


def active_job_for(project_id: str | None, kind: str | None = None) -> dict | None:
    """The newest non-terminal job for a project (optionally of one
    kind), as the public snapshot — or None when there is none. A job
    is active while its status is not done/failed/cancelled: the
    worker never moves the status while it runs, so a job sitting at
    status "queued" with an advancing stage IS running. Used by the
    analyze endpoint so a second analyze for a project that is
    already being analysed reuses the running job instead of starting
    a second transcription on the same video.

    RESTART RULE — a job only counts as active when it is in the
    LIVE in-memory queue (pending or running in a worker). Jobs are
    reloaded from jobs.json on restart but the queue itself is
    in-memory and starts empty, so a job interrupted by a restart
    is never picked up again; without this check it would sit
    non-terminal forever and block every re-analysis of its project
    (the dedupe guard would keep returning it as "reused"). Such a
    stale job is ignored here — a fresh analyze starts a new job —
    and the stale record stays visible in the job list as queued,
    which is honest: it never ran. This is deliberately read-only:
    nothing here rewrites the stored job, so a genuinely running job
    can never be failed by mistake. The check+create in
    trigger_analysis runs under one lock, so no second trigger can
    slip in between create_job() and enqueue()."""
    if not project_id:
        return None
    # Lazy import: queue.py never imports progress, but keep the
    # dependency one-way anyway (progress is imported first at boot).
    from . import queue as queue_mod

    try:
        live = queue_mod.queue_status()
        live_ids = set(live.get("pending_job_ids") or []) | set(live.get("active_job_ids") or [])
    except Exception:  # noqa: BLE001 — queue state must never break the lookup
        live_ids = None  # fall back to the status-only check below
    best = None
    for job in JOBS.values():
        if job.get("project_id") != project_id:
            continue
        if kind is not None and job.get("kind") != kind:
            continue
        if job.get("status") in TERMINAL:
            continue
        if live_ids is not None and job.get("id") not in live_ids:
            continue  # stale: interrupted by a restart, never re-enqueued
        if best is None or (job.get("started_at") or 0) > (best.get("started_at") or 0):
            best = job
    return _public(best) if best is not None else None


def update_job_media(job_id: str, duration_sec: float | None, size_mb: float | None) -> None:
    """Fill in the real duration/size once the worker probed the file
    — the ETA estimate uses these, so it gets honest after validation."""
    job = JOBS.get(job_id)
    if job is None:
        return None
    if duration_sec is not None:
        job["duration_sec"] = duration_sec
    if size_mb is not None:
        job["size_mb"] = size_mb
    _touch(job)


def _touch(job: dict) -> None:
    job["updated_at"] = time.time()
    _save()


def report_progress(
    job_id: str,
    stage: str,
    stage_fraction: float | None = None,
    message: str | None = None,
    current_clip: int | None = None,
    total_clips: int | None = None,
    error: str | None = None,
) -> dict | None:
    """The real worker's reporting hook (Phase 2/3). Percent moves ONLY
    because the worker said a stage (part-)finished. A report for an
    earlier stage than the current one is ignored — progress never
    goes backwards. ``error`` marks the job failed and freezes the
    percent where it honestly stopped."""
    job = JOBS.get(job_id)
    if job is None:
        return None
    if job["status"] in TERMINAL:
        return _public(job)
    if error:
        job["status"] = "failed"
        # Keep job["stage"] as the last real stage — the checklist shows
        # honestly where it stopped, and the percent stays frozen there.
        job["error"] = error
        job["message"] = f"Failed: {error}"
        _touch(job)
        # Usage limits (2026-11-23): a failed job releases its held
        # minutes — a failure never charges. Never breaks the report.
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.settle_job(job_id, success=False)
        except Exception:  # noqa: BLE001
            pass
        # "Task failed" bell for the job owner (never breaks the report).
        try:
            from . import notifications as _notifications_mod

            _notifications_mod.notify_job_failed(job)
        except Exception:  # noqa: BLE001
            logger.exception("job-failed notification failed for %s", job_id)
        return _public(job)
    if stage not in _STAGE_INDEX:
        raise ValueError(f"Unknown stage: {stage}. Valid stages: {', '.join(_STAGE_INDEX)}.")
    if _STAGE_INDEX[stage] < _STAGE_INDEX[job["stage"]]:
        return _public(job)  # never move backwards
    if total_clips is not None:
        job["total_clips"] = total_clips
    if current_clip is not None:
        job["current_clip"] = current_clip
    if stage == "rendering" and job.get("total_clips"):
        # Clip-level fraction: clip 3 of 5 at 0% = 40% through rendering.
        clip_n = (current_clip or 1) - 1
        frac = (clip_n + (stage_fraction or 0.0)) / job["total_clips"]
        stage_fraction = max(0.0, min(1.0, frac))
    if stage_fraction is not None:
        job["stage_fraction"] = max(0.0, min(1.0, stage_fraction))
    if stage != job["stage"]:
        job["stage"] = stage
        job["stage_fraction"] = job["stage_fraction"] if stage_fraction is not None else 0.0
    job["percent"] = _percent_for(job["stage"], job["stage_fraction"])  # type: ignore[arg-type]
    job["message"] = message or _render_message(job)
    _touch(job)
    return _public(job)


def _render_message(job: dict) -> str:
    if job["stage"] == "rendering" and job.get("current_clip") and job.get("total_clips"):
        return f"Rendering clip {job['current_clip']} of {job['total_clips']}…"
    return stage_label(job["stage"])


def advance(job_id: str) -> dict | None:
    """Dev-only: move a DEMO job one stage forward (current stage to
    100%, next stage starts). Real jobs can never advance this way —
    only the worker's report_progress() moves them. Returns None if
    the job does not exist; raises ValueError for a non-demo job."""
    job = JOBS.get(job_id)
    if job is None:
        return None
    if not job.get("demo"):
        raise ValueError("Only demo jobs can be advanced — real jobs move only when the worker reports progress.")
    if job["status"] in TERMINAL:
        return _public(job)
    idx = _STAGE_INDEX[job["stage"]]
    if idx + 1 >= len(STAGES):
        job["status"] = "done"
        job["stage"] = "done"
        job["percent"] = 100.0
        job["message"] = TERMINAL_LABELS["done"]
    else:
        job["stage"] = STAGES[idx + 1][0]
        job["stage_fraction"] = 0.0
        job["percent"] = _percent_for(job["stage"], 0.0)  # type: ignore[arg-type]
        job["message"] = stage_label(job["stage"])
    _touch(job)
    return _public(job)


def mark_done(job_id: str, message: str | None = None) -> dict | None:
    """Worker hook: mark a REAL job done when its pipeline finished.
    ``report_progress()`` cannot do this — "done" is a terminal
    status, not a stage, and only the demo ``advance()`` set it
    before Phase 3 (the first real worker that finishes a job).
    Sets status + stage + 100% + message, mirroring ``cancel_job``.
    Returns None when the job does not exist."""
    job = JOBS.get(job_id)
    if job is None:
        return None
    if job["status"] in TERMINAL:
        return _public(job)
    job["status"] = "done"
    job["stage"] = "done"
    job["percent"] = 100.0
    job["message"] = message or TERMINAL_LABELS["done"]
    _touch(job)
    # Usage limits (2026-11-23): a finished analyze job converts its
    # held minutes into a charge of the ACTUAL video minutes. Jobs
    # with no usage reservation (upload/render/trim) are a no-op.
    try:
        from . import usage_limits as _usage_mod

        if (job.get("kind") or "") == "analyze":
            actual = None
            try:
                actual = round(float(job.get("duration_sec") or 0) / 60, 2)
            except (TypeError, ValueError):
                actual = None
            _usage_mod.settle_job(job_id, success=True, actual_minutes=actual)
    except Exception:  # noqa: BLE001
        pass
    # "Task complete" bell for the job owner (never breaks the worker).
    # This is the single choke point: every worker (upload, analysis,
    # render, trim, combine) finishes through mark_done.
    try:
        from . import notifications as _notifications_mod

        _notifications_mod.notify_job_done(job)
    except Exception:  # noqa: BLE001
        logger.exception("job-done notification failed for %s", job_id)
    return _public(job)


def cancel_job(job_id: str) -> dict | None:
    job = JOBS.get(job_id)
    if job is None:
        return None
    if job["status"] not in TERMINAL:
        job["status"] = "cancelled"
        # Keep the last real stage + percent — the user sees where it stopped.
        job["message"] = TERMINAL_LABELS["cancelled"]
        _touch(job)
        # Usage limits (2026-11-23): a cancelled job releases its
        # held minutes — a cancellation never charges.
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.settle_job(job_id, success=False)
        except Exception:  # noqa: BLE001
            pass
    return _public(job)


async def progress_stream(job_id: str):
    """SSE generator: yields a `progress` event whenever the snapshot
    changes, plus a `: heartbeat` comment every 15 s so proxies don't
    close the stream. Ends (after a final event) when the job reaches
    a terminal state."""
    last = None
    idle_since = time.time()
    while True:
        job = JOBS.get(job_id)
        if job is None:
            yield 'event: error\ndata: {"detail": "Job not found"}\n\n'
            return
        snap = _public(job)
        payload = json.dumps(snap)
        if payload != last:
            last = payload
            idle_since = time.time()
            yield f"event: progress\ndata: {payload}\n\n"
        if snap["status"] in TERMINAL:
            return
        if time.time() - idle_since > 15:
            idle_since = time.time()
            yield ": heartbeat\n\n"
        await asyncio.sleep(0.5)
