"""Project store (Phase 2 — in-memory, lost on restart).

Local dev keeps projects in memory (Postgres is the production
source of truth, per docs/ARCHITECTURE.md). The upload pipeline in
Phase 2 is real: files land on the storage backend (local disk
today, R2 when configured — see storage.py), ffprobe validates them,
and the project carries the honest facts (duration, resolution,
size, storage backend, job id, status).

- every project has retention_days (nullable; null = Permanent) and
  expires_at (nullable; null = never auto-deleted),
- PATCH /api/projects/{id}/retention validates the chosen period against
  the owner's plan retention_options,
- DELETE /api/projects/{id} removes the project AND its stored source
  video immediately — the user can delete anytime.
"""
from datetime import datetime, timedelta, timezone

from .plans import get_plan

PROJECTS: dict[str, dict] = {}


def _expiry(retention_days: int | None) -> str | None:
    if retention_days is None:
        return None
    return (datetime.now(timezone.utc) + timedelta(days=retention_days)).isoformat()


def create_project(project_id: str, name: str, plan_slug: str, retention_days: int | None | str = "default", user_email: str | None = None) -> dict:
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
    return project


def list_projects() -> list[dict]:
    """All projects, newest first."""
    return sorted(PROJECTS.values(), key=lambda p: p.get("created_at") or "", reverse=True)


def update_project(project_id: str, name: str) -> dict | None:
    """Rename a project. Name is stripped and capped at 200 chars."""
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    clean = (name or "").strip()
    if not clean:
        raise ValueError("Project name cannot be empty.")
    project["name"] = clean[:200]
    return project


def attach_source(project_id: str, **fields: object) -> dict | None:
    """Record upload/probe facts on a project (storage key, job id,
    duration, resolution, ...). Only known fields are stored."""
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    allowed = {
        "storage_key", "storage_backend", "original_filename", "size_bytes",
        "mime", "duration_sec", "width", "height", "job_id",
        "language", "highlight_count", "has_transcript", "max_clip_sec",
    }
    for key, value in fields.items():
        if key in allowed:
            project[key] = value
    return project


def set_status(project_id: str, status: str) -> dict | None:
    """Project lifecycle: created -> uploaded -> ready (validated) /
    failed (bad file or too long). The dashboard shows this status."""
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    project["status"] = status
    return project


def get_project(project_id: str) -> dict | None:
    return PROJECTS.get(project_id)


def set_retention(project_id: str, retention_days: int | None) -> dict | None:
    project = PROJECTS.get(project_id)
    if project is None:
        return None
    plan = get_plan(project["plan_slug"])
    if plan is not None and retention_days not in plan.retention_options:
        raise ValueError(
            f"Retention {retention_days if retention_days is not None else 'Permanent'} is not available on the "
            f"{plan.name} plan. Allowed: "
            + ", ".join("Permanent" if o is None else f"{o} days" for o in plan.retention_options)
            + "."
        )
    project["retention_days"] = retention_days
    project["expires_at"] = _expiry(retention_days)
    return project


def delete_project(project_id: str) -> bool:
    return PROJECTS.pop(project_id, None) is not None


# Demo project so the dashboard project view is testable before Phase 2 uploads.
if "demo" not in PROJECTS:
    create_project("demo", "Demo project — my first long video", "creator")
