"""Durable queue / job / project store tests (stdlib only — run
with the backend venv).

Run:  backend/.venv/bin/python backend/tests/test_durable_queue.py

Covers the worker-W2 scope of the durable build (2026-11-27):
  * settings validation (max_heavy_jobs 1-8, job_timeout_sec),
  * retry classification (transient once, validation never),
  * stale-heartbeat math + startup recovery (attempts preserved,
    attempt cap fails),
  * enqueue -> claim -> heartbeat -> complete + FIFO order,
  * max_heavy_jobs gate (a waiting job stays queued at 0%),
  * timeout fails honestly, never retried,
  * transient error retried exactly once, validation error never,
  * graceful shutdown releases the running job back to queued,
  * projects + progress survive a "restart" (cache cleared, store
    re-read),
  * live-DB probe against the TEST Supabase project.

The DB-backed behaviour runs against a thread-safe in-process
STUB store with the same function surface as durable_store, so
every check above runs without the DDL. The final section probes
the REAL test project: while W1's DDL has not run there, the
tables/RPCs answer PGRST205/PGRST202 and the section reports
BLOCKED-ON-DDL (never PASS). If the DDL has landed, the same
section runs a live insert -> claim -> heartbeat -> complete ->
delete round-trip and cleans up after itself.

Isolation: temp SHORTSAGE_QUEUE_DATA_DIR / SHORTSAGE_DATA_DIR so
no real settings/jobs files are touched. Live-server wiring
(startup recovery + /api/health queue_depth) is checked by the
separate :8012 smoke run, not here.
"""
import os
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="durable-w2-"))
os.environ["SHORTSAGE_QUEUE_DATA_DIR"] = str(_TMP / "queue")
os.environ["SHORTSAGE_DATA_DIR"] = str(_TMP / "data")
os.environ.setdefault("SHORTSAGE_STORAGE_SWEEP_ENABLED", "0")
os.environ.setdefault("SHORTSAGE_PRO_WAIT_SWEEP_ENABLED", "0")

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app import durable_store as real_store  # noqa: E402
from app import progress as progress_mod  # noqa: E402
from app import projects as projects_mod  # noqa: E402
from app import queue as queue_mod  # noqa: E402

PASS = 0
FAIL = 0
BLOCKED = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {extra}")


def blocked(name, reason):
    global BLOCKED
    BLOCKED += 1
    print(f"  BLOCKED {name} — {reason}")


def wait_until(fn, timeout=15.0, desc="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(0.1)
    print(f"    (timeout waiting for: {desc})")
    return False


# --- stub store (same function surface as durable_store) ----------------------

class StubStore:
    """Thread-safe in-memory stand-in for the Supabase jobs +
    projects tables + claim/heartbeat/complete RPCs."""

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.projects: dict[str, dict] = {}
        self.seq = 0
        self.heartbeat_calls = 0
        self.claim_calls = 0

    # -- availability ------------------------------------------------------
    def configured(self):
        return True

    def enabled(self):
        return True

    def reset_cache(self):
        pass

    def health(self):
        return {"configured": True, "projects": True, "jobs": True,
                "rpc_claim_job": True, "rpc_heartbeat_job": True,
                "rpc_complete_job": True}

    # -- generic -----------------------------------------------------------
    def _now(self):
        return datetime.now(timezone.utc).isoformat()

    # -- projects ----------------------------------------------------------
    def insert_project(self, row):
        with self.lock:
            self.projects[row["id"]] = dict(row)
            return dict(row)

    def get_project(self, row_id):
        with self.lock:
            row = self.projects.get(row_id)
            return dict(row) if row else None

    def list_projects(self, owner_email=None, limit=1000):
        with self.lock:
            rows = sorted(self.projects.values(), key=lambda r: r.get("created_at") or "")
            return [dict(r) for r in rows[:limit]]

    def update_project(self, row_id, patch):
        with self.lock:
            row = self.projects.get(row_id)
            if row is None:
                return None
            row.update(patch)
            row["updated_at"] = self._now()
            return dict(row)

    def delete_project(self, row_id):
        with self.lock:
            return self.projects.pop(row_id, None) is not None

    # -- jobs --------------------------------------------------------------
    def insert_job(self, row):
        with self.lock:
            for existing in self.jobs.values():
                if existing.get("idempotency_key") == row.get("idempotency_key"):
                    return dict(existing)
            self.seq += 1
            stored = dict(row)
            stored.setdefault("attempts", 0)
            stored.setdefault("heartbeat_at", None)
            stored.setdefault("claimed_by", None)
            stored["created_at"] = self._now()
            stored["updated_at"] = self._now()
            stored["_seq"] = self.seq
            self.jobs[row["id"]] = stored
            return dict(stored)

    def get_job(self, row_id):
        with self.lock:
            row = self.jobs.get(row_id)
            return dict(row) if row else None

    def list_jobs(self, status=None, owner_email=None, limit=200, order="created_at.asc"):
        with self.lock:
            rows = list(self.jobs.values())
            if status:
                rows = [r for r in rows if r.get("status") == status]
            if owner_email:
                rows = [r for r in rows if r.get("owner_email") == owner_email]
            rows.sort(key=lambda r: r["_seq"], reverse=(order == "created_at.desc"))
            return [dict(r) for r in rows[:limit]]

    def update_job(self, row_id, patch):
        with self.lock:
            row = self.jobs.get(row_id)
            if row is None:
                return None
            row.update(patch)
            row["updated_at"] = self._now()
            return dict(row)

    def update_job_progress(self, row_id, progress, payload=None):
        patch = {"progress": progress}
        if payload is not None:
            patch["payload"] = payload
        return self.update_job(row_id, patch)

    # -- RPCs ---------------------------------------------------------------
    def claim_job(self, worker=None, kinds=None):
        with self.lock:
            self.claim_calls += 1
            queued = [r for r in sorted(self.jobs.values(), key=lambda r: r["_seq"])
                      if r.get("status") == "queued"
                      and (kinds is None or r.get("kind") in kinds)]
            if not queued:
                return []
            row = queued[0]
            row["status"] = "running"
            row["heartbeat_at"] = self._now()
            row["claimed_by"] = worker or "stub-worker"
            row["attempts"] = int(row.get("attempts") or 0) + 1
            row["updated_at"] = self._now()
            return [dict(row)]

    def heartbeat_job(self, job_id):
        with self.lock:
            self.heartbeat_calls += 1
            row = self.jobs.get(job_id)
            if row is None or row.get("status") != "running":
                return False
            row["heartbeat_at"] = self._now()
            return True

    def complete_job(self, job_id, status, progress=None):
        with self.lock:
            row = self.jobs.get(job_id)
            if row is None:
                return False
            row["status"] = status
            if progress is not None:
                row["progress"] = progress
            row["heartbeat_at"] = None
            row["claimed_by"] = None
            row["updated_at"] = self._now()
            return True

    def release_job(self, job_id, progress=None):
        patch = {"status": "queued", "heartbeat_at": None, "claimed_by": None}
        if progress is not None:
            patch["progress"] = progress
        return self.update_job(job_id, patch)

    def recover_stale_jobs(self, stale_seconds=300, max_attempts=2):
        with self.lock:
            now = datetime.now(timezone.utc)
            recovered = failed = 0
            for row in list(self.jobs.values()):
                if row.get("status") != "running":
                    continue
                if not real_store.is_stale(row.get("heartbeat_at"), row.get("updated_at"),
                                           stale_seconds, now=now):
                    continue
                progress = dict(row.get("progress") or {})
                if int(row.get("attempts") or 0) >= max_attempts:
                    progress["error"] = "Job failed after attempt cap (stale heartbeat)."
                    progress["message"] = "Failed: " + progress["error"]
                    row.update({"status": "failed", "heartbeat_at": None,
                                "claimed_by": None, "progress": progress})
                    failed += 1
                else:
                    progress["message"] = "Waiting in the queue…"
                    row.update({"status": "queued", "heartbeat_at": None,
                                "claimed_by": None, "progress": progress})
                    recovered += 1
            return {"recovered": recovered, "failed": failed, "stale_seconds": stale_seconds}


STUB = StubStore()


def use_stub():
    queue_mod._store = STUB
    progress_mod._store = STUB
    projects_mod.durable_store_mod = STUB
    queue_mod.refresh_backend()
    progress_mod._reset_for_tests()
    projects_mod._reset_for_tests()


def use_real_store():
    queue_mod._store = real_store
    progress_mod._store = real_store
    projects_mod.durable_store_mod = real_store
    real_store.reset_cache()
    queue_mod.refresh_backend()


def reset_queue_state():
    queue_mod._reset_for_tests()
    queue_mod.refresh_backend()


def new_job_id(prefix="job-w2"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ======================================================================
print("== 1. settings validation (pure) ==")
check("defaults are max_heavy_jobs=1, timeout=1800",
      queue_mod.get_settings() == {"max_heavy_jobs": 1, "job_timeout_sec": 1800.0})
for bad, why in (({"max_heavy_jobs": 0}, "0 rejected"),
                 ({"max_heavy_jobs": 9}, "9 rejected"),
                 ({"max_heavy_jobs": "x"}, "non-number rejected"),
                 ({"job_timeout_sec": 0}, "0s timeout rejected"),
                 ({"job_timeout_sec": 7201}, "7201s timeout rejected"),
                 ({"bogus": 1}, "unknown key rejected"),
                 ({}, "empty patch rejected")):
    try:
        queue_mod.set_settings(bad)
        check(f"set_settings {why}", False, f"no ValueError for {bad}")
    except ValueError:
        check(f"set_settings {why}", True)
check("max_heavy_jobs=3 stores + reads back",
      queue_mod.set_settings({"max_heavy_jobs": 3})["max_heavy_jobs"] == 3)
check("settings restored to defaults",
      queue_mod.set_settings({"max_heavy_jobs": 1, "job_timeout_sec": 1800.0})
      == {"max_heavy_jobs": 1, "job_timeout_sec": 1800.0})

print("== 2. retry classification (pure) ==")
for msg in ("Connection reset by peer", "503 Service Unavailable",
            "rate limit exceeded — try again", "Gateway timeout",
            "temporarily unavailable", "502 Bad Gateway"):
    check(f"transient: {msg!r}", queue_mod._is_transient_error(msg))
for msg in ("Project not found", "No clips selected", "storage full",
            "plan limit reached", "invalid video file", "not connected",
            "Something weird happened"):
    check(f"never retried: {msg!r}", not queue_mod._is_transient_error(msg))

print("== 3. stale-heartbeat math (pure, real durable_store.is_stale) ==")
now = datetime.now(timezone.utc)
old = (now - timedelta(seconds=600)).isoformat()
fresh = (now - timedelta(seconds=60)).isoformat()
check("heartbeat 600s ago is stale (threshold 300s)",
      real_store.is_stale(old, None, 300, now=now))
check("heartbeat 60s ago is NOT stale",
      not real_store.is_stale(fresh, None, 300, now=now))
check("no heartbeat + old updated_at is stale",
      real_store.is_stale(None, old, 300, now=now))
check("no heartbeat + fresh updated_at is NOT stale",
      not real_store.is_stale(None, fresh, 300, now=now))
check("no timestamps at all is NOT stale",
      not real_store.is_stale(None, None, 300, now=now))

print("== 4. backend fallback without env (real store, unconfigured) ==")
for _k in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY",
           "SHORTSAGE_DURABLE_SUPABASE_URL", "SHORTSAGE_DURABLE_SUPABASE_SERVICE_KEY"):
    os.environ.pop(_k, None)
use_real_store()
check("backend is in-memory when store is not configured",
      queue_mod.backend_name() == "in-memory",
      queue_mod.backend_name())
check("queue_status names the in-memory backend + reason",
      queue_mod.queue_status()["backend"].startswith("in-memory (durable store not configured"),
      queue_mod.queue_status()["backend"])

print("== 5. stub store -> postgres backend ==")
use_stub()
check("backend is postgres with the stub store",
      queue_mod.backend_name() == "postgres", queue_mod.backend_name())
check("queue_status backend is postgres",
      queue_mod.queue_status()["backend"] == "postgres")

print("== 6. enqueue -> claim -> heartbeat -> complete + FIFO ==")
queue_mod._reset_for_tests()
queue_mod.refresh_backend()
queue_mod.HEARTBEAT_INTERVAL_SEC = 0.2  # heartbeat thread fires inside a ~1s job
seen: list[str] = []
job1 = progress_mod.create_job("w2 video one", user_email="w2@test.com", kind="upload", demo=False)
job2 = progress_mod.create_job("w2 video two", user_email="w2@test.com", kind="upload", demo=False)


def _fifo_handler(job_id):
    seen.append(job_id)
    time.sleep(1.0)
    progress_mod.report_progress(job_id, "transcribing", 1.0)
    progress_mod.mark_done(job_id)


queue_mod.register_handler(_fifo_handler)
queue_mod.set_settings({"max_heavy_jobs": 1, "job_timeout_sec": 1800.0})
r1 = queue_mod.enqueue(job1["id"])
r2 = queue_mod.enqueue(job2["id"])
check("enqueue returns queued positions", r1["status"] == "queued" and r2["status"] == "queued",
      f"{r1} {r2}")
ok = wait_until(lambda: progress_mod.get_job(job1["id"])["status"] == "done"
                and progress_mod.get_job(job2["id"])["status"] == "done",
                timeout=15.0, desc="both jobs done")
check("both jobs reach done", ok)
check("FIFO order: job1 ran before job2", seen == [job1["id"], job2["id"]], str(seen))
check("heartbeat thread fired while jobs ran", STUB.heartbeat_calls >= 1,
      f"heartbeat_calls={STUB.heartbeat_calls}")
# The progress record is marked done by the handler BEFORE
# _finish_db_job closes the row a moment later — wait for the
# row, not just the progress record.
ok = wait_until(lambda: STUB.get_job(job1["id"])["status"] == "done"
                and STUB.get_job(job2["id"])["status"] == "done",
                timeout=10.0, desc="stub rows closed as done")
check("both jobs reach done (rows)", ok)
row1 = STUB.get_job(job1["id"])
row2 = STUB.get_job(job2["id"])
check("stub rows closed as done with attempts=1",
      row1["status"] == "done" and row2["status"] == "done"
      and row1["attempts"] == 1 and row2["attempts"] == 1,
      f"{row1.get('status')}/{row1.get('attempts')} {row2.get('status')}/{row2.get('attempts')}")
check("progress JSONB mirrors done state",
      (row1.get("progress") or {}).get("status") == "done")
queue_mod.HEARTBEAT_INTERVAL_SEC = 30
reset_queue_state()

print("== 7. max_heavy_jobs gate: waiter stays queued at 0% ==")
started_a = threading.Event()
release_a = threading.Event()
order: list[str] = []
concurrent = {"now": 0, "max": 0}
clock = threading.Lock()


def _gate_handler(job_id):
    with clock:
        concurrent["now"] += 1
        concurrent["max"] = max(concurrent["max"], concurrent["now"])
    try:
        order.append(job_id)
        if job_id == job_a["id"]:
            started_a.set()
            release_a.wait(timeout=15.0)
        time.sleep(0.1)
        progress_mod.mark_done(job_id)
    finally:
        with clock:
            concurrent["now"] -= 1


job_a = progress_mod.create_job("w2 gate A", user_email="w2@test.com", kind="upload", demo=False)
job_b = progress_mod.create_job("w2 gate B", user_email="w2@test.com", kind="upload", demo=False)
queue_mod.register_handler(_gate_handler)
queue_mod.set_settings({"max_heavy_jobs": 1})
queue_mod.enqueue(job_a["id"])
queue_mod.enqueue(job_b["id"])
check("job A starts", wait_until(lambda: started_a.is_set(), timeout=10.0, desc="A started"))
time.sleep(0.5)
snap_b = progress_mod.get_job(job_b["id"])
check("job B still queued at 0% while A runs",
      snap_b["status"] == "queued" and snap_b["stage"] == "queued" and snap_b["percent"] == 0.0,
      str({k: snap_b.get(k) for k in ("status", "stage", "percent")}))
check("stub row B still queued (never claimed early)",
      STUB.get_job(job_b["id"])["status"] == "queued")
release_a.set()
ok = wait_until(lambda: progress_mod.get_job(job_b["id"])["status"] == "done",
                timeout=15.0, desc="B done after A")
check("job B runs after A finishes", ok)
check("jobs never overlapped (max concurrent == 1)", concurrent["max"] == 1,
      f"max={concurrent['max']}")
check("gate order is A then B", order == [job_a["id"], job_b["id"]], str(order))
reset_queue_state()

print("== 8. timeout fails honestly, never retried ==")
timeout_calls = {"n": 0}


def _slow_handler(job_id):
    timeout_calls["n"] += 1
    time.sleep(5.0)
    progress_mod.mark_done(job_id)  # orphaned: job is already terminal, no-op


job_t = progress_mod.create_job("w2 slow", user_email="w2@test.com", kind="upload", demo=False)
queue_mod.register_handler(_slow_handler)
queue_mod.set_settings({"job_timeout_sec": 1.0})
queue_mod.enqueue(job_t["id"])
ok = wait_until(lambda: (progress_mod.get_job(job_t["id"]) or {}).get("status") == "failed",
                timeout=10.0, desc="slow job failed")
snap_t = progress_mod.get_job(job_t["id"]) or {}
check("slow job fails", ok)
check("failure reason names the timeout",
      "timed out after 1 second" in (snap_t.get("error") or ""), str(snap_t.get("error")))
check("handler ran exactly once (no retry after timeout)",
      timeout_calls["n"] == 1, f"calls={timeout_calls['n']}")
# Same close-out race as §6: the progress record fails first,
# the row a moment later.
ok = wait_until(lambda: STUB.get_job(job_t["id"])["status"] == "failed",
                timeout=10.0, desc="stub row failed")
check("stub row failed (after close-out)", ok)
row_t = STUB.get_job(job_t["id"])
check("stub row failed with attempts=1 (never re-claimed)",
      row_t["status"] == "failed" and row_t["attempts"] == 1,
      f"{row_t['status']}/{row_t['attempts']}")
queue_mod.set_settings({"job_timeout_sec": 1800.0})
reset_queue_state()

print("== 9. transient error retried exactly once ==")
transient_calls = {"n": 0}


def _flaky_handler(job_id):
    transient_calls["n"] += 1
    progress_mod.report_progress(job_id, "transcribing", 0.5)
    raise ConnectionError("Connection reset by peer")


job_f = progress_mod.create_job("w2 flaky", user_email="w2@test.com", kind="upload", demo=False)
queue_mod.register_handler(_flaky_handler)
queue_mod.enqueue(job_f["id"])
ok = wait_until(lambda: (progress_mod.get_job(job_f["id"]) or {}).get("status") == "failed",
                timeout=15.0, desc="flaky job failed after retry")
check("flaky job ends failed (after its one retry)", ok)
check("handler ran exactly twice (1 initial + 1 retry)",
      transient_calls["n"] == 2, f"calls={transient_calls['n']}")
row_f = STUB.get_job(job_f["id"])
check("stub row attempts == 2", row_f["attempts"] == 2, f"attempts={row_f['attempts']}")
check("final error is the transient one",
      "Connection reset by peer" in ((progress_mod.get_job(job_f["id"]) or {}).get("error") or ""))
reset_queue_state()

print("== 10. validation error never retried ==")
validation_calls = {"n": 0}


def _bad_handler(job_id):
    validation_calls["n"] += 1
    raise ValueError("Project not found")


job_v = progress_mod.create_job("w2 bad", user_email="w2@test.com", kind="upload", demo=False)
queue_mod.register_handler(_bad_handler)
queue_mod.enqueue(job_v["id"])
ok = wait_until(lambda: (progress_mod.get_job(job_v["id"]) or {}).get("status") == "failed",
                timeout=10.0, desc="bad job failed")
check("validation job fails", ok)
check("handler ran exactly once (no retry)",
      validation_calls["n"] == 1, f"calls={validation_calls['n']}")
check("stub row attempts == 1",
      STUB.get_job(job_v["id"])["attempts"] == 1)
reset_queue_state()

print("== 11. stale-heartbeat recovery on startup ==")
# (a) the REAL recover function, with its REST calls monkeypatched
# onto the stub's rows — tests the real stale filter + cap logic.
old_now = datetime.now(timezone.utc)
stale_hb = (old_now - timedelta(seconds=600)).isoformat()
fresh_hb = (old_now - timedelta(seconds=10)).isoformat()
rec_rows = {
    "rec-1": {"id": "rec-1", "status": "running", "heartbeat_at": stale_hb,
              "updated_at": stale_hb, "attempts": 1, "progress": {"status": "queued"}},
    "rec-2": {"id": "rec-2", "status": "running", "heartbeat_at": stale_hb,
              "updated_at": stale_hb, "attempts": 2, "progress": {"status": "queued"}},
    "rec-3": {"id": "rec-3", "status": "running", "heartbeat_at": fresh_hb,
              "updated_at": fresh_hb, "attempts": 1, "progress": {"status": "queued"}},
    "rec-4": {"id": "rec-4", "status": "queued", "heartbeat_at": None,
              "updated_at": stale_hb, "attempts": 0, "progress": {"status": "queued"}},
}
_orig_select, _orig_update = real_store.select, real_store.update_job


def _fake_select(table, filters=None, order="created_at.desc", limit=100, timeout=15.0):
    return [dict(r) for r in rec_rows.values()
            if (filters or {}).get("status") in (None, r["status"])]


def _fake_update(row_id, patch, timeout=15.0):
    rec_rows[row_id].update(patch)
    return dict(rec_rows[row_id])


real_store.select, real_store.update_job = _fake_select, _fake_update
try:
    result = real_store.recover_stale_jobs(stale_seconds=300, max_attempts=2)
finally:
    real_store.select, real_store.update_job = _orig_select, _orig_update
check("real recover: 1 requeued + 1 failed at cap",
      result == {"recovered": 1, "failed": 1, "stale_seconds": 300}, str(result))
check("attempts-1 stale job requeued (attempts preserved at 1)",
      rec_rows["rec-1"]["status"] == "queued" and rec_rows["rec-1"]["attempts"] == 1
      and rec_rows["rec-1"]["heartbeat_at"] is None, str(rec_rows["rec-1"]))
check("attempts-2 stale job FAILED (cap), not looped",
      rec_rows["rec-2"]["status"] == "failed" and rec_rows["rec-2"]["attempts"] == 2)
check("fresh-heartbeat running job untouched",
      rec_rows["rec-3"]["status"] == "running")
check("already-queued job untouched",
      rec_rows["rec-4"]["status"] == "queued")
# (b) queue-level wiring through the stub store.
STUB.jobs["rec-q1"] = {"id": "rec-q1", "status": "running", "heartbeat_at": stale_hb,
                       "updated_at": stale_hb, "attempts": 1, "kind": "upload",
                       "progress": {"status": "queued"}, "_seq": 999,
                       "created_at": stale_hb}
qres = queue_mod.recover_stale_jobs()
check("queue.recover_stale_jobs requeues the stale job",
      qres["recovered"] == 1 and STUB.get_job("rec-q1")["status"] == "queued", str(qres))
reset_queue_state()

print("== 12. graceful shutdown releases the running job ==")
started_s = threading.Event()
release_s = threading.Event()


def _stuck_handler(job_id):
    started_s.set()
    release_s.wait(timeout=30.0)
    progress_mod.mark_done(job_id)


job_s = progress_mod.create_job("w2 stuck", user_email="w2@test.com", kind="upload", demo=False)
queue_mod.register_handler(_stuck_handler)
queue_mod.enqueue(job_s["id"])
check("stuck job starts running",
      wait_until(lambda: started_s.is_set(), timeout=10.0, desc="stuck job started"))
check("stuck job is active in queue_status",
      job_s["id"] in queue_mod.queue_status()["active_job_ids"])
summary = queue_mod.begin_shutdown(grace_sec=1.0)
check("shutdown releases the still-running job",
      summary["released"] == [job_s["id"]] and summary["finished"] == 0, str(summary))
row_s = STUB.get_job(job_s["id"])
check("released row is queued with heartbeat cleared",
      row_s["status"] == "queued" and row_s["heartbeat_at"] is None
      and row_s["claimed_by"] is None, str({k: row_s.get(k) for k in ("status", "heartbeat_at", "claimed_by")}))
check("attempts preserved on release (still 1)",
      row_s["attempts"] == 1, f"attempts={row_s['attempts']}")
snap_s = progress_mod.get_job(job_s["id"]) or {}
check("progress record reset to queued 0%",
      snap_s["status"] == "queued" and snap_s["percent"] == 0.0, str(snap_s))
release_s.set()  # let the orphaned handler thread exit cleanly
time.sleep(0.3)
reset_queue_state()

print("== 13. projects survive a restart (stub store) ==")
use_stub()
proj = projects_mod.create_project("proj-w2-1", "W2 restart test", "creator",
                                   user_email="w2@test.com")
projects_mod.attach_source("proj-w2-1", storage_key="projects/proj-w2-1/source.mp4",
                           duration_sec=120.5, width=1920, height=1080, job_id=job1["id"])
projects_mod.set_status("proj-w2-1", "ready")
check("project created + ready in cache",
      projects_mod.get_project("proj-w2-1")["status"] == "ready")
projects_mod._reset_for_tests()  # simulate a restart: cache gone
reloaded = projects_mod.get_project("proj-w2-1")
check("project reloaded from the store after cache clear",
      reloaded is not None and reloaded["status"] == "ready"
      and reloaded["duration_sec"] == 120.5
      and reloaded["storage_key"] == "projects/proj-w2-1/source.mp4", str(reloaded))
check("project row exists in the store",
      STUB.get_project("proj-w2-1") is not None
      and STUB.get_project("proj-w2-1")["data"]["name"] == "W2 restart test")
check("delete removes the row + the cache entry",
      projects_mod.delete_project("proj-w2-1") is True
      and projects_mod.get_project("proj-w2-1") is None
      and STUB.get_project("proj-w2-1") is None)

print("== 14. progress survives a restart (stub store) ==")
progress_mod.JOBS.clear()
job_p = progress_mod.create_job("w2 persist", user_email="w2@test.com",
                                project_id="proj-w2-1", kind="analyze", demo=False)
progress_mod.report_progress(job_p["id"], "transcribing", 0.5)
progress_mod.set_job_fields(job_p["id"], forced_language="te")
before = progress_mod.get_job(job_p["id"])
check("progress recorded before restart", before["stage"] == "transcribing"
      and before["percent"] == 37.0, str(before))
progress_mod.JOBS.clear()  # simulate a restart: memory gone
loaded = progress_mod.load_jobs_from_db()
after = progress_mod.get_job(job_p["id"])
check("progress reloaded from the store after memory clear",
      loaded >= 1 and after is not None and after["stage"] == "transcribing"
      and after["percent"] == 37.0 and after.get("forced_language") == "te",
      f"loaded={loaded} after={after}")

print("== 15. live-DB probe (TEST Supabase project) ==")
# Keys ONLY from the env file, never printed. If the DDL has not
# run, this section reports BLOCKED-ON-DDL — never PASS.
_env_path = Path.home() / "workspace/.tmp/anticheat-test/supabase_test.env"
_env = {}
try:
    for line in _env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        _env[k.strip()] = v.strip().strip('"').strip("'")
except OSError as e:
    blocked("live-DB probe", f"env file unreadable: {e}")
    _env = {}
if _env:
    os.environ["SHORTSAGE_DURABLE_SUPABASE_URL"] = _env.get("SUPABASE_URL", "")
    os.environ["SHORTSAGE_DURABLE_SUPABASE_SERVICE_KEY"] = _env.get("SUPABASE_SERVICE_ROLE_KEY", "")
    print(f"    (env file keys: {sorted(_env.keys())}; "
          f"project ref in URL: {_env.get('SUPABASE_PROJECT_REF')})")
    real_store.reset_cache()
    h = real_store.health()
    print(f"    (live health: {h})")
    if not all(h.values()):
        missing = [k for k, v in h.items() if not v]
        blocked("live-DB round-trip", f"BLOCKED-ON-DDL: missing/unusable: {missing} "
                "(tables/RPCs not in the TEST project yet — W1 DDL pending)")
    else:
        probe_id = f"probe-w2-{uuid.uuid4().hex[:8]}"
        try:
            row = real_store.insert_job({
                "id": probe_id, "project_id": None, "owner_email": "w2@test.com",
                "kind": "probe-w2", "status": "queued", "payload": {"probe": True},
                "progress": {"status": "queued", "stage": "queued"},
                "attempts": 0, "idempotency_key": probe_id})
            check("live: insert probe job", row["id"] == probe_id)
            claimed = real_store.claim_job(worker="w2-test", kinds=["probe-w2"])
            check("live: claim_job claims the probe job",
                  len(claimed) == 1 and claimed[0]["id"] == probe_id, str(claimed))
            check("live: heartbeat_job answers alive",
                  real_store.heartbeat_job(probe_id) is True)
            check("live: complete_job marks done",
                  real_store.complete_job(probe_id, "done", {"status": "done"}) is True)
            got = real_store.get_job(probe_id)
            check("live: row reads back done",
                  got is not None and got["status"] == "done", str(got))
        finally:
            try:
                real_store.delete_by_id("jobs", probe_id)
                print("    (probe job deleted)")
            except Exception as e:  # noqa: BLE001 - cleanup best-effort
                print(f"    (probe cleanup failed: {e})")

print()
print(f"== durable queue: {PASS} passed, {FAIL} failed, {BLOCKED} blocked ==")
sys.exit(1 if FAIL else 0)
