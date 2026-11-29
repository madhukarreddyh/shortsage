"""Worker concurrency controls for the ShortSage processing queue.

Run:  .venv/bin/python backend/tests/test_worker_concurrency.py
Checks (stdlib only, in-process, ALL data dirs temp — live
backend/data/ is never touched):
- Defaults: max_heavy_jobs is 1 and job_timeout_sec is 1800 (the
  30-minute wall budget from analysis.TRANSCRIBE_TIMEOUT_MAX_SEC);
  set_settings rejects unknown keys and out-of-range values.
- (a) With max_heavy_jobs=1, a second heavy job queues instead of
  running concurrently (max observed concurrency 1; the second job
  starts only after the first finishes; queue_status shows it
  pending, not active, while it waits).
- (b) A job whose handler outruns job_timeout_sec fails honestly
  with a "timed out" reason instead of hanging the worker.
- (c) A transient failure ("Connection reset by peer") is retried
  exactly once and then succeeds; a validation failure ("No clips
  selected …") is never retried and fails with its real reason.
"""
import os
import sys
import tempfile
import threading
import time
import uuid

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

_TMP = tempfile.mkdtemp(prefix="shortsage-worker-concurrency-")
_DATA_DIR_VARS = [
    "SHORTSAGE_DATA_DIR",
    "SHORTSAGE_QUEUE_DATA_DIR",
    "SHORTSAGE_ADMIN_AUDIT_DATA_DIR", "SHORTSAGE_ADMIN_DATA_DIR",
    "SHORTSAGE_AI_PROVIDERS_DATA_DIR", "SHORTSAGE_ALERTS_DATA_DIR",
    "SHORTSAGE_ANTICHEAT_DATA_DIR", "SHORTSAGE_AUTH_METHODS_DATA_DIR",
    "SHORTSAGE_BETA_DATA_DIR", "SHORTSAGE_CAPTIONS_DATA_DIR",
    "SHORTSAGE_CONNECTIONS_DATA_DIR", "SHORTSAGE_CONTACT_DATA_DIR",
    "SHORTSAGE_COUNTRY_DATA_DIR", "SHORTSAGE_CREDITS_DATA_DIR",
    "SHORTSAGE_CUSTOM_AI_DATA_DIR", "SHORTSAGE_DEVICES_DATA_DIR",
    "SHORTSAGE_EMAIL_DATA_DIR", "SHORTSAGE_FLAGS_DATA_DIR",
    "SHORTSAGE_JOB_TIMINGS_DATA_DIR",
    "SHORTSAGE_LIVE_WATCH_DATA_DIR", "SHORTSAGE_MAINTENANCE_DATA_DIR",
    "SHORTSAGE_NOTIFICATIONS_DATA_DIR", "SHORTSAGE_OFFERS_DATA_DIR",
    "SHORTSAGE_PAGES_DATA_DIR", "SHORTSAGE_PAYMENTS_DATA_DIR",
    "SHORTSAGE_RATE_LIMITS_DATA_DIR", "SHORTSAGE_RATIOS_DATA_DIR",
    "SHORTSAGE_RAZORPAY_DATA_DIR", "SHORTSAGE_RECOVERY_PIN_DATA_DIR",
    "SHORTSAGE_REFERRALS_DATA_DIR", "SHORTSAGE_SOCIAL_DATA_DIR",
    "SHORTSAGE_STORAGE_SWEEP_DATA_DIR", "SHORTSAGE_SUBSCRIPTIONS_DATA_DIR",
    "SHORTSAGE_TERMS_DATA_DIR", "SHORTSAGE_TIKTOK_DATA_DIR",
    "SHORTSAGE_TOPUPS_DATA_DIR", "SHORTSAGE_TURNSTILE_DATA_DIR",
    "SHORTSAGE_USAGE_LIMITS_DATA_DIR", "SHORTSAGE_USER_BANS_DATA_DIR",
    "SHORTSAGE_USER_WATERMARK_DATA_DIR", "SHORTSAGE_VERSIONS_DATA_DIR",
    "SHORTSAGE_WATERMARK_DATA_DIR", "SHORTSAGE_YOUTUBE_DATA_DIR",
]
for _var in _DATA_DIR_VARS:
    os.environ[_var] = _TMP

from app import progress as progress_mod  # noqa: E402
from app import queue as queue_mod  # noqa: E402

passed = 0
failed = 0
failures = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        failures.append(name)
        print(f"FAIL {name} — {detail}")


def _wait_until(fn, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(interval)
    return fn()


def _new_job_id():
    return f"test-{uuid.uuid4().hex[:12]}"


# --- defaults + validation ----------------------------------------------

settings = queue_mod.get_settings()
check("default max_heavy_jobs is 1", settings.get("max_heavy_jobs") == 1,
      f"got {settings.get('max_heavy_jobs')!r}")
check("default job_timeout_sec is 1800 (30-min wall budget)",
      float(settings.get("job_timeout_sec") or 0) == 1800.0,
      f"got {settings.get('job_timeout_sec')!r}")

for _name, _patch in (
        ("empty patch rejected", {}),
        ("unknown key rejected", {"max_jobs": 2}),
        ("max_heavy_jobs=0 rejected", {"max_heavy_jobs": 0}),
        ("max_heavy_jobs=9 rejected", {"max_heavy_jobs": 9}),
        ("job_timeout_sec=0 rejected", {"job_timeout_sec": 0}),
        ("job_timeout_sec=99999 rejected", {"job_timeout_sec": 99999}),
):
    try:
        queue_mod.set_settings(_patch)
        check(f"set_settings: {_name}", False, "no ValueError raised")
    except ValueError:
        check(f"set_settings: {_name}", True)
    except Exception as e:  # noqa: BLE001 — any other error is a failure
        check(f"set_settings: {_name}", False, f"wrong exception: {e!r}")

stored = queue_mod.set_settings({"max_heavy_jobs": 1, "job_timeout_sec": 1800})
check("set_settings stores max_heavy_jobs=1",
      stored.get("max_heavy_jobs") == 1, f"got {stored!r}")
check("queue_status reports max_heavy_jobs + timeout + max_retries",
      queue_mod.queue_status().get("max_heavy_jobs") == 1
      and float(queue_mod.queue_status().get("job_timeout_sec") or 0) == 1800.0
      and queue_mod.queue_status().get("max_retries") == 1,
      f"got {queue_mod.queue_status()!r}")

# --- (a) max_heavy_jobs=1: second job queues, never runs concurrently ---

_lock_a = threading.Lock()
_spans_a = {}
_done_a = []


def _handler_a2(job_id):
    with _lock_a:
        _state_a["running"] += 1
        _state_a["max"] = max(_state_a["max"], _state_a["running"])
    start = time.monotonic()
    time.sleep(0.4)
    with _lock_a:
        _state_a["running"] -= 1
    _spans_a[job_id] = (start, time.monotonic())
    _done_a.append(job_id)


_state_a = {"running": 0, "max": 0}
queue_mod.register_handler(_handler_a2)
job_a1, job_a2 = _new_job_id(), _new_job_id()
queue_mod.enqueue(job_a1)
queue_mod.enqueue(job_a2)
# While the first job runs, the second must show as pending (waiting
# for its slot), never as active.
seen_waiting = _wait_until(
    lambda: (lambda s: s["active_count"] == 1 and s["pending_count"] == 1
             and job_a2 in s["pending_job_ids"]
             and job_a1 in s["active_job_ids"])(queue_mod.queue_status()),
    timeout=0.35, interval=0.02)
check("(a) second job shows pending while first runs", seen_waiting,
      f"got {queue_mod.queue_status()!r}")
_wait_until(lambda: len(_done_a) == 2, timeout=10)
check("(a) both jobs finish", len(_done_a) == 2, f"done={_done_a!r}")
check("(a) max observed concurrency is 1", _state_a["max"] == 1,
      f"max={_state_a['max']}")
if job_a1 in _spans_a and job_a2 in _spans_a:
    check("(a) second job starts only after first finishes",
          _spans_a[job_a2][0] >= _spans_a[job_a1][1] - 0.05,
          f"spans={_spans_a!r}")
else:
    check("(a) second job starts only after first finishes", False,
          f"spans={_spans_a!r}")

# --- (b) timed-out job fails honestly ------------------------------------

queue_mod.set_settings({"max_heavy_jobs": 1, "job_timeout_sec": 1})
job_b = progress_mod.create_job("timeout-test.mp4", kind="analyze")


def _handler_b(job_id):
    time.sleep(5)  # far past the 1s timeout; the orphan is daemonised


queue_mod.register_handler(_handler_b)
queue_mod.enqueue(job_b["id"])
timed_out = _wait_until(
    lambda: (progress_mod.get_job(job_b["id"]) or {}).get("status") == "failed",
    timeout=10)
snap_b = progress_mod.get_job(job_b["id"]) or {}
check("(b) timed-out job fails (not stuck)", timed_out,
      f"status={(snap_b or {}).get('status')!r}")
check("(b) failure reason says timed out",
      "timed out" in str((snap_b or {}).get("error") or "").lower(),
      f"error={(snap_b or {}).get('error')!r}")
queue_mod.set_settings({"job_timeout_sec": 1800})

# --- (c) one retry for transient, none for validation ---------------------

job_c1 = progress_mod.create_job("retry-transient.mp4", kind="render")
_calls_c1 = {"n": 0}


def _handler_c1(job_id):
    _calls_c1["n"] += 1
    if _calls_c1["n"] == 1:
        raise RuntimeError("Connection reset by peer")


queue_mod.register_handler(_handler_c1)
queue_mod.enqueue(job_c1["id"])
retried = _wait_until(lambda: _calls_c1["n"] == 2, timeout=10)
snap_c1 = progress_mod.get_job(job_c1["id"]) or {}
check("(c) transient failure retried exactly once", retried and _calls_c1["n"] == 2,
      f"calls={_calls_c1['n']}")
check("(c) retried job does not end failed", snap_c1.get("status") != "failed",
      f"status={snap_c1.get('status')!r}")

job_c2 = progress_mod.create_job("retry-validation.mp4", kind="render")
_calls_c2 = {"n": 0}


def _handler_c2(job_id):
    _calls_c2["n"] += 1
    raise ValueError("No clips selected — pick at least one highlight first.")


queue_mod.register_handler(_handler_c2)
queue_mod.enqueue(job_c2["id"])
failed_c2 = _wait_until(
    lambda: (progress_mod.get_job(job_c2["id"]) or {}).get("status") == "failed",
    timeout=10)
snap_c2 = progress_mod.get_job(job_c2["id"]) or {}
time.sleep(0.5)  # a retry would have re-run by now
check("(c) validation failure fails (not stuck)", failed_c2,
      f"status={snap_c2.get('status')!r}")
check("(c) validation failure is never retried", _calls_c2["n"] == 1,
      f"calls={_calls_c2['n']}")
check("(c) validation failure keeps its real reason",
      "No clips selected" in str(snap_c2.get("error") or ""),
      f"error={snap_c2.get('error')!r}")

print(f"\n{passed} passed, {failed} failed")
if failures:
    print("failures:", ", ".join(failures))
sys.exit(1 if failed else 0)
