"""Auto-delete sweeper for expired project retention (storage fix,
2026-11-22).

Retention was recorded per project (``projects.expires_at``) but
nothing ever acted on it — expired projects and their files piled up
forever. This module closes that gap:

- :func:`sweep` finds projects whose ``expires_at`` has passed and
  deletes the project record AND all its files (via
  :func:`storage_usage.delete_project_files` — source, clips,
  combined, analysis), writing one audit row per deleted project
  (actor ``system``) to the admin audit log.
- ``retention_days: null`` (Permanent) has ``expires_at: null`` and is
  NEVER swept. An unparseable expiry is skipped, never deleted.
- Never deletes by scanning directories: only files owned by an
  expired project record are removed. ``backend/data/demo/``,
  watermark, config JSONs and other users' files are never touched.
- A partially-deleted project (some files already missing) still has
  its record removed; missing files are reported, not fatal.

Runs two ways:
1. A daemon thread (:func:`ensure_started`, same pattern as
   ``queue._worker``) that sweeps on a schedule — interval is an admin
   setting (``interval_hours``, default 24), re-read every loop.
   Disabled entirely when ``SHORTSAGE_STORAGE_SWEEP_ENABLED`` is
   ``0``/``false`` (the test suite runs with it off).
2. ``POST /api/admin/storage/sweep`` (admin-token only) with
   ``?dry_run=true`` reporting what WOULD be deleted without deleting
   anything.

Every run first warns (expiry_notice.warn_due) projects whose expiry
enters the 2-day window — in-app notice + email where configured,
once per expiry — then deletes the expired ones. A dry run reports
``would_warn`` and warns nobody.

Settings live in ``backend/data/storage_settings.json`` (env override
``SHORTSAGE_STORAGE_SWEEP_DATA_DIR`` for tests, None-aware form).
"""
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import admin_audit as admin_audit_mod
from . import projects as projects_mod
from . import storage_usage as storage_usage_mod

logger = logging.getLogger(__name__)

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_STORAGE_SWEEP_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = DATA_DIR / "storage_settings.json"

DEFAULT_SETTINGS = {"enabled": True, "interval_hours": 24}
MIN_INTERVAL_HOURS = 1
MAX_INTERVAL_HOURS = 168  # one week


def get_settings() -> dict:
    """Sweeper settings (defaults when the file is missing/broken)."""
    try:
        raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return dict(DEFAULT_SETTINGS)
        enabled = raw.get("enabled", True)
        interval = raw.get("interval_hours", 24)
        return {
            "enabled": bool(enabled),
            "interval_hours": int(interval) if isinstance(interval, int) else 24,
        }
    except (OSError, ValueError, TypeError):
        return dict(DEFAULT_SETTINGS)


def update_settings(patch: dict) -> dict:
    """Validate + save sweeper settings. Raises ValueError on bad input."""
    current = get_settings()
    if "enabled" in patch:
        if not isinstance(patch["enabled"], bool):
            raise ValueError("enabled must be true or false.")
        current["enabled"] = patch["enabled"]
    if "interval_hours" in patch:
        interval = patch["interval_hours"]
        if not isinstance(interval, int) or isinstance(interval, bool):
            raise ValueError("interval_hours must be a whole number of hours.")
        if not MIN_INTERVAL_HOURS <= interval <= MAX_INTERVAL_HOURS:
            raise ValueError(
                f"interval_hours must be between {MIN_INTERVAL_HOURS} and {MAX_INTERVAL_HOURS}."
            )
        current["interval_hours"] = interval
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)
    return dict(current)


def _parse_expiry(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def find_expired_projects(now: datetime | None = None) -> list[dict]:
    """Projects whose retention expiry has passed (Permanent excluded).
    A project with a pending publish job (scheduled / queued /
    uploading / processing) is NEVER returned here — deleting it
    would destroy a clip that is about to be posted."""
    from . import publish_jobs as publish_jobs_mod

    now = now or datetime.now(timezone.utc)
    expired = []
    for project in projects_mod.list_projects():
        expiry = _parse_expiry(project.get("expires_at"))
        if expiry is not None and expiry <= now:
            if publish_jobs_mod.has_pending_jobs_for_project(project.get("id") or ""):
                continue
            expired.append(project)
    return expired


def find_skipped_projects(now: datetime | None = None) -> list[dict]:
    """Expired projects the sweeper will NOT delete because they have
    a pending publish job (reported so the admin can see them)."""
    from . import publish_jobs as publish_jobs_mod

    now = now or datetime.now(timezone.utc)
    skipped = []
    for project in projects_mod.list_projects():
        expiry = _parse_expiry(project.get("expires_at"))
        if expiry is not None and expiry <= now:
            if publish_jobs_mod.has_pending_jobs_for_project(project.get("id") or ""):
                skipped.append(project)
    return skipped


def sweep_project(project: dict, dry_run: bool = False,
                  roots: dict | None = None) -> dict:
    """Delete one expired project (record + files) or, for a dry run,
    report what would be deleted. Returns a result dict."""
    project_id = project.get("id") or ""
    if dry_run:
        usage = storage_usage_mod.project_usage(project, roots)
        return {
            "project_id": project_id,
            "name": project.get("name"),
            "user_email": project.get("user_email"),
            "expires_at": project.get("expires_at"),
            "status": "would_delete",
            "bytes_would_free": usage["total_bytes"],
        }
    result = storage_usage_mod.delete_project_files(project_id, project, roots)
    projects_mod.delete_project(project_id)
    admin_audit_mod.log_admin_event(
        "storage_sweep_deleted",
        f"Sweeper deleted expired project {project_id} "
        f"({project.get('name') or ''}) owned by {project.get('user_email') or 'unknown'}; "
        f"freed {result['deleted_bytes']} bytes in {result['files_deleted']} files.",
        "system",
    )
    return {
        "project_id": project_id,
        "name": project.get("name"),
        "user_email": project.get("user_email"),
        "expires_at": project.get("expires_at"),
        "status": "deleted",
        "bytes_freed": result["deleted_bytes"],
        "files_deleted": result["files_deleted"],
    }


def sweep(dry_run: bool = False, now: datetime | None = None,
          roots: dict | None = None) -> dict:
    """Sweep all expired projects. Warns first (2-day notice, once per
    expiry — see expiry_notice), then deletes. Never raises for one
    bad project — the error is recorded and the sweep continues."""
    from . import expiry_notice as expiry_notice_mod

    checked = len(projects_mod.list_projects())
    try:
        warnings = expiry_notice_mod.warn_due(now=now, dry_run=dry_run)
    except Exception:  # noqa: BLE001 — a failed warning run must never block deletion
        logger.exception("Expiry warning run failed; continuing with sweep.")
        warnings = {"warned": [], "would_warn": [], "already_warned": 0,
                    "skipped_pending_posts": [], "errors": [{"error": "warning run failed"}]}
    expired = find_expired_projects(now)
    skipped = find_skipped_projects(now)
    out: dict = {
        "dry_run": dry_run,
        "checked": checked,
        "warned": warnings.get("warned", []),
        "would_warn": warnings.get("would_warn", []),
        "already_warned": warnings.get("already_warned", 0),
        "warn_skipped_pending_posts": warnings.get("skipped_pending_posts", []),
        "warn_errors": warnings.get("errors", []),
        "expired": len(expired),
        "skipped_pending_posts": [
            {"project_id": p.get("id"), "name": p.get("name"),
             "reason": "Has a pending scheduled or queued post — the clip is kept until the post runs."}
            for p in skipped
        ],
        "deleted": [],
        "would_delete": [],
        "bytes_freed": 0,
        "errors": [],
    }
    for project in expired:
        try:
            result = sweep_project(project, dry_run=dry_run, roots=roots)
            if dry_run:
                out["would_delete"].append(result)
            else:
                out["deleted"].append(result)
                out["bytes_freed"] += result.get("bytes_freed", 0)
        except Exception as e:  # noqa: BLE001 — one bad project must not stop the sweep
            logger.exception("Storage sweep failed for project %s", project.get("id"))
            out["errors"].append({
                "project_id": project.get("id"),
                "error": str(e)[:300],
            })
    return out


# --- Daemon thread (same pattern as queue._worker) -------------------------

_started = False
_lock = threading.Lock()
_stop_event = threading.Event()
_thread: threading.Thread | None = None


def _sweep_enabled_env() -> bool:
    return os.environ.get("SHORTSAGE_STORAGE_SWEEP_ENABLED", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _loop(interval_seconds: float | None) -> None:
    while not _stop_event.is_set():
        if interval_seconds is None:
            try:
                interval = float(get_settings().get("interval_hours", 24)) * 3600
            except (TypeError, ValueError):
                interval = 24 * 3600
        else:
            interval = interval_seconds
        # Sleep first: no catch-up sweep at boot (projects are
        # in-memory, so a fresh boot has nothing expired yet).
        _stop_event.wait(timeout=max(interval, 1))
        if _stop_event.is_set():
            break
        try:
            if get_settings().get("enabled", True):
                result = sweep()
                if result["deleted"] or result["errors"]:
                    logger.info(
                        "Storage sweep: %d deleted, %d errors, %d bytes freed.",
                        len(result["deleted"]), len(result["errors"]), result["bytes_freed"],
                    )
        except Exception:  # noqa: BLE001 — the daemon must never die
            logger.exception("Storage sweep loop failed.")


def ensure_started(interval_seconds: float | None = None) -> bool:
    """Start the sweeper daemon (once). ``interval_seconds`` overrides
    the settings interval — the test suite uses a few seconds.
    Returns False when disabled by env (tests) or already running."""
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
            name="shortsage-storage-sweeper",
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
    _stop_event.clear()
