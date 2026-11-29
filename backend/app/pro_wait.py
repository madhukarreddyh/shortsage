"""Pro wait — the paid-fallback fix (user decision 2026-11-26).

When ShortSage Pro is unavailable (disabled, no key, daily cap hit,
low balance, or a mid-call failure), a Pro job NEVER silently falls
back to ShortSage Lite. The job pauses here instead, and the user
chooses:

- WAIT for Pro — the job stays paused until Pro is back. A sweeper
  daemon re-checks waiting jobs every minute and resumes them the
  moment Pro is available again (same job id, same queue slot —
  the job simply runs from the top). There is no maximum wait: the
  job waits as long as it takes, or until the user cancels. The
  usage reserve stays HELD across the wait (reserves never expire);
  cancelling releases it, completing charges it — exactly like a
  normal job.
- USE LITE NOW — the same job re-runs with Standard quality
  ("ShortSage Lite") right away, and the saved analysis carries
  ``lite_accuracy_notice`` so the UI can say the script may not be
  fully accurate. The free Pro taste is NOT consumed by a Lite-now
  run (the user never got Pro).

The wait record lives in ``backend/data/pro_wait.json`` (env
``SHORTSAGE_DATA_DIR``, same as the jobs store). One waiting record
per project. User-facing copy comes from hybrid_stt.pro_wait_message
/ LITE_CHOICE_NOTE — this module never names a provider, and never
uses the word "Whisper" in anything the user sees.

Sweeper: same daemon pattern as storage_sweep — started once from
main.py, disabled with SHORTSAGE_PRO_WAIT_SWEEP_ENABLED=0 (tests
run with it off). If the admin turns the ``pro_wait`` flag OFF, the
sweeper converts waiting jobs to Lite instead of resuming them with
Pro — a killed feature must never leave a job hanging forever.
"""

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import flags as flags_mod
from . import hybrid_stt as hybrid_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod

logger = logging.getLogger("shortsage.pro_wait")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "pro_wait.json"

WAITING_JOB_STATUS = "waiting_for_pro"
SWEEP_INTERVAL_SEC = 60.0
CHECK_THROTTLE_SEC = 30.0

_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load() -> dict:
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("waits"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"waits": []}


def _save(store: dict) -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(STORE_PATH, "w", encoding="utf-8") as f:
            json.dump(store, f, indent=2)
    except OSError:
        pass  # the in-memory record is the live one; the file is a mirror


def _minutes_for(project: dict | None) -> float | None:
    if not project:
        return None
    try:
        return max(0.01, round(float(project.get("duration_sec") or 0) / 60.0, 2))
    except (TypeError, ValueError):
        return None


def public(rec: dict | None) -> dict | None:
    """The API shape for one wait record. No provider names, no
    "Whisper" — the message and the Lite note are server copy."""
    if rec is None:
        return None
    waiting_since = float(rec.get("waiting_since") or 0)
    return {
        "project_id": rec.get("project_id"),
        "job_id": rec.get("job_id"),
        "status": rec.get("status"),
        "reason": rec.get("reason"),
        "message": rec.get("message") or hybrid_mod.pro_wait_message(rec.get("reason")),
        "lite_note": hybrid_mod.LITE_CHOICE_NOTE,
        "waiting_since": rec.get("created_at"),
        "waited_seconds": max(0, int(time.time() - waiting_since)) if waiting_since else 0,
        "forced_language": rec.get("forced_language"),
        "resumed_at": rec.get("resumed_at"),
        "lite_notice": bool(rec.get("lite_notice")),
    }


def get_wait(project_id: str) -> dict | None:
    """The latest wait record for a project, any status."""
    with _LOCK:
        for rec in reversed(_load().get("waits") or []):
            if rec.get("project_id") == project_id:
                return rec
    return None


def list_waiting() -> list[dict]:
    with _LOCK:
        return [r for r in _load().get("waits") or [] if r.get("status") == "waiting"]


def pause_job(job_id: str, project_id: str, email: str, reason: str,
              forced_language: str | None = None) -> dict:
    """Pause a Pro job instead of silently falling back to Standard.

    The job status becomes "waiting_for_pro" (non-terminal, so the
    frontend keeps polling it and trigger_analysis reuses it). The
    usage reserve stays held — the resumed job settles it on
    completion, a cancel releases it. Idempotent: a project that
    already has a waiting record keeps it.
    """
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        for rec in store.get("waits") or []:
            if rec.get("project_id") == project_id and rec.get("status") == "waiting":
                return rec
        rec = {
            "project_id": project_id,
            "user_email": email,
            "job_id": job_id,
            "reason": reason,
            "message": hybrid_mod.pro_wait_message(reason),
            "forced_language": forced_language,
            "status": "waiting",
            "created_at": _now_iso(),
            "waiting_since": time.time(),
            "last_checked_at": None,
            "check_count": 0,
            "resumed_at": None,
            "lite_notice": False,
        }
        store.setdefault("waits", []).append(rec)
        _save(store)
    progress_mod.set_job_fields(
        job_id, status=WAITING_JOB_STATUS, stage="transcribing",
        message="Waiting for ShortSage Pro…", error=None,
        pro_wait_reason=reason, pro_wait_since=time.time())
    logger.info("Pro wait: project %s paused (%s).", project_id, reason)
    return rec


def _find_waiting_locked(store: dict, project_id: str) -> dict | None:
    """The waiting record for a project. Callers hold _LOCK."""
    for rec in reversed(store.get("waits") or []):
        if rec.get("project_id") == project_id and rec.get("status") == "waiting":
            return rec
    return None


def resume_wait(project_id: str, actor: str = "sweeper") -> tuple[bool, str, dict | None]:
    """Resume a waiting job with Pro when Pro is available again.
    Returns (resumed, reason, record). The same job id re-runs from
    the top of the analysis (audio is re-extracted, transcription
    runs with Pro) — the frontend keeps polling the same id.

    The whole check-and-reset runs under one lock hold: a manual
    "Check now" racing the sweeper cannot see a stale "waiting"
    record and report job_gone — the loser re-reads "resumed"
    instead. (Found by the deep-test loop, run 4.)"""
    with _LOCK:
        store = _load()
        rec = _find_waiting_locked(store, project_id)
        if rec is None:
            return False, "not_waiting", get_wait(project_id)
        project = projects_mod.get_project(project_id)
        email = rec.get("user_email") or (project or {}).get("user_email") or ""
        ok, reason = hybrid_mod.pro_available(email, _minutes_for(project))
        rec["last_checked_at"] = time.time()
        rec["check_count"] = int(rec.get("check_count") or 0) + 1
        _save(store)
        if not ok:
            return False, reason, rec
        job_id = rec.get("job_id")
        if progress_mod.resume_waiting_job(job_id) is None:
            # The job record is gone (a server restart wipes the
            # in-memory jobs store). The wait cannot resume — end it
            # honestly instead of retrying forever; the user analyses
            # again.
            logger.warning("Pro wait: job %s gone, ending wait for project %s.",
                           job_id, project_id)
            rec["status"] = "cancelled"
            _save(store)
            return False, "job_gone", rec
        queue_mod.enqueue(job_id)
        rec["status"] = "resumed"
        rec["resumed_at"] = _now_iso()
        _save(store)
        logger.info("Pro wait: project %s resumed with Pro (%s).", project_id, actor)
        return True, "", rec


def use_lite(project_id: str) -> tuple[bool, str, dict | None]:
    """The user chose ShortSage Lite now: the same job re-runs with
    Standard quality. The taste is untouched (Pro never ran), and
    the saved analysis carries lite_accuracy_notice. Atomic like
    resume_wait: if the sweeper already resumed the job with Pro,
    that wins and the caller is told so ("already_resumed") — Lite
    is pointless once Pro is running."""
    with _LOCK:
        store = _load()
        rec = _find_waiting_locked(store, project_id)
        if rec is None:
            latest = get_wait(project_id)
            if latest is not None and latest.get("status") == "resumed":
                return True, "already_resumed", latest
            return False, "not_waiting", latest
        job_id = rec.get("job_id")
        progress_mod.set_job_fields(
            job_id, transcription_quality="standard", lite_accuracy_notice=True)
        if progress_mod.resume_waiting_job(job_id) is None:
            # Job record gone (server restart) — end the wait honestly.
            rec["status"] = "cancelled"
            _save(store)
            return False, "job_gone", rec
        queue_mod.enqueue(job_id)
        rec["status"] = "used_lite"
        rec["resumed_at"] = _now_iso()
        rec["lite_notice"] = True
        _save(store)
        logger.info("Pro wait: project %s chose Lite now.", project_id)
        return True, "", rec


def cancel_wait(project_id: str) -> tuple[bool, str, dict | None]:
    """Cancel a waiting job. The job is cancelled (terminal), which
    releases its held usage reserve — a cancellation never charges."""
    with _LOCK:
        store = _load()
        rec = _find_waiting_locked(store, project_id)
        if rec is None:
            return False, "not_waiting", get_wait(project_id)
        progress_mod.cancel_job(rec.get("job_id"))
        rec["status"] = "cancelled"
        _save(store)
        logger.info("Pro wait: project %s wait cancelled.", project_id)
        return True, "", rec


def check_now(project_id: str) -> dict:
    """Manual "Check now": re-check whether ShortSage Pro is back for a
    waiting job and resume it when it is. Throttled to one MANUAL
    check per project per CHECK_THROTTLE_SEC — the sweeper's own
    checks do not consume the user's budget (they stamp
    last_checked_at, not last_manual_check_at). Returns
    {available, reason, throttled, wait}. When the sweeper resumed
    the job a moment earlier, the answer is still "available" (the
    job is running with Pro) instead of a confusing "not waiting"."""
    rec = get_wait(project_id)
    if rec is None or rec.get("status") != "waiting":
        if rec is not None and rec.get("status") == "resumed":
            job = progress_mod.get_job(rec.get("job_id") or "")
            return {"available": True, "reason": "", "throttled": False,
                    "wait": public(rec), "job": job}
        return {"available": False, "reason": "not_waiting", "throttled": False,
                "wait": public(rec)}
    last_manual = rec.get("last_manual_check_at")
    if last_manual and time.time() - float(last_manual) < CHECK_THROTTLE_SEC:
        return {"available": False, "reason": "checked_recently", "throttled": True,
                "wait": public(rec)}
    with _LOCK:
        store = _load()
        for r in reversed(store.get("waits") or []):
            if r.get("project_id") == project_id and r.get("status") == "waiting":
                r["last_manual_check_at"] = time.time()
                _save(store)
                break
    resumed, reason, rec = resume_wait(project_id, actor="check_now")
    if not resumed and reason == "not_waiting" and rec is not None \
            and rec.get("status") == "resumed":
        job = progress_mod.get_job(rec.get("job_id") or "")
        return {"available": True, "reason": "", "throttled": False,
                "wait": public(rec), "job": job}
    job = progress_mod.get_job((rec or {}).get("job_id") or "") if resumed else None
    return {"available": resumed, "reason": reason, "throttled": False,
            "wait": public(rec), "job": job}


# --- Sweeper daemon (same pattern as storage_sweep) --------------------------

_started = False
_lock = threading.Lock()
_stop_event = threading.Event()
_thread: threading.Thread | None = None


def _sweep_enabled_env() -> bool:
    return os.environ.get("SHORTSAGE_PRO_WAIT_SWEEP_ENABLED", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def sweep_once() -> dict:
    """One pass over waiting jobs. When the pro_wait flag is OFF,
    waiting jobs are converted to Lite instead of resumed with Pro
    (a killed feature must never leave a job hanging). Never raises."""
    out = {"checked": 0, "resumed": 0, "used_lite": 0, "errors": []}
    try:
        flag_on = flags_mod.is_enabled("pro_wait")
    except Exception:  # noqa: BLE001 — a flag read must never kill the sweep
        flag_on = True
    for rec in list_waiting():
        out["checked"] += 1
        try:
            if not flag_on:
                ok, reason, _ = use_lite(rec["project_id"])
                if ok:
                    out["used_lite"] += 1
                else:
                    out["errors"].append(f"{rec['project_id']}: {reason}")
                continue
            ok, _reason, _ = resume_wait(rec["project_id"], actor="sweeper")
            if ok:
                out["resumed"] += 1
        except Exception as e:  # noqa: BLE001 — one bad job must never kill the sweep
            logger.exception("Pro wait sweep failed for %s.", rec.get("project_id"))
            out["errors"].append(f"{rec.get('project_id')}: {e}")
    return out


def _default_interval() -> float:
    """Sweeper tick: the env override exists so tests can use a few
    seconds instead of the 60s production default."""
    try:
        return float(os.environ.get("SHORTSAGE_PRO_WAIT_SWEEP_INTERVAL_SEC") or SWEEP_INTERVAL_SEC)
    except (TypeError, ValueError):
        return SWEEP_INTERVAL_SEC


def _loop(interval_seconds: float | None) -> None:
    while not _stop_event.is_set():
        interval = interval_seconds if interval_seconds is not None else _default_interval()
        _stop_event.wait(timeout=max(interval, 1))
        if _stop_event.is_set():
            break
        try:
            result = sweep_once()
            if result["resumed"] or result["used_lite"] or result["errors"]:
                logger.info("Pro wait sweep: %d checked, %d resumed, %d used Lite, %d errors.",
                            result["checked"], result["resumed"], result["used_lite"],
                            len(result["errors"]))
        except Exception:  # noqa: BLE001 — the daemon must never die
            logger.exception("Pro wait sweep loop failed.")


def ensure_started(interval_seconds: float | None = None) -> bool:
    """Start the sweeper daemon (once). ``interval_seconds`` overrides
    the default 60s — the test suite uses a few seconds. Returns
    False when disabled by env or already running."""
    global _started, _thread
    if not _sweep_enabled_env():
        return False
    with _lock:
        if _started:
            return False
        _stop_event.clear()
        _started = True
        thread = threading.Thread(
            target=_loop, args=(interval_seconds,), daemon=True,
            name="shortsage-pro-wait-sweeper",
        )
        thread.start()
        _thread = thread
        return True


def stop() -> None:
    """Stop the daemon (tests). Safe to call when never started."""
    global _started, _thread
    _stop_event.set()
    thread = _thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)
    with _lock:
        _started = False
        _thread = None
