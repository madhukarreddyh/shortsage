"""In-memory processing queue for ShortSage (Phase 2).

Redis is not available in this VM, so the queue lives in process
memory — the same honest trade-off as the Phase 1 rate limits (a
restart clears it; Phase 7 moves it to Redis, shared across
instances). The shape is the production one, so the move is a
backend swap, not a redesign:

- FIFO: jobs are processed in the order they were uploaded.
- Max 2 jobs run at once (transcription + rendering are CPU-heavy —
  see docs/ARCHITECTURE.md section G). A third upload waits in the
  queue; its job stays at stage ``queued`` (percent 0) until a slot
  frees up — the user sees "Waiting in the queue…", not a fake
  moving bar.
- The worker threads call the registered handler, which is the real
  Phase 2/3 pipeline step (upload → ffprobe validation today;
  transcription + highlights land in Phase 3). The handler reports
  real stage completions via ``progress.report_progress()`` — the
  percent moves only because real work finished, never on a timer.

``enqueue()`` starts the worker threads on first use. ``queue_status()``
is what GET /api/admin/queue reports.
"""
import queue as queue_mod
import threading
from collections.abc import Callable

MAX_CONCURRENT_JOBS = 2

_queue: queue_mod.Queue[str] = queue_mod.Queue()
_active: set[str] = set()
_lock = threading.Lock()
_started = False
_handler: Callable[[str], None] | None = None


def register_handler(handler: Callable[[str], None]) -> None:
    """The pipeline step a worker thread runs for each job id."""
    global _handler
    _handler = handler


def _worker() -> None:
    while True:
        job_id = _queue.get()
        with _lock:
            _active.add(job_id)
        try:
            handler = _handler
            if handler is not None:
                handler(job_id)
        finally:
            with _lock:
                _active.discard(job_id)
            _queue.task_done()


def _ensure_started() -> None:
    global _started
    with _lock:
        if _started:
            return
        _started = True
    for _ in range(MAX_CONCURRENT_JOBS):
        thread = threading.Thread(target=_worker, daemon=True, name="shortsage-queue-worker")
        thread.start()


def enqueue(job_id: str) -> dict:
    """Put a job at the back of the queue and start the workers if
    they are not running yet. Returns the job's queue position."""
    _ensure_started()
    _queue.put(job_id)
    return {"job_id": job_id, "position": _queue.qsize(), "status": "queued"}


def queue_status() -> dict:
    """Live queue state — pending ids in order, active ids, capacity."""
    with _lock:
        pending = list(_queue.queue)
        active = sorted(_active)
    return {
        "backend": "in-memory (Redis is not available in this VM; Phase 7 moves the queue to Redis)",
        "max_concurrent_jobs": MAX_CONCURRENT_JOBS,
        "pending_count": len(pending),
        "active_count": len(active),
        "pending_job_ids": pending,
        "active_job_ids": active,
    }
