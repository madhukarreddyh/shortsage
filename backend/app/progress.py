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
— jobs.json genuinely persists EVERY update (``_save()`` rewrites it
on every ``_touch()``), so it is a real local mirror, not a
write-once cache. Since 2026-11-27 the Postgres ``jobs`` table is
the truth across restarts (via ``durable_store``): every create /
progress write also writes through to the row, and startup loads
the table back into JOBS (``load_jobs_from_db()``, called from
main.py). jobs.json is kept as the local mirror because it costs
nothing and keeps the pre-durable behaviour when the store is off.
The split: jobs.status is the QUEUE-STEP lifecycle (owned by
claim/complete/release in queue.py — progress never writes it);
the user-facing state (status / stage / percent / message / error)
lives in jobs.progress, the rest of the record in jobs.payload."""

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from threading import Lock

from . import durable_store as durable_store_mod

logger = logging.getLogger("shortsage.progress")

# Best-effort write-through: a failed progress write logs ONCE
# until a write succeeds again, so a store outage does not spam
# the log on every progress tick.
_DB_WRITE_WARNED = False

# Last time get_job() re-checked the jobs table for each id, so a
# slow store is probed at most once per _DB_CHECK_INTERVAL_SEC
# per job while it is non-terminal.
_DB_CHECKED_AT: dict[str, float] = {}
_DB_CHECK_INTERVAL_SEC = 10.0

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


# --- durable write-through (jobs table) --------------------------------------
# The store backend. Module attribute so tests can swap in a stub
# with the same function surface.
_store = durable_store_mod


def _db_enabled() -> bool:
    """True when the durable store is fully usable right now."""
    try:
        return _store.enabled()
    except Exception as e:  # noqa: BLE001 - a broken store check reads as disabled
        logger.warning("progress: durable store check failed: %s", e)
        return False


def _job_payload(job: dict) -> dict:
    """The jobs.payload JSONB half of a job record: everything that
    is not the live progress state and not a top-level column."""
    skip = {"id", "project_id", "status", "stage", "stage_fraction",
            "percent", "message", "current_clip", "error"}
    return {k: v for k, v in job.items() if k not in skip}


def _job_progress(job: dict) -> dict:
    """The jobs.progress JSONB half: the user-facing live state."""
    return {
        "status": job.get("status"),
        "stage": job.get("stage"),
        "stage_fraction": job.get("stage_fraction"),
        "percent": job.get("percent"),
        "message": job.get("message"),
        "current_clip": job.get("current_clip"),
        "error": job.get("error"),
    }


def _write_through_job(job: dict) -> None:
    """Best-effort write-through of one job record to the jobs
    table (progress + payload JSONB only — never jobs.status; see
    the module docstring). Must NEVER raise or break the worker:
    a failed write logs once (until a write succeeds again) and
    the in-memory record + jobs.json mirror stay live."""
    global _DB_WRITE_WARNED
    if not _db_enabled():
        return
    try:
        _store.update_job_progress(job["id"], _job_progress(job), _job_payload(job))
        _DB_WRITE_WARNED = False
    except Exception as e:  # noqa: BLE001 - progress writes must never break the worker
        if not _DB_WRITE_WARNED:
            logger.warning("progress: durable write-through failed for job %s: %s "
                           "(in-memory record + jobs.json stay live)", job["id"], e)
            _DB_WRITE_WARNED = True


def _insert_job_row(job: dict) -> None:
    """Best-effort insert of a new job's row (create_job path).
    Same never-raise rule as _write_through_job."""
    global _DB_WRITE_WARNED
    if not _db_enabled():
        return
    row = {
        "id": job["id"],
        "project_id": job.get("project_id"),
        "owner_email": job.get("user_email"),
        "kind": job.get("kind") or "upload",
        "status": "queued",
        "payload": _job_payload(job),
        "progress": _job_progress(job),
        "attempts": 0,
        "idempotency_key": job["id"],
    }
    try:
        _store.insert_job(row)
        _DB_WRITE_WARNED = False
    except Exception as e:  # noqa: BLE001 - never break job creation
        if not _DB_WRITE_WARNED:
            logger.warning("progress: durable insert failed for job %s: %s "
                           "(in-memory record + jobs.json stay live)", job["id"], e)
            _DB_WRITE_WARNED = True


def _job_from_row(row: dict) -> dict | None:
    """Rebuild an internal job dict from a jobs-table row
    (payload + progress halves merged over the columns). Returns
    None when the row cannot be interpreted."""
    try:
        payload = row.get("payload") or {}
        progress = row.get("progress") or {}
        if not isinstance(payload, dict) or not isinstance(progress, dict):
            return None
        job = {"id": str(row["id"]), "project_id": row.get("project_id"),
               "kind": row.get("kind") or "upload"}
        job.update(payload)
        job.update(progress)
        job.setdefault("video_name", "Untitled video")
        job.setdefault("status", row.get("status") or "queued")
        job.setdefault("stage", "queued")
        job.setdefault("stage_fraction", 0.0)
        job.setdefault("percent", 0.0)
        job.setdefault("message", "Waiting in the queue…")
        job.setdefault("error", None)
        # The jobs.status column is the queue-step lifecycle (owned
        # by claim/complete/release in queue.py; progress never
        # writes it). When the column is terminal but the progress
        # JSONB is not, the JSONB is stale — a worker that closed
        # the row without a progress record wrote the minimal
        # queued snapshot (verified live 2026-11-29: :8001 stole
        # the suite's upload job and closed it 'done' with the
        # progress still queued/0%). The column wins: a done job
        # must read back done, never queued-forever.
        column_status = row.get("status")
        if column_status in TERMINAL and job.get("status") not in TERMINAL:
            job["status"] = column_status
            if column_status == "done":
                job["stage"] = "done"
                job["percent"] = 100.0
                job["message"] = TERMINAL_LABELS["done"]
            elif not job.get("message"):
                job["message"] = TERMINAL_LABELS.get(column_status, "Something went wrong")
        started = job.get("started_at")
        job["started_at"] = float(started) if isinstance(started, (int, float)) else time.time()
        updated = job.get("updated_at")
        job["updated_at"] = float(updated) if isinstance(updated, (int, float)) else time.time()
        return job
    except Exception:  # noqa: BLE001 - an unreadable row is skipped, never fatal
        return None


def _merge_db_job(job: dict) -> dict:
    """Merge a DB-built job into JOBS (the DB row wins for the
    fields it carries — status/progress are the durable truth —
    but keys that live only in memory, job specs attached by
    triggers (render, broll, ...), must survive the reload.
    Replacing the dict wipes them, and a backend flip then makes
    the worker fail the job ("No clips selected", verified live
    2026-11-28 on the postgres queue). Returns the merged record."""
    existing = JOBS.get(job["id"])
    if existing is not None:
        merged = dict(existing)
        merged.update(job)
        JOBS[job["id"]] = merged
        return merged
    JOBS[job["id"]] = job
    return job


def load_jobs_from_db(limit: int = 200) -> int:
    """Startup hydration: load jobs from the jobs table into JOBS
    (the database wins on id conflicts; local-only jobs — created
    while the store was off — are kept). Covers non-terminal jobs
    plus the most recent terminal ones, newest first. Returns how
    many rows were loaded. No-op (0) when the store is not usable;
    a failed load logs and keeps the current cache. Called at
    backend startup (main.py) alongside queue recovery."""
    if not _db_enabled():
        return 0
    try:
        rows = _store.list_jobs(limit=limit, order="created_at.desc")
    except Exception as e:  # noqa: BLE001 - reads degrade gracefully
        logger.warning("progress: loading jobs from database failed: %s", e)
        return 0
    loaded = 0
    for row in rows:
        job = _job_from_row(row)
        if job is not None:
            _merge_db_job(job)
            loaded += 1
    if loaded:
        _save()
    return loaded


def hydrate_job_from_db(job_id: str) -> bool:
    """Load ONE jobs-table row into JOBS (same merge rule as
    load_jobs_from_db). Returns True when a row was found and
    merged. Best-effort — never raises. Called by the postgres
    worker right after claiming a job: the job may have been
    created by ANOTHER instance (which this process never saw) —
    without a record here the handler returns early (no record
    -> no work) and the row is closed 'done' with zero work
    performed (verified live 2026-11-29: :8001 stole the suite's
    upload job, closed it done in <2s, the project never left
    'created'). Also used by get_job() for the cross-instance
    read."""
    if not _db_enabled():
        return False
    try:
        row = _store.get_job(job_id)
    except Exception as e:  # noqa: BLE001 - a failed read degrades to no record
        logger.warning("progress: hydrating job %s from database failed: %s", job_id, e)
        return False
    if not row:
        return False
    job = _job_from_row(row)
    if job is None:
        return False
    _merge_db_job(job)
    return True


def _reset_for_tests() -> None:
    """Test-only: clear the write-warned flag (tests swap _store)."""
    global _DB_WRITE_WARNED
    _DB_WRITE_WARNED = False


def _queue_position(job: dict) -> int | None:
    """Where this job sits in the processing queue, for the "you are #N
    in line" display (benchmark3 safeguard d). 0 = running right now,
    N >= 2 = Nth in line (active jobs + pending position), None = the
    job is terminal or not in the live queue at all. The queue is
    server-side (queue.py, max_heavy_jobs default 1) — this only
    READS it. Never raises; a missing queue just means no position."""
    if job.get("status") in TERMINAL:
        return None
    try:
        from . import queue as queue_mod

        return queue_mod.queue_positions().get(job.get("id"))
    except Exception:  # noqa: BLE001 — no position is better than a broken snapshot
        return None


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
        "queue_position": _queue_position(job),
        # Language-guard fields (analysis jobs only; None/absent otherwise).
        "forced_language": job.get("forced_language"),
        "needs_language_choice": job.get("needs_language_choice"),
        "language": job.get("language"),
        "language_probability": job.get("language_probability"),
        # Pro wait (paid fallback): a Pro job paused instead of a
        # silent Standard fallback. The frontend renders the
        # wait-or-Lite choice from this; None when never paused.
        "pro_wait": (
            {"reason": job.get("pro_wait_reason"), "since": job.get("pro_wait_since")}
            if job.get("pro_wait_reason")
            else None
        ),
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
    extra: dict | None = None,
) -> dict:
    """Create a job. ``demo=True`` (the default for this endpoint) means
    the job is a local-dev demo: its stages only move via /advance.
    The Phase 2 worker creates real jobs with ``demo=False`` and moves
    them with ``report_progress()`` — never with a timer.
    ``kind`` routes the queue worker: "upload" (validate a new video)
    or "analyze" (transcribe + highlights for a validated project).
    ``extra`` (e.g. a render spec) is merged into the job BEFORE it
    is stored or its durable row is inserted, so the worker can never
    claim a job whose spec has not been attached yet: on the postgres
    queue the row is claimable the moment it is inserted, and a slow
    attach after creation (a Supabase write-through takes seconds)
    let the worker run the job spec-less — the render then failed
    "No clips selected" (verified live 2026-11-28)."""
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
    if extra:
        job.update(extra)
    JOBS[job["id"]] = job
    _save()
    _insert_job_row(job)
    return _public(job)


def get_job(job_id: str) -> dict | None:
    """The progress snapshot for one job id (what GET
    /api/jobs/{id}/progress returns). A terminal in-memory record
    is authoritative and never re-read. Otherwise the jobs table
    is the truth across instances: a job this process did not
    create — or whose worker runs on another instance — may
    already be terminal in the DB while this cache still says
    queued (verified live 2026-11-29: :8001 finished the suite's
    upload job in <2s and this endpoint still answered queued
    until the 300s poll timed out). The table is re-checked at
    most once per 10 s per job, and ONLY a terminal row overrides
    the cache — so a live local worker's fresher percent never
    moves backwards (honest-progress rule). A missing in-memory
    record adopts the row outright (a job created elsewhere
    becomes visible instead of 404). A failed read degrades to
    the in-memory answer, never an exception."""
    job = JOBS.get(job_id)
    if job is not None and job.get("status") in TERMINAL:
        return _public(job)
    if _db_enabled():
        now = time.time()
        if now - _DB_CHECKED_AT.get(job_id, 0.0) >= _DB_CHECK_INTERVAL_SEC:
            _DB_CHECKED_AT[job_id] = now
            if len(_DB_CHECKED_AT) > 500:
                for k in sorted(_DB_CHECKED_AT, key=_DB_CHECKED_AT.get)[:250]:
                    _DB_CHECKED_AT.pop(k, None)
            try:
                row = _store.get_job(job_id)
            except Exception as e:  # noqa: BLE001 - read degrades gracefully
                logger.warning("progress: cross-instance job read failed for %s: %s", job_id, e)
                row = None
            if row is not None:
                db_job = _job_from_row(row)
                if db_job is not None:
                    if job is None:
                        JOBS[job_id] = db_job
                        return _public(db_job)
                    if db_job.get("status") in TERMINAL:
                        return _public(_merge_db_job(db_job))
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
    slip in between create_job() and enqueue().

    DURABLE MODE (2026-11-27) changes the second half: with the
    Postgres queue, startup recovery requeues a restart-interrupted
    job and the DB worker claims it again, so it IS picked up and
    re-run from scratch — queue_status() (DB-backed) lists it as
    pending, so it counts as live here and a fresh analyze reuses
    it instead of starting a duplicate. That is the point of the
    durable queue; the in-memory rule above still applies when the
    durable store is off."""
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


def set_job_fields(job_id: str, **fields) -> dict | None:
    """Store extra fields on a job record (e.g. forced_language, the
    language-guard flag) so _public() can surface them. Returns the
    public snapshot, or None when the job does not exist."""
    job = JOBS.get(job_id)
    if job is None:
        return None
    job.update(fields)
    _touch(job)
    return _public(job)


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
    _write_through_job(job)


def reset_job_to_queued(job_id: str) -> dict | None:
    """Reset a NON-TERMINAL job back to queued / 0% (graceful
    shutdown release: the job will run again from scratch, so
    keeping a half-advanced stage would lie about its progress).
    Terminal jobs are never touched. Returns the public snapshot,
    or None when the job does not exist or is terminal."""
    job = JOBS.get(job_id)
    if job is None or job.get("status") in TERMINAL:
        return None
    job["status"] = "queued"
    job["stage"] = "queued"
    job["stage_fraction"] = 0.0
    job["percent"] = 0.0
    job["message"] = "Waiting in the queue…"
    job["error"] = None
    _touch(job)
    return _public(job)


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
        _notify_job_terminal(job)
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


# --- job-terminal callbacks ---------------------------------------------------
# Lets other modules (e.g. the Public API webhook dispatcher) react
# when a job reaches a terminal state, without progress.py knowing
# about them. Callbacks get the internal job dict; a failing
# callback can never break job completion.

_JOB_TERMINAL_CALLBACKS: list = []


def register_job_terminal_callback(fn) -> None:  # type: ignore[no-untyped-def]
    """Register a callback for job-terminal events. Dedupes by
    identity, so importing a module twice never double-registers."""
    if fn not in _JOB_TERMINAL_CALLBACKS:
        _JOB_TERMINAL_CALLBACKS.append(fn)


def _notify_job_terminal(job: dict) -> None:
    for fn in list(_JOB_TERMINAL_CALLBACKS):
        try:
            fn(job)
        except Exception:  # noqa: BLE001 - a bad callback must never break the worker
            logger.exception("job-terminal callback failed for %s", job.get("id"))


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
    _notify_job_terminal(job)
    return _public(job)


def requeue_job(job_id: str) -> dict | None:
    """Reset a FAILED job back to queued so the queue worker can
    retry it (queue.py's bounded transient retry). Only failed jobs
    move — a done / cancelled job is never re-run, and a running job
    is never touched. Returns the public snapshot, or None when the
    job does not exist or is not failed. Note: the failed attempt
    already settled (released) its usage reserve when it failed,
    and settle_job is idempotent per reserve — so a retried job
    that then succeeds is not charged twice (it is not re-charged
    at all). That under-charge on a retried job is the honest price
    of the retry; usage limits themselves are untouched here."""
    job = JOBS.get(job_id)
    if job is None or job.get("status") != "failed":
        return None
    job["status"] = "queued"
    job["stage"] = "queued"
    job["stage_fraction"] = 0.0
    job["percent"] = 0.0
    job["message"] = "Waiting in the queue…"
    job["error"] = None
    _touch(job)
    return _public(job)


def resume_waiting_job(job_id: str) -> dict | None:
    """Reset a WAITING job (status "waiting_for_pro", set by the Pro
    wait pause) back to queued so the queue worker can run it again
    — same job id, same usage reserve (the pause held it; the
    resumed run settles it on completion, a cancel releases it).
    Only waiting jobs move; a done / failed / cancelled / running
    job is never touched. Clears the pro_wait snapshot fields, but
    keeps transcription_quality and lite_accuracy_notice — a Lite-now
    resume must keep them. Returns the public snapshot, or None when
    the job does not exist or is not waiting."""
    job = JOBS.get(job_id)
    if job is None or job.get("status") != "waiting_for_pro":
        return None
    job["status"] = "queued"
    job["stage"] = "queued"
    job["stage_fraction"] = 0.0
    job["percent"] = 0.0
    job["message"] = "Waiting in the queue…"
    job["error"] = None
    for key in ("pro_wait_reason", "pro_wait_since"):
        job.pop(key, None)
    _touch(job)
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
