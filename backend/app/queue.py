"""Durable processing queue for ShortSage (Phase 2, durable
rewrite 2026-11-27).

The queue lives in Postgres (the ``jobs`` table, via
``durable_store``) so queued / running jobs survive a backend
restart. No Redis is needed: workers claim jobs with the
``claim_job`` RPC (FIFO, SELECT ... FOR UPDATE SKIP LOCKED), so
two processes can never claim the same job. Redis may be added
later as an OPTIONAL speed layer only — it must have AOF
persistence ON and must be rebuildable from the database, never
the only copy (see docs/durable-operations.md). It is OFF by
default and this module never requires it.

When the durable store is NOT usable this module falls back to
the original in-memory queue with identical semantics, and says
so loudly (error log on every mode decision + a ``backend`` flag
in queue_status()): the app must keep working until the durable
DDL lands. Fallback happens ONLY for "not configured at all" or
"DDL not run yet" (DurableStoreNotReady — PGRST205/PGRST202). A
configured store that fails transiently (network / 5xx /
timeout) FAILS LOUDLY — enqueue raises DurableStoreError — so a
job is never silently lost. See durable_store.py for the
fail-open / fail-closed rules.

Semantics (unchanged from the in-memory queue):
- FIFO: jobs are processed in the order they were uploaded.
- Worker concurrency is the admin setting ``max_heavy_jobs``
  (default 1): at most that many heavy jobs (analyze / render /
  transcribe — every job on this queue is heavy) run at once. A
  further upload waits in the queue; its job stays at stage
  ``queued`` (percent 0) until a slot frees up — the user sees
  "Waiting in the queue…", not a fake moving bar. The setting
  lives in the ``worker`` section of ``backend/data/
  admin_settings.json`` (same shared file / env override as the
  other admin settings) and is read live on every job start, so
  an admin change applies to the next job without a restart.
  Raising it above 1 lets heavy jobs overlap on a bigger host;
  lowering it never interrupts a job already running.
- Per-job timeout (``job_timeout_sec``, default 1800 s — the
  30-minute wall budget from ``analysis.
  TRANSCRIBE_TIMEOUT_MAX_SEC`` / ``stt.py``): a handler that
  runs longer is stopped from the queue's point of view and the
  job fails honestly ("Job timed out after … seconds"). The
  timed-out handler thread itself cannot be killed from Python,
  so it is left as an orphaned daemon thread (the same limit as
  ``stt.py``'s bounded decode) — and a timed-out job is NEVER
  retried, because retrying while the first attempt may still be
  running could run the same heavy job twice.
- Bounded retry (at most 1 retry, ``MAX_RETRIES``): when a job
  fails with a TRANSIENT error (timeout inside the pipeline,
  connection / network failure, rate limit, 502/503/504) the
  worker re-queues it once, at the back of the FIFO. Validation
  errors ("No clips selected", "Project not found", plan / limit /
  storage refusals, …) and unknown errors are never retried —
  retrying them would just fail the same way again. A retry is
  only possible because the usage settle is idempotent per
  reserve (``usage_limits.settle_job``): the failed attempt
  already released its reserve, so a retried job that then
  succeeds is not charged twice — it is not re-charged at all.
  That under-charge on a retried job is the honest price of the
  retry; usage limits themselves are untouched by this module.
- A running job heartbeats every HEARTBEAT_INTERVAL_SEC (30 s)
  into jobs.heartbeat_at. On startup, recover_stale_jobs()
  requeues 'running' jobs whose heartbeat is older than
  RECOVERY_STALE_SEC (300 s = 5 minutes = 10 missed heartbeats),
  with attempts PRESERVED — a job that dies twice fails at the
  cap (MAX_ATTEMPTS = 2) instead of looping forever. 5 minutes
  was chosen over 2x the heartbeat interval (60 s) deliberately:
  a 60 s threshold could requeue a live job whose heartbeat RPC
  was briefly slow; 300 s needs 10 consecutive missed
  heartbeats, so a live job is never requeued by mistake.
- Graceful shutdown (begin_shutdown(), wired to FastAPI's
  shutdown event in main.py): stop claiming new jobs, let the
  running ones finish inside a grace window (default 30 s), then
  release whatever is still running back to 'queued' with its
  heartbeat cleared — never stuck 'running' forever.

``enqueue()`` starts the worker threads on first use. ``queue_status()``
is what GET /api/admin/queue reports. ``jobs.status`` is the
QUEUE-STEP lifecycle (queued / running / done / failed): "done"
means the worker finished this step — the user-facing pipeline
state (queued / validating / done / failed, stage, percent)
lives in jobs.progress and in progress.py's JOBS record. An
upload-validation job, for example, finishes its step ("done"
in the queue) while its progress record rests at stage
``validating`` awaiting Phase 3 — that is not a contradiction,
it is two different states on purpose.
"""
import json
import logging
import os
import queue as queue_mod
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import durable_store as _durable_store_default

logger = logging.getLogger(__name__)

# The store backend. Module attribute (not a bare import) so tests
# can swap in a stub with the same function surface.
_store = _durable_store_default

# --- Worker settings (admin, persisted) ------------------------------------
# SHORTSAGE_QUEUE_DATA_DIR (tests only) redirects the settings file
# to an isolated temp dir — the None-aware form, same as render.py /
# progress.py. SHORTSAGE_ADMIN_SETTINGS_FILE wins when set (the
# shared admin_settings.json override the other settings modules
# use). Without either, production uses backend/data.
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_QUEUE_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)
_WORKER_SECTION = "worker"

# Default 1: heavy jobs (transcription + rendering are CPU-heavy —
# see docs/ARCHITECTURE.md section G) run one at a time unless the
# admin raises this. Previously this was the hardcoded constant
# MAX_CONCURRENT_JOBS = 2; the benchmark cost/quality run needs the
# limit to be a setting, and 1 is the safe default on this host.
DEFAULT_MAX_HEAVY_JOBS = 1
MAX_HEAVY_JOBS_MIN = 1
MAX_HEAVY_JOBS_MAX = 8
# Legacy alias — the old hardcoded worker count. Kept so existing
# imports keep working; the live value is get_settings().
MAX_CONCURRENT_JOBS = DEFAULT_MAX_HEAVY_JOBS

# Per-job wall budget: the 30-minute ceiling from analysis.py
# (TRANSCRIBE_TIMEOUT_MAX_SEC) — the reference point the benchmark
# task names, not a new number. A whole heavy job (upload check,
# analyze, render) gets the same budget a transcription gets.
DEFAULT_JOB_TIMEOUT_SEC = 1800.0
JOB_TIMEOUT_MIN_SEC = 1.0
JOB_TIMEOUT_MAX_SEC = 7200.0

# At most one retry per job, transient failures only (see below).
MAX_RETRIES = 1
# Total attempts incl. the first: a job that fails twice (or dies
# twice, via startup recovery) fails for good. Mirrors
# durable_store.MAX_ATTEMPTS — keep the two in sync.
MAX_ATTEMPTS = 2

# Heartbeat + recovery + shutdown knobs (documented in the module
# docstring; the values live in durable_store so the store and the
# queue can never disagree).
HEARTBEAT_INTERVAL_SEC = _durable_store_default.HEARTBEAT_INTERVAL_SEC
RECOVERY_STALE_SEC = _durable_store_default.RECOVERY_STALE_SEC
# Grace window for a clean shutdown: running jobs may finish
# inside this long; anything still running after it is released
# back to 'queued' (never stuck 'running').
SHUTDOWN_GRACE_SEC = 30.0
# Idle poll interval of a DB worker with nothing to claim.
_CLAIM_POLL_SEC = 0.5

DEFAULT_SETTINGS = {
    "max_heavy_jobs": DEFAULT_MAX_HEAVY_JOBS,
    "job_timeout_sec": DEFAULT_JOB_TIMEOUT_SEC,
}

_SETTINGS_LOCK = threading.Lock()

# How many daemon worker threads exist at all. The gate below, not
# the thread count, enforces max_heavy_jobs — so the pool can stay
# fixed at the setting's maximum and an admin change applies
# immediately without spawning or killing threads.
_WORKER_POOL_SIZE = MAX_HEAVY_JOBS_MAX


def _load_settings_all() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_settings_all(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, SETTINGS_PATH)


def get_settings() -> dict:
    """The worker admin settings (max_heavy_jobs, job_timeout_sec).
    Stored values merged over the defaults; a corrupt / out-of-range
    stored value falls back to its default instead of breaking the
    queue."""
    with _SETTINGS_LOCK:
        section = _load_settings_all().get(_WORKER_SECTION) or {}
    settings = dict(DEFAULT_SETTINGS)
    try:
        value = int(section.get("max_heavy_jobs", DEFAULT_MAX_HEAVY_JOBS))
    except (TypeError, ValueError):
        value = DEFAULT_MAX_HEAVY_JOBS
    settings["max_heavy_jobs"] = max(
        MAX_HEAVY_JOBS_MIN, min(MAX_HEAVY_JOBS_MAX, value))
    try:
        timeout = float(section.get("job_timeout_sec", DEFAULT_JOB_TIMEOUT_SEC))
    except (TypeError, ValueError):
        timeout = DEFAULT_JOB_TIMEOUT_SEC
    settings["job_timeout_sec"] = max(
        JOB_TIMEOUT_MIN_SEC, min(JOB_TIMEOUT_MAX_SEC, timeout))
    return settings


def set_settings(patch: dict) -> dict:
    """Validate and store worker settings. max_heavy_jobs 1-8,
    job_timeout_sec 1-7200 seconds. Raises ValueError on anything
    invalid. Returns the stored settings. The gate reads the
    settings live, so a change applies to the next job start —
    no restart, and a job already running is never interrupted."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Provide at least one setting to change.")
    unknown = sorted(set(patch) - set(DEFAULT_SETTINGS))
    if unknown:
        raise ValueError(f"Unknown worker setting(s): {', '.join(unknown)}.")
    merged = get_settings()
    for key, value in patch.items():
        if key == "max_heavy_jobs":
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise ValueError("max_heavy_jobs must be a whole number.") from None
            if number < MAX_HEAVY_JOBS_MIN or number > MAX_HEAVY_JOBS_MAX:
                raise ValueError(
                    f"max_heavy_jobs must be between {MAX_HEAVY_JOBS_MIN} "
                    f"and {MAX_HEAVY_JOBS_MAX}.")
            merged[key] = number
        elif key == "job_timeout_sec":
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError("job_timeout_sec must be a number.") from None
            if number < JOB_TIMEOUT_MIN_SEC or number > JOB_TIMEOUT_MAX_SEC:
                raise ValueError(
                    f"job_timeout_sec must be between {JOB_TIMEOUT_MIN_SEC:g} "
                    f"and {JOB_TIMEOUT_MAX_SEC:g} seconds.")
            merged[key] = number
    with _SETTINGS_LOCK:
        data = _load_settings_all()
        data[_WORKER_SECTION] = merged
        _save_settings_all(data)
    return dict(merged)


# --- Durable-backend selection ----------------------------------------------
# Decided once per process (first enqueue / first status read) and
# cached: "postgres" when the store is fully usable, "in-memory"
# otherwise. A test that swaps _store must call refresh_backend().
# FIX (parent, 2026-11-27): the in-memory decision is RETRIED every 60 s.
# The original code cached the first decision forever, so one transient
# probe failure at startup (egress-proxy glitch) locked the process
# into in-memory mode for its whole life even though the store was
# fine — the health endpoint then reported in-memory while the
# publish store happily used Postgres. Once postgres, the decision
# stays postgres (falling back mid-run would silently split state).
_BACKEND: str | None = None
_BACKEND_LOCK = threading.Lock()
_BACKEND_REASON = ""
_BACKEND_DECIDED_AT = 0.0
_BACKEND_RETRY_SEC = 60.0
# Set once per process when late recovery (below) has been scheduled.
_RECOVERY_SCHEDULED = False


def _decide_backend() -> tuple[str, str]:
    """Probe the store once and decide. Returns (backend, reason).
    "postgres" only when durable_store.enabled() is True (configured
    + tables + RPCs). Anything else is in-memory, with the reason
    logged by the caller — never silent."""
    try:
        if _store.configured():
            if _store.enabled():
                return "postgres", "durable store usable (tables + RPCs present)"
            return "in-memory", ("durable store configured but not usable "
                                 "(tables/RPCs missing — DDL not run yet?)")
        return "in-memory", "durable store not configured (no Supabase URL/key)"
    except Exception as e:  # noqa: BLE001 - probe failure is in-memory, logged loudly
        return "in-memory", f"durable store probe failed: {e}"


def _db_mode() -> bool:
    """True when this process runs the queue on Postgres."""
    global _BACKEND, _BACKEND_REASON, _BACKEND_DECIDED_AT, _RECOVERY_SCHEDULED
    flipped = False
    with _BACKEND_LOCK:
        now = time.monotonic()
        if _BACKEND is None or (_BACKEND == "in-memory"
                                and now - _BACKEND_DECIDED_AT >= _BACKEND_RETRY_SEC):
            was = _BACKEND
            _BACKEND, _BACKEND_REASON = _decide_backend()
            _BACKEND_DECIDED_AT = now
            if _BACKEND == "postgres":
                logger.info("durable queue: using postgres backend (%s)", _BACKEND_REASON)
                # FIX (test agent, 2026-11-27): startup recovery runs once at
                # boot (main.py) and NO-OPs when this probe first says
                # in-memory — and the probe fails transiently on most boots
                # on this VM. Without this, a stale 'running' job would sit
                # forever after the 60 s retry flips us to postgres. So a
                # flip in-memory -> postgres schedules one late recovery run.
                if was == "in-memory" and not _RECOVERY_SCHEDULED:
                    _RECOVERY_SCHEDULED = True
                    flipped = True
            else:
                logger.warning("durable queue: using in-memory backend — %s. "
                               "Jobs will NOT survive a restart.", _BACKEND_REASON)
    if flipped:
        # Outside the lock (recover_stale_jobs re-enters _db_mode()).
        threading.Thread(target=_run_delayed_recovery, daemon=True,
                         name="shortsage-recovery-retry").start()
    return _BACKEND == "postgres"


def _run_delayed_recovery() -> None:
    """One late startup-recovery run after an in-memory -> postgres flip.
    Idempotent with the boot-time run (a second run finds nothing stale).
    FIX (parent, 2026-11-27): recovery requeues the stale jobs but no
    worker existed to drain them — workers start lazily on first
    enqueue only, and a flipped backend with no later enqueue strands
    every recovered job forever (verified live: a kill-9'd analyse job
    sat 'queued' for minutes with pending:1, active:0, and zero
    claim_job calls). Start the postgres workers here, after recovery.
    FIX 2 (parent, 2026-11-27): the boot-time hydration ALSO no-ops
    on a failed probe — load_projects_from_db() sets _LOADED_FROM_DB
    = True when the store is unusable, so the lazy _ensure_loaded()
    never retries after the flip. The restarted backend then runs
    with an empty PROJECTS cache and a resumed analyse fails with
    'Project not found for this analysis' even though the row IS in
    the database (verified live). So re-hydrate both caches here,
    after the flip (lazy imports, same pattern as begin_shutdown)."""
    try:
        result = recover_stale_jobs()
        logger.warning("durable queue: late startup recovery after backend flip: %s",
                       result)
        ensure_workers()
        try:
            from . import projects as projects_mod
            from . import progress as progress_mod
            n_projects = projects_mod.load_projects_from_db()
            n_jobs = progress_mod.load_jobs_from_db()
            logger.warning("durable queue: hydrated after backend flip: "
                           "%s project(s), %s job(s)", n_projects, n_jobs)
        except Exception as e:  # noqa: BLE001 - hydration failure must stay visible
            logger.error("durable queue: hydration after backend flip failed: %s", e)
    except Exception as e:  # noqa: BLE001 - recovery failure must stay visible
        logger.error("durable queue: late startup recovery failed: %s", e)


def refresh_backend() -> str:
    """Re-probe the store and return the backend in use (tests call
    this after swapping _store or setting env)."""
    global _BACKEND, _BACKEND_REASON, _BACKEND_DECIDED_AT
    with _BACKEND_LOCK:
        _BACKEND = None
        _BACKEND_REASON = ""
        _BACKEND_DECIDED_AT = 0.0
    _db_mode()
    return _BACKEND or "in-memory"


def backend_name() -> str:
    _db_mode()
    return _BACKEND or "in-memory"


def backend_reason() -> str:
    _db_mode()
    return _BACKEND_REASON


# --- Queue state --------------------------------------------------------------

_queue: queue_mod.Queue[str] = queue_mod.Queue()
_active: set[str] = set()
_waiting: set[str] = set()  # dequeued, waiting for a heavy-job slot
_lock = threading.Lock()
_started = False
# FIX (parent, 2026-11-27): workers were pinned to the backend mode in
# force at first start. A backend that boots in-memory (transient probe
# failure, near-universal on this VM) and flips to postgres later would
# strand every recovered/queued DB job: the in-memory workers block on
# an empty local queue while no _worker_db thread exists, and the
# _started flag made _ensure_started() a no-op after the flip. Track
# started modes per backend so a flip starts the matching workers too;
# the old set blocks harmlessly on its empty queue and both sets share
# the one slot gate, so concurrency stays bounded.
_started_modes: set[str] = set()
_stopping = False
_handler: Callable[[str], None] | None = None

# The concurrency gate: _slots_in_use heavy jobs are running right
# now; a worker blocks on _gate until _slots_in_use < max_heavy_jobs.
_gate = threading.Condition(threading.Lock())
_slots_in_use = 0

# Retries already used per job id (reset on success / final failure).
# In postgres mode this is a mirror of jobs.attempts (the RPC
# increments attempts on claim); the in-process counter is what the
# retry decision reads, so both modes share one rule.
_attempts: dict[str, int] = {}
_attempts_lock = threading.Lock()

# Heartbeat stop events per running job id (postgres mode).
_heartbeat_stop: dict[str, threading.Event] = {}

# A transient failure is retried once; a validation failure never
# is. Transient is checked first so "rate limit" (which contains
# "limit") still counts as transient.
_TRANSIENT_MARKERS = (
    "timed out", "timeout", "connection", "network", "temporarily",
    "try again", "rate limit", "reset by peer", "broken pipe",
    "overloaded", "unavailable", "503", "502", "504",
)
_VALIDATION_MARKERS = (
    "not found", "no clips selected", "no stored video",
    "longer than", "not ready", "analyse the video first",
    "analyse first", "plan", "limit", "storage full", "quota",
    "invalid", "unknown", "not connected", "not set up",
    "permission", "forbidden",
)


def _is_transient_error(message: str) -> bool:
    """True only for failures worth one retry. Validation errors
    and anything unrecognised fail honestly with no retry."""
    low = (message or "").lower()
    if any(marker in low for marker in _TRANSIENT_MARKERS):
        return True
    if any(marker in low for marker in _VALIDATION_MARKERS):
        return False
    return False


def register_handler(handler: Callable[[str], None]) -> None:
    """The pipeline step a worker thread runs for each job id."""
    global _handler
    _handler = handler


def _progress_job(job_id: str) -> dict | None:
    """The job's live progress record, or None (a job id with no
    progress record — e.g. a test driving the queue directly).
    Never raises; the queue must keep working when progress is
    unavailable."""
    try:
        from . import progress as progress_mod

        job = progress_mod.JOBS.get(job_id)
        return dict(job) if job is not None else None
    except Exception:  # noqa: BLE001 — queue state must never break on progress
        return None


def _progress_snapshot(job_id: str) -> dict:
    """The progress JSONB payload for complete_job(): the
    user-facing state (status / stage / percent / message /
    error) of the progress record, or a minimal dict when there
    is no record."""
    job = _progress_job(job_id)
    if job is None:
        return {"status": "queued", "stage": "queued", "percent": 0.0,
                "message": "Waiting in the queue…", "error": None}
    return {
        "status": job.get("status"),
        "stage": job.get("stage"),
        "stage_fraction": job.get("stage_fraction"),
        "percent": job.get("percent"),
        "message": job.get("message"),
        "current_clip": job.get("current_clip"),
        "total_clips": job.get("total_clips"),
        "error": job.get("error"),
    }


def _fail_job(job_id: str, message: str) -> None:
    """Mark a job failed in the progress store with the real reason.
    No-op when the job has no progress record or is already in a
    terminal state (its original error is kept). Never raises."""
    try:
        from . import progress as progress_mod

        job = progress_mod.JOBS.get(job_id)
        if job is None or job.get("status") in progress_mod.TERMINAL:
            return
        stage = job.get("stage") or "queued"
        if stage not in progress_mod._STAGE_INDEX:
            stage = "queued"
        progress_mod.report_progress(job_id, stage, error=message)
    except Exception:  # noqa: BLE001 — failing the record must never break the worker
        pass


def _requeue_progress_job(job_id: str) -> None:
    """Reset a failed progress job back to queued for a retry.
    No-op when there is no such job or it is not failed. Never
    raises."""
    try:
        from . import progress as progress_mod

        progress_mod.requeue_job(job_id)
    except Exception:  # noqa: BLE001 — a retry must never die on the reset
        pass


def _handle_retry(job_id: str, message: str) -> bool:
    """Re-queue a transiently failed job once (back of the FIFO),
    or return False when it must fail for good. The progress
    record is reset to queued first so the retry can run and
    report again. In postgres mode the row is released back to
    'queued' (attempts preserved — the next claim is attempt 2);
    in-memory mode puts the id back on the local queue."""
    if not _is_transient_error(message):
        with _attempts_lock:
            _attempts.pop(job_id, None)
        return False
    with _attempts_lock:
        used = _attempts.get(job_id, 0)
        if used >= MAX_RETRIES:
            _attempts.pop(job_id, None)
            return False
        _attempts[job_id] = used + 1
    _requeue_progress_job(job_id)
    if _db_mode():
        # Fail loudly on a store error: a retry that cannot be
        # requeued must not be reported as queued.
        _store.release_job(job_id, _progress_snapshot(job_id))
    else:
        _queue.put(job_id)
    return True


def _heartbeat_loop(job_id: str, stop: threading.Event) -> None:
    """Refresh jobs.heartbeat_at every HEARTBEAT_INTERVAL_SEC until
    told to stop. A failed heartbeat is logged, never raised — a
    blip must not kill a running job; recovery only requeues a job
    whose heartbeat has been stale for RECOVERY_STALE_SEC."""
    while not stop.wait(HEARTBEAT_INTERVAL_SEC):
        try:
            alive = _store.heartbeat_job(job_id)
        except Exception as e:  # noqa: BLE001 - heartbeat must never break the job
            logger.warning("durable queue: heartbeat for job %s failed: %s", job_id, e)
            continue
        if not alive:
            logger.warning("durable queue: heartbeat for job %s answered "
                           "not-running — job was requeued/completed elsewhere", job_id)
            return


def _run_bounded(job_id: str) -> str:
    """Run the handler for one job, bounded by job_timeout_sec.
    Returns "ok" / "failed" / "timeout" / "retried" / "no_handler".
    The handler runs on its own daemon thread so join(timeout) can
    bound it: on timeout the job fails honestly with a clear reason
    and is NEVER retried (the orphaned thread may still be running
    — retrying could run the same heavy job twice). In postgres
    mode a heartbeat thread asserts the claim while the handler
    runs, so startup recovery can never mistake this live job for
    a dead one."""
    handler = _handler
    if handler is None:
        return "no_handler"
    timeout = float(get_settings().get("job_timeout_sec") or DEFAULT_JOB_TIMEOUT_SEC)
    outcome: dict = {}

    def _target() -> None:
        try:
            handler(job_id)
            outcome["kind"] = "ok"
        except Exception as e:  # noqa: BLE001 — classified + retried / failed below
            outcome["kind"] = "error"
            outcome["error"] = e

    stop_heartbeat: threading.Event | None = None
    heartbeat_thread: threading.Thread | None = None
    if _db_mode():
        stop_heartbeat = threading.Event()
        _heartbeat_stop[job_id] = stop_heartbeat
        heartbeat_thread = threading.Thread(
            target=_heartbeat_loop, args=(job_id, stop_heartbeat),
            daemon=True, name="shortsage-job-heartbeat")
        heartbeat_thread.start()
    try:
        thread = threading.Thread(target=_target, daemon=True, name="shortsage-job-runner")
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            # Timed out: the handler thread is orphaned (daemonised, so
            # it can never block shutdown — the same limit as stt.py's
            # bounded decode) and the job fails honestly, no retry.
            with _attempts_lock:
                _attempts.pop(job_id, None)
            _fail_job(
                job_id,
                f"Job timed out after {timeout:g} seconds — the job was stopped "
                "so it could not hold a worker slot forever. Please retry.")
            return "timeout"
        if outcome.get("kind") == "error":
            message = str(outcome.get("error") or "Processing failed.")
            if _handle_retry(job_id, message):
                return "retried"
            _fail_job(job_id, message)
            return "failed"
        # The handler returned normally — but it may have failed the job
        # itself via progress.report_progress(error=...).
        job = _progress_job(job_id)
        if job is not None and job.get("status") == "failed":
            if _handle_retry(job_id, str(job.get("error") or "")):
                return "retried"
            with _attempts_lock:
                _attempts.pop(job_id, None)
            return "failed"
        with _attempts_lock:
            _attempts.pop(job_id, None)
        return "ok"
    finally:
        if stop_heartbeat is not None:
            stop_heartbeat.set()
            _heartbeat_stop.pop(job_id, None)


def _finish_db_job(job_id: str, outcome: str) -> None:
    """Close out a claimed jobs row after the handler ran. The
    progress record already holds the user-facing state (and its
    side effects — usage settle, notifications); this only moves
    the QUEUE-STEP status: done = the worker finished this step
    (even when the progress record rests at stage ``validating``
    awaiting Phase 3), failed = it failed honestly. A retried job
    was already released back to 'queued' by _handle_retry, so
    there is nothing to close. Fail loudly on a store error: a
    finished job whose row cannot be closed must be visible, not
    silently left 'running' (recovery would requeue and re-run it)."""
    if outcome == "retried":
        return
    if outcome == "no_handler":
        _fail_job(job_id, "No worker handler registered — the job could not run.")
        _store.complete_job(job_id, "failed", _progress_snapshot(job_id))
        return
    # ok / failed / timeout all land here: the progress record
    # decides the queue-step status.
    job = _progress_job(job_id)
    status = "failed" if (outcome in ("failed", "timeout")
                          or (job is not None and job.get("status") == "failed")) else "done"
    _store.complete_job(job_id, status, _progress_snapshot(job_id))


def _wait_for_slot(job_id: str) -> bool:
    """Block until a heavy-job slot is free (max_heavy_jobs), then
    take it. Returns False when shutdown was requested while
    waiting. The job sits in _waiting meanwhile, so queue_status()
    still shows it as pending — never as active."""
    global _slots_in_use
    with _lock:
        _waiting.add(job_id)
    try:
        with _gate:
            while True:
                if _stopping:
                    return False
                if _slots_in_use < int(get_settings().get("max_heavy_jobs") or DEFAULT_MAX_HEAVY_JOBS):
                    _slots_in_use += 1
                    return True
                _gate.wait(timeout=0.5)
    finally:
        with _lock:
            _waiting.discard(job_id)


def _release_slot(job_id: str) -> None:
    global _slots_in_use
    with _gate:
        _slots_in_use = max(0, _slots_in_use - 1)
        _gate.notify_all()
    with _lock:
        _active.discard(job_id)


def _worker() -> None:
    """In-memory worker: block on the local queue, run one job at a
    time per slot. Exits when shutdown is requested."""
    while not _stopping:
        try:
            job_id = _queue.get(timeout=0.5)
        except queue_mod.Empty:
            continue
        if not _wait_for_slot(job_id):
            # Shutting down: put it back so the progress record can
            # be released honestly by begin_shutdown, then exit.
            _queue.put(job_id)
            _queue.task_done()
            return
        with _lock:
            _active.add(job_id)
        try:
            _run_bounded(job_id)
        finally:
            _release_slot(job_id)
            _queue.task_done()


def _worker_db() -> None:
    """Postgres worker: wait for a slot, claim one job via the RPC,
    run it, close out its row. Exits when shutdown is requested.
    A claim that finds nothing queued releases its slot and polls
    again after _CLAIM_POLL_SEC (no busy spin, no long sleep — a
    fresh enqueue is picked up within ~0.5 s)."""
    while not _stopping:
        if not _wait_for_slot("__db_claim__"):
            return
        claimed: list[dict] = []
        try:
            claimed = _store.claim_job()
        except Exception as e:  # noqa: BLE001 - a failed claim must not kill the worker
            logger.error("durable queue: claim_job failed: %s", e)
            _release_slot("__db_claim__")
            time.sleep(_CLAIM_POLL_SEC)
            continue
        if not claimed:
            _release_slot("__db_claim__")
            time.sleep(_CLAIM_POLL_SEC)
            continue
        job_id = str(claimed[0]["id"])
        # Hydrate the claimed row into the local progress store
        # BEFORE running the handler: the job may have been created
        # by ANOTHER instance (this process never saw it). Without
        # a record here the handler returns early (no record -> no
        # work) and the row is closed 'done' with zero work
        # performed (verified live 2026-11-29: :8001 stole the
        # suite's upload job, closed it done in <2s, the project
        # never left 'created'). Best-effort: a failed hydrate
        # must never kill the worker.
        try:
            from . import progress as progress_mod

            progress_mod.hydrate_job_from_db(job_id)
        except Exception as e:  # noqa: BLE001 - hydrate must never break the claim
            logger.warning("durable queue: hydrating claimed job %s failed: %s", job_id, e)
        with _lock:
            _active.add(job_id)
        try:
            outcome = _run_bounded(job_id)
            # If shutdown released this job while it was running,
            # the release wins: do NOT close it out afterwards (a
            # late "done" would overwrite the requeue). The job is
            # re-run from scratch on the next boot; in production
            # the process exits right after shutdown, so the
            # orphaned handler thread dies with it.
            if not _stopping:
                try:
                    _finish_db_job(job_id, outcome)
                except Exception as e:  # noqa: BLE001 - a failed close-out is logged loudly
                    logger.error("durable queue: closing out job %s (%s) failed: %s — "
                                 "the row stays 'running' and startup recovery will "
                                 "requeue it", job_id, outcome, e)
        finally:
            _release_slot(job_id)


def _ensure_started() -> None:
    """Start worker threads for the CURRENT backend mode, once per
    mode. The old once-per-process flag pinned workers to whichever
    mode was in force at first start, stranding DB jobs after a late
    in-memory -> postgres flip (see _started_modes). Both sets share
    the one slot gate; the stale set blocks on its empty queue."""
    global _started
    mode = "postgres" if _db_mode() else "in-memory"
    with _lock:
        if mode in _started_modes:
            return
        _started_modes.add(mode)
        _started = True
    target = _worker_db if mode == "postgres" else _worker
    for _ in range(_WORKER_POOL_SIZE):
        thread = threading.Thread(target=target, daemon=True, name="shortsage-queue-worker")
        thread.start()


def ensure_workers() -> None:
    """Public starter (mirrors publish_jobs.ensure_workers): make sure
    a worker set exists for the current backend mode. Safe to call at
    startup (after hydration) and after a late backend flip."""
    _ensure_started()


def _reset_for_tests() -> None:
    """Test-only: stop workers logically and clear all in-process
    queue state + the cached backend decision, so a test can swap
    _store / settings and start clean. Does NOT touch the
    database. The worker threads are daemons; a stopped test's
    threads exit on their own once _stopping is set (they poll
    every 0.5 s)."""
    global _started, _stopping, _slots_in_use
    _stopping = True
    time.sleep(0.6)
    with _lock:
        _started = False
        _started_modes.clear()
        _stopping = False
        _slots_in_use = 0
        _active.clear()
        _waiting.clear()
        while not _queue.empty():
            try:
                _queue.get_nowait()
                _queue.task_done()
            except queue_mod.Empty:
                break
    with _attempts_lock:
        _attempts.clear()
    with _BACKEND_LOCK:
        global _BACKEND, _BACKEND_REASON
        _BACKEND = None
        _BACKEND_REASON = ""


def enqueue(job_id: str, kind: str | None = None, project_id: str | None = None,
            owner_email: str | None = None, payload: dict | None = None) -> dict:
    """Put a job at the back of the queue and start the workers if
    they are not running yet. Returns the job's queue position.
    The queue itself is unbounded: enqueueing never fails because
    the workers are busy — extra jobs wait (see queue_status).

    Postgres mode: the jobs row is created here when it does not
    already exist (callers normally create it first via
    progress.create_job, which inserts the row; a direct enqueue
    of a bare id inserts a minimal row). The row's idempotency_key
    is the job id, so a double-enqueue returns the existing row
    instead of a duplicate job. Raises DurableStoreError when the
    configured store fails (fail loudly, never silent loss) and
    RuntimeError when the queue is shutting down."""
    if _stopping:
        raise RuntimeError("Queue is shutting down — job not enqueued.")
    _ensure_started()
    if _db_mode():
        existing = None
        try:
            existing = _store.get_job(job_id)
        except Exception as e:  # noqa: BLE001 - a failed read fails the enqueue loudly
            raise _durable_store_default.DurableStoreError(
                f"enqueue {job_id}: could not check the jobs table: {e}") from e
        if existing is None:
            row = {
                "id": job_id,
                "project_id": project_id,
                "owner_email": (owner_email or "").strip().lower() or None,
                "kind": kind or "upload",
                "status": "queued",
                "payload": payload or {},
                "progress": {"status": "queued", "stage": "queued",
                             "percent": 0.0, "message": "Waiting in the queue…",
                             "error": None},
                "attempts": 0,
                "idempotency_key": job_id,
            }
            _store.insert_job(row)
        pending = _db_pending_ids()
        position = pending.index(job_id) + 1 if job_id in pending else len(pending) + 1
        return {"job_id": job_id, "position": position, "status": "queued"}
    _queue.put(job_id)
    return {"job_id": job_id, "position": _queue.qsize(), "status": "queued"}


def _db_pending_ids() -> list[str]:
    """Queued job ids in FIFO order (postgres mode). Never raises —
    a failed read returns [] and logs, so a status read never
    breaks a request path."""
    try:
        return [str(r["id"]) for r in _store.list_jobs(status="queued", limit=1000)]
    except Exception as e:  # noqa: BLE001
        logger.warning("durable queue: listing queued jobs failed: %s", e)
        return []


def _db_active_ids() -> list[str]:
    """Running job ids (postgres mode). Never raises (see above)."""
    try:
        return [str(r["id"]) for r in _store.list_jobs(status="running", limit=1000)]
    except Exception as e:  # noqa: BLE001
        logger.warning("durable queue: listing running jobs failed: %s", e)
        return []


def queue_positions() -> dict:
    """Cheap live position map for the job-progress snapshot: job_id ->
    position (0 = running right now, N >= 2 = Nth in line). Same
    pending/active ordering as queue_status(), but without re-reading
    the settings file — progress._public() calls this on every poll,
    so it must stay a pure in-memory read in in-memory mode (in
    postgres mode it is one SELECT per call)."""
    if _db_mode():
        active = set(_db_active_ids())
        pending = _db_pending_ids()
        positions = {job_id: 0 for job_id in active}
        for idx, job_id in enumerate(pending):
            positions[job_id] = len(active) + idx + 1
        return positions
    with _lock:
        pending = list(_queue.queue) + sorted(_waiting)
        active = set(_active)
    positions = {job_id: 0 for job_id in active}
    for idx, job_id in enumerate(pending):
        positions[job_id] = len(active) + idx + 1
    return positions


def queue_status() -> dict:
    """Live queue state — pending ids in order, active ids, capacity
    and the worker settings. Pending includes jobs dequeued but
    still waiting for a heavy-job slot (in-memory mode) or claimed
    by no worker yet (postgres mode). ``backend`` names the store
    actually in use — "postgres" or "in-memory (...reason...)"."""
    if _db_mode():
        pending = _db_pending_ids()
        active = sorted(_db_active_ids())
        backend = "postgres"
    else:
        with _lock:
            pending = list(_queue.queue) + sorted(_waiting)
            active = sorted(_active)
        backend = f"in-memory ({backend_reason()})"
    settings = get_settings()
    return {
        "backend": backend,
        "max_heavy_jobs": settings["max_heavy_jobs"],
        "max_concurrent_jobs": settings["max_heavy_jobs"],
        "job_timeout_sec": settings["job_timeout_sec"],
        "max_retries": MAX_RETRIES,
        "pending_count": len(pending),
        "active_count": len(active),
        "pending_job_ids": pending,
        "active_job_ids": active,
    }


def queue_depth() -> dict:
    """Cheap queue-depth block for /api/health: backend + pending /
    active counts. Never raises — a failed read reports unknown
    counts rather than breaking health."""
    try:
        status = queue_status()
        return {"backend": status["backend"], "pending": status["pending_count"],
                "active": status["active_count"]}
    except Exception as e:  # noqa: BLE001 - health must never break on the queue
        logger.warning("durable queue: queue_depth failed: %s", e)
        return {"backend": "unknown", "pending": None, "active": None}


# --- startup recovery + graceful shutdown -------------------------------------

def recover_stale_jobs() -> dict:
    """Startup recovery (run once at boot, BEFORE any worker starts
    claiming — main.py calls this at startup): requeue jobs stuck
    in 'running' whose heartbeat is stale, fail the ones at the
    attempt cap. Attempts are preserved, never reset. No-op (with
    a warning) when the durable store is not in use; raises
    DurableStoreError when the configured store fails, so a boot
    that could not run recovery is visible instead of silently
    claiming the queue is clean. Returns the store's
    {"recovered", "failed", "stale_seconds"} counts."""
    if not _db_mode():
        logger.warning("durable queue: startup recovery skipped — %s", backend_reason())
        return {"recovered": 0, "failed": 0, "stale_seconds": RECOVERY_STALE_SEC}
    result = _store.recover_stale_jobs(stale_seconds=RECOVERY_STALE_SEC,
                                       max_attempts=MAX_ATTEMPTS)
    if result.get("recovered") or result.get("failed"):
        logger.warning("durable queue: startup recovery requeued %s stale job(s), "
                       "failed %s (attempt cap)", result.get("recovered"),
                       result.get("failed"))
    return result


def begin_shutdown(grace_sec: float = SHUTDOWN_GRACE_SEC) -> dict:
    """Graceful shutdown: stop claiming new jobs, let the running
    ones finish inside ``grace_sec`` (default 30 s), then release
    whatever is still running back to 'queued' with its heartbeat
    cleared — never stuck 'running' forever. In postgres mode the
    release is a store update (attempts preserved, so the next
    claim is a fresh attempt); in-memory mode resets the progress
    record to queued (the local queue itself is lost on restart
    anyway — the known in-memory limitation). Returns
    {"finished": n, "released": [job_ids], "grace_sec": s}."""
    global _stopping
    _stopping = True
    # Wake any worker blocked in _wait_for_slot / claim poll.
    with _gate:
        _gate.notify_all()
    with _lock:
        running_at_start = len(_active)
    deadline = time.monotonic() + max(0.0, grace_sec)
    while time.monotonic() < deadline:
        with _lock:
            if not _active:
                break
        time.sleep(0.2)
    with _lock:
        still_running = sorted(_active)
        _active.clear()
    released: list[str] = []
    finished = max(0, running_at_start - len(still_running))
    for job_id in still_running:
        stop = _heartbeat_stop.pop(job_id, None)
        if stop is not None:
            stop.set()
        try:
            if _db_mode():
                _store.release_job(job_id, _progress_snapshot(job_id))
            try:
                from . import progress as progress_mod

                if hasattr(progress_mod, "reset_job_to_queued"):
                    progress_mod.reset_job_to_queued(job_id)
            except Exception:  # noqa: BLE001 - progress reset must never break shutdown
                pass
            released.append(job_id)
        except Exception as e:  # noqa: BLE001 - a failed release is logged loudly
            logger.error("durable queue: releasing job %s on shutdown failed: %s — "
                         "startup recovery will requeue it", job_id, e)
            released.append(job_id)
    return {"finished": finished, "released": released, "grace_sec": grace_sec}
