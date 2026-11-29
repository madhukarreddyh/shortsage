"""Project store (Phase 2 — durable since 2026-11-27).

Projects live in the Postgres ``projects`` table (via
``durable_store``) so they survive a backend restart; the
module-level ``PROJECTS`` dict stays as the in-process cache so
existing callers (including workspaces.py, which reads
``PROJECTS.values()`` directly) keep working unchanged. Every
public function loads the cache from the database on first use
and every mutation writes through to the database before it
returns:

- when the durable store is usable, a failed write-through
  RAISES (a project whose row never landed would vanish on
  restart — never a silent loss);
- when the store is not configured, or its DDL has not run yet,
  the module behaves exactly as before (in-memory only, with a
  loud warning log) so the app keeps working until the DDL lands;
- reads degrade gracefully: a failed database load logs and
  keeps whatever the cache already holds.

The ``data`` JSONB column holds the full project dict; the
top-level columns (owner_email, title, status) mirror the fields
other queries filter on. Clips + transcripts + highlights live
inside the project dict (and in their own stores) — moving the
project row is what makes them survive a restart.
"""
from datetime import datetime, timedelta, timezone
import logging

from . import durable_store as durable_store_mod
from .plans import get_plan

logger = logging.getLogger(__name__)

PROJECTS: dict[str, dict] = {}

# True once the cache has been loaded from the database this
# process (load_projects_from_db sets it; _reset_for_tests clears
# it). Loading is lazy — the first public call triggers it — so
# importing this module never blocks on the network.
_LOADED_FROM_DB = False


def _db_enabled() -> bool:
    """True when the durable store is fully usable right now."""
    try:
        return durable_store_mod.enabled()
    except Exception as e:  # noqa: BLE001 - a broken store check reads as disabled
        logger.warning("projects: durable store check failed: %s", e)
        return False


def _row_for(project: dict) -> dict:
    """The projects-table row for a project dict (full dict in
    ``data`` + mirrored filter columns)."""
    return {
        "id": project["id"],
        "owner_email": project.get("user_email"),
        "title": project.get("name"),
        "status": project.get("status"),
        "data": dict(project),
        "created_at": project.get("created_at"),
        "updated_at": project.get("created_at"),
    }


def _patch_for(project: dict) -> dict:
    """The update patch for a mutated project dict."""
    return {
        "owner_email": project.get("user_email"),
        "title": project.get("name"),
        "status": project.get("status"),
        "data": dict(project),
    }


def load_projects_from_db() -> int:
    """(Re)load the whole PROJECTS cache from the database (the
    database is the truth — local-only entries are dropped).
    Returns how many projects were loaded. No-op (0) when the
    store is not usable; a failed load logs and keeps the current
    cache. Called at backend startup (main.py) and lazily by
    _ensure_loaded()."""
    global _LOADED_FROM_DB
    if not _db_enabled():
        _LOADED_FROM_DB = True  # do not retry on every call
        return 0
    try:
        rows = durable_store_mod.list_projects(limit=1000)
    except Exception as e:  # noqa: BLE001 - reads degrade gracefully
        logger.warning("projects: loading projects from database failed: %s", e)
        _LOADED_FROM_DB = True
        return 0
    fresh = {}
    for row in rows:
        data = row.get("data") or {}
        if isinstance(data, dict) and data.get("id"):
            fresh[data["id"]] = dict(data)
    PROJECTS.clear()
    PROJECTS.update(fresh)
    _LOADED_FROM_DB = True
    return len(PROJECTS)


def _ensure_loaded() -> None:
    if not _LOADED_FROM_DB:
        load_projects_from_db()


def _write_through_create(project: dict) -> None:
    """Insert the project row. Raises on failure when the store is
    usable (fail loudly — never a silent loss). No-op when the
    store is not usable."""
    if not _db_enabled():
        return
    try:
        durable_store_mod.insert_project(_row_for(project))
    except durable_store_mod.DurableStoreNotReady as e:
        raise durable_store_mod.DurableStoreError(
            f"project {project['id']}: durable store not ready: {e}") from e


def _write_through_update(project: dict) -> None:
    """Update the project row after a mutation. Raises on failure
    when the store is usable. No-op when it is not."""
    if not _db_enabled():
        return
    try:
        durable_store_mod.update_project(project["id"], _patch_for(project))
    except durable_store_mod.DurableStoreNotReady as e:
        raise durable_store_mod.DurableStoreError(
            f"project {project['id']}: durable store not ready: {e}") from e


def _write_through_delete(project_id: str) -> None:
    """Delete the project row. Raises on failure when the store is
    usable. No-op when it is not."""
    if not _db_enabled():
        return
    try:
        durable_store_mod.delete_project(project_id)
    except durable_store_mod.DurableStoreNotReady as e:
        raise durable_store_mod.DurableStoreError(
            f"project {project_id}: durable store not ready: {e}") from e


def _reset_for_tests() -> None:
    """Test-only: clear the cache + the loaded flag so a test can
    drive load_projects_from_db() again. Does NOT touch the DB."""
    global _LOADED_FROM_DB
    PROJECTS.clear()
    _LOADED_FROM_DB = False


def _expiry(retention_days: int | None) -> str | None:
    if retention_days is None:
        return None
    return (datetime.now(timezone.utc) + timedelta(days=retention_days)).isoformat()


def create_project(project_id: str, name: str, plan_slug: str, retention_days: int | None | str = "default", user_email: str | None = None, workspace_id: str | None = None) -> dict:
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}")
    if retention_days == "default":
        chosen: int | None = plan.retention_days
    else:
        chosen = retention_days  # type: ignore[assignment]
    if chosen not in plan.retention_options:
        raise ValueError(
            f"Retention {chosen if chosen is not None else 'Permanent'} is not available on the "
            f"{plan.name} plan. Allowed: "
            + ", ".join("Permanent" if o is None else f"{o} days" for o in plan.retention_options)
            + "."
        )
    project = {
        "id": project_id,
        "name": name,
        "plan_slug": plan_slug,
        "user_email": (user_email or "").strip().lower() or None,
        "workspace_id": workspace_id,
        "status": "created",
        "original_filename": None,
        "duration_sec": None,
        "width": None,
        "height": None,
        "size_bytes": None,
        "mime": None,
        "storage_key": None,
        "storage_backend": None,
        "job_id": None,
        "retention_days": chosen,
        "expires_at": _expiry(chosen),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    PROJECTS[project_id] = project
    _write_through_create(project)
    return project


def list_projects() -> list[dict]:
    """All projects, newest first."""
    _ensure_loaded()
    return sorted(PROJECTS.values(), key=lambda p: p.get("created_at") or "", reverse=True)


def update_project(project_id: str, name: str) -> dict | None:
    """Rename a project. Name is stripped and capped at 200 chars."""
    _ensure_loaded()
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    clean = (name or "").strip()
    if not clean:
        raise ValueError("Project name cannot be empty.")
    project["name"] = clean[:200]
    _write_through_update(project)
    return project


def attach_source(project_id: str, **fields: object) -> dict | None:
    """Record upload/probe facts on a project (storage key, job id,
    duration, resolution, ...). Only known fields are stored."""
    _ensure_loaded()
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    allowed = {
        "storage_key", "storage_backend", "original_filename", "size_bytes",
        "mime", "duration_sec", "width", "height", "job_id",
        "language", "highlight_count", "has_transcript", "max_clip_sec",
        # Delete-source-after-render (plans-spec §3): the source file
        # was deleted after a successful render at the user's request;
        # clips + transcripts stay, and a re-render fails honestly
        # ("no stored source video") until a new source is uploaded.
        "source_deleted",
        # Recipes (docs/recipes-spec.md): the applied recipe slug and
        # the clean-up defaults it sets. Stored with the project so
        # the page can show them on reload.
        "recipe", "clean_remove_silence", "clean_remove_fillers",
        "clean_strength",
    }
    for key, value in fields.items():
        if key in allowed:
            project[key] = value
    _write_through_update(project)
    return project


def set_status(project_id: str, status: str) -> dict | None:
    """Project lifecycle: created -> uploaded -> ready (validated) /
    failed (bad file or too long). The dashboard shows this status."""
    _ensure_loaded()
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    project["status"] = status
    _write_through_update(project)
    return project


def get_project(project_id: str) -> dict | None:
    _ensure_loaded()
    return PROJECTS.get(project_id)


def set_retention(project_id: str, retention_days: int | None) -> dict | None:
    _ensure_loaded()
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    # A workspace project's retention validates against the OWNER's
    # plan (live), never the plan recorded at creation; a personal
    # project validates against its own stored plan, as before.
    plan = get_plan(project["plan_slug"])
    if project.get("workspace_id"):
        try:
            from . import subscriptions as subscriptions_mod
            from . import workspaces as workspaces_mod

            ws = workspaces_mod.get_workspace(project["workspace_id"])
            if ws is not None:
                plan = subscriptions_mod.effective_plan(ws["owner_email"])
        except Exception:
            pass
    if plan is not None and retention_days not in plan.retention_options:
        raise ValueError(
            f"Retention {retention_days if retention_days is not None else 'Permanent'} is not available on the "
            f"{plan.name} plan. Allowed: "
            + ", ".join("Permanent" if o is None else f"{o} days" for o in plan.retention_options)
            + "."
        )
    project["retention_days"] = retention_days
    project["expires_at"] = _expiry(retention_days)
    _write_through_update(project)
    return project


def delete_project(project_id: str) -> bool:
    _ensure_loaded()
    if project_id not in PROJECTS:
        return False
    # Database first: if the row cannot be deleted, the cache
    # stays intact and the failure is loud, not a silent loss.
    _write_through_delete(project_id)
    return PROJECTS.pop(project_id, None) is not None


# Demo project so the dashboard project view is testable before Phase 2 uploads.
# Only in-memory mode: when the durable store is configured the
# database is the truth and import must not seed a demo row into it.
if "demo" not in PROJECTS and not durable_store_mod.configured():
    create_project("demo", "Demo project — my first long video", "creator")
