"""User storage usage + quota enforcement (storage fix, 2026-11-22).

Two gaps this closes (both verified in code before building):
1. Per-plan ``storage_gb`` (Starter 2, Creator 10, Studio Pro 50,
   Enterprise 200 — lowered by user order 2026-11-22) existed in the
   plan catalogue but was NEVER enforced: only the per-file
   ``max_file_mb`` was checked on upload, so a user could keep
   uploading until the disk filled.
2. Retention expiry was recorded per project but nothing ever deleted
   an expired project (see :mod:`storage_sweep` for the sweeper).

Rules (server-side only, never trust the client):
- Usage is the REAL on-disk sum of a user's project-owned files:
  source upload + rendered clips + combined outputs + analysis file
  for each of their projects. It is computed live from disk on every
  call — never a cached counter — so it stays correct after project
  delete, clip delete, and combine without any bookkeeping.
- Only files under a project id that belongs to the user are counted.
  ``backend/data/demo/`` is never a project directory, so demo videos
  are never counted against anyone. Another user's files are never
  counted.
- A plan downgrade below current usage blocks NEW uploads with an
  honest message naming the limit and current usage, but never
  auto-deletes existing files (deletion only happens via the user's
  own delete or the retention sweeper).
- Anonymous/demo work (no user email) is not quota-checked — there
  is no account to charge it to.

Test override: functions accept ``roots`` (``{"uploads", "clips",
"combined", "analysis"}`` as Paths) so the suite can point them at
a temp dir. Without it, roots resolve lazily from the app modules
(``storage.LOCAL_ROOT``, ``render.CLIPS_DIR``,
``combine.COMBINED_DIR``, ``analysis.ANALYSIS_DIR``) — lazy so this
module never creates an import cycle (render/combine import it too).
"""
import os
import re
import shutil
from pathlib import Path

from . import plans as plans_mod
from . import projects as projects_mod

GB = 1024 ** 3

# Storage warning threshold (plans-spec §3): at 80% of the plan
# limit the server warns (flag + message in the usage dict) — the
# dashboard meter turns amber and the upload response carries the
# warning. At 100% uploads/renders are BLOCKED (check_upload_allowed
# below); the warning is the band before that, so a user is never
# surprised by the block.
STORAGE_WARNING_THRESHOLD = 0.80


def _warning_fields(usage_bytes: int, limit_bytes: int, plan_name: str) -> dict:
    """The 80% warning for a usage dict: True at/over 80% of the
    plan limit (and not over quota — over quota has its own block
    message, never a warning)."""
    if not limit_bytes:
        return {"storage_warning": False, "storage_warning_message": None}
    percent = 100.0 * usage_bytes / limit_bytes
    if usage_bytes > limit_bytes or percent < STORAGE_WARNING_THRESHOLD * 100:
        return {"storage_warning": False, "storage_warning_message": None}
    return {
        "storage_warning": True,
        "storage_warning_message": (
            f"You are using {human_bytes(usage_bytes)} of "
            f"{human_bytes(limit_bytes)} ({percent:.0f}%) of storage on the "
            f"{plan_name} plan. Delete old projects to free space, or "
            "upgrade your plan before you run out."
        ),
    }

# Project ids are server-generated uuids (or the "demo" seed). Anything
# else is rejected before it can steer a filesystem path.
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def human_bytes(n: int) -> str:
    """'2.0 GB', '150.5 KB' — the strings users and errors see."""
    n = int(n)
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} KB"
    if n < GB:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / GB:.2f} GB"


def _default_roots() -> dict:
    """The live roots, resolved lazily from the owning modules."""
    from . import analysis as analysis_mod
    from . import combine as combine_mod
    from . import render as render_mod
    from . import storage as storage_mod
    from . import thumbnails as thumbnails_mod

    return {
        "uploads": Path(storage_mod.LOCAL_ROOT),
        "clips": Path(render_mod.CLIPS_DIR),
        "combined": Path(combine_mod.COMBINED_DIR),
        "analysis": Path(analysis_mod.ANALYSIS_DIR),
        "thumbnails": Path(thumbnails_mod.THUMBNAILS_DIR),
    }


def _size_of(path: Path) -> int:
    try:
        if path.is_file() and not path.is_symlink():
            return path.stat().st_size
    except OSError:
        pass
    return 0


def _dir_size(path: Path) -> int:
    total = 0
    try:
        if not path.is_dir():
            return 0
        for p in path.rglob("*"):
            if p.is_file() and not p.is_symlink():
                try:
                    total += p.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total


def project_usage(project: dict, roots: dict | None = None) -> dict:
    """Real on-disk bytes owned by one project, broken down by kind."""
    roots = roots or _default_roots()
    project_id = project.get("id") or ""
    # Source video — via the storage backend (local disk today; R2
    # reports its own size when configured, so this stays honest).
    source_bytes = 0
    key = project.get("storage_key")
    if key:
        try:
            from . import storage as storage_mod

            source_bytes = int(storage_mod.get_storage().size(key))
        except Exception:
            source_bytes = 0
    # Rendered clips live under clips/<project_id>/; combined videos
    # are written into that same directory as combined_<id>.mp4/.srt,
    # so split them out by filename for an honest breakdown.
    clips_bytes = 0
    combined_bytes = 0
    clip_dir = Path(roots["clips"]) / project_id
    try:
        if clip_dir.is_dir():
            for p in clip_dir.rglob("*"):
                if not p.is_file() or p.is_symlink():
                    continue
                try:
                    n = p.stat().st_size
                except OSError:
                    continue
                if p.name.startswith("combined_"):
                    combined_bytes += n
                else:
                    clips_bytes += n
    except OSError:
        pass
    clips_bytes += _size_of(Path(roots["clips"]) / f"{project_id}.json")
    combined_bytes += _size_of(Path(roots["combined"]) / f"{project_id}.json")
    analysis_bytes = _size_of(Path(roots["analysis"]) / f"{project_id}.json")
    total = source_bytes + clips_bytes + combined_bytes + analysis_bytes
    return {
        "source_bytes": source_bytes,
        "clips_bytes": clips_bytes,
        "combined_bytes": combined_bytes,
        "analysis_bytes": analysis_bytes,
        "total_bytes": total,
    }


def compute_usage(user_email: str, plan=None, roots: dict | None = None) -> dict:
    """A user's storage usage against their plan limit.

    ``plan`` defaults to the user's effective plan (server-side
    subscription). The limit comes from the plan as it stands right
    now — an admin storage_gb edit takes effect immediately, with no
    server restart.

    Team-workspace projects are NOT counted here: their bytes live
    in the workspace total (compute_workspace_usage, against the
    workspace owner's plan). Counting them here too double-counted
    them in the creator's personal total. Personal-workspace
    projects ARE the user's own storage and stay in this total, as
    do legacy projects (workspace_id null). A project whose
    workspace no longer exists is treated as personal (included),
    so its bytes never vanish from the meter.
    """
    email = (user_email or "").strip().lower()
    if plan is None:
        from . import subscriptions as subscriptions_mod

        plan = subscriptions_mod.effective_plan(email)
    limit_bytes = int(plan.storage_gb) * GB
    all_projects = projects_mod.list_projects()
    # Distinct workspace ids in this list, with their kinds — one
    # store read per workspace, not per project.
    team_ws_ids: set[str] = set()
    ws_ids = {p.get("workspace_id") for p in all_projects if p.get("workspace_id")}
    if ws_ids:
        from . import workspaces as workspaces_mod

        for wid in ws_ids:
            ws = workspaces_mod.get_workspace(wid)
            if ws is not None and ws.get("kind") != "personal":
                team_ws_ids.add(wid)
    projects = []
    total = 0
    for p in all_projects:
        if (p.get("user_email") or "") != email:
            continue
        if p.get("workspace_id") in team_ws_ids:
            continue
        usage = project_usage(p, roots)
        total += usage["total_bytes"]
        projects.append({
            "project_id": p.get("id"),
            "name": p.get("name"),
            "expires_at": p.get("expires_at"),
            **usage,
        })
    projects.sort(key=lambda x: x["total_bytes"], reverse=True)
    # Brand kit (Phase 6): logos, fonts and intro/outro clips live
    # outside projects, so they are added separately — project_usage
    # must not count them.
    brand_bytes = 0
    try:
        from . import brandkit as brandkit_mod

        brand_bytes = int(brandkit_mod.brandkit_usage(email))
    except Exception:
        brand_bytes = 0
    total += brand_bytes
    return {
        "email": email,
        "plan_slug": plan.slug,
        "plan_name": plan.name,
        "usage_bytes": total,
        "limit_bytes": limit_bytes,
        "usage_gb": round(total / GB, 4),
        "limit_gb": int(plan.storage_gb),
        "percent_used": round(100.0 * total / limit_bytes, 2) if limit_bytes else (100.0 if total else 0.0),
        "over_quota": total > limit_bytes,
        **_warning_fields(total, limit_bytes, plan.name),
        "brandkit_bytes": brand_bytes,
        "projects": projects,
    }


def compute_workspace_usage(workspace_id: str, plan=None, roots: dict | None = None) -> dict:
    """A workspace's storage usage against the OWNER's plan limit.

    used_bytes is the live sum of stored files for all projects
    whose workspace_id is this workspace (source videos + clips +
    combined outputs + analysis), plus the workspace brand-kit
    files under brandkit/ws_<hash>/. Computed live from disk, never
    a cached counter — the same rule as compute_usage(). The admin
    storage overview is deliberately NOT changed here (OPEN §11.6):
    this helper never double-counts workspace files under both the
    creator and the owner."""
    from . import workspaces as workspaces_mod

    ws = workspaces_mod.get_workspace(workspace_id)
    owner = (ws or {}).get("owner_email") or ""
    if plan is None:
        from . import subscriptions as subscriptions_mod

        plan = subscriptions_mod.effective_plan(owner)
    limit_bytes = int(plan.storage_gb) * GB
    projects = []
    total = 0
    for p in projects_mod.list_projects():
        if p.get("workspace_id") != workspace_id:
            continue
        usage = project_usage(p, roots)
        total += usage["total_bytes"]
        projects.append({
            "project_id": p.get("id"),
            "name": p.get("name"),
            "expires_at": p.get("expires_at"),
            **usage,
        })
    projects.sort(key=lambda x: x["total_bytes"], reverse=True)
    brand_bytes = 0
    try:
        from . import brandkit as brandkit_mod

        brand_bytes = int(brandkit_mod.workspace_brandkit_usage(workspace_id))
    except Exception:
        brand_bytes = 0
    total += brand_bytes
    return {
        "workspace_id": workspace_id,
        "email": owner,
        "plan_slug": plan.slug,
        "plan_name": plan.name,
        "usage_bytes": total,
        "limit_bytes": limit_bytes,
        "usage_gb": round(total / GB, 4),
        "limit_gb": int(plan.storage_gb),
        "percent_used": round(100.0 * total / limit_bytes, 2) if limit_bytes else (100.0 if total else 0.0),
        "over_quota": total > limit_bytes,
        **_warning_fields(total, limit_bytes, plan.name),
        "brandkit_bytes": brand_bytes,
        "projects": projects,
    }


def check_upload_allowed(user_email: str, plan, new_file_bytes: int,
                         roots: dict | None = None) -> tuple[bool, str, dict]:
    """(allowed, message, usage) for a new file of ``new_file_bytes``.

    Rejects when usage + new file exceeds the plan limit. A user
    already over quota (e.g. after a downgrade) is blocked from new
    uploads but nothing of theirs is deleted.
    """
    usage = compute_usage(user_email, plan, roots)
    if usage["usage_bytes"] + int(new_file_bytes) <= usage["limit_bytes"]:
        return True, "OK", usage
    message = (
        f"Storage full: you are using {human_bytes(usage['usage_bytes'])} of "
        f"{human_bytes(usage['limit_bytes'])} on the {usage['plan_name']} plan. "
        f"This file needs {human_bytes(int(new_file_bytes))} more. "
        "Delete old projects to free space, then try again — or upgrade your plan. "
        "Deleting frees storage only; it never refunds credits already spent on processing."
    )
    return False, message, usage


def check_render_allowed(user_email: str | None, plan_slug: str,
                         roots: dict | None = None) -> tuple[bool, str]:
    """Gate for render/combine jobs (which write new clip files).

    Renders only add files, so the gate is: already at/over the limit
    means no new renders. No email (demo/anonymous work) is never
    gated — there is no account to charge it to.
    """
    if not user_email:
        return True, "OK"
    plan = plans_mod.get_plan(plan_slug or "starter")
    if plan is None:
        return True, "OK"
    allowed, message, _usage = check_upload_allowed(user_email, plan, 0, roots)
    return allowed, message


def delete_project_files(project_id: str, project: dict | None = None,
                         roots: dict | None = None) -> dict:
    """Delete every file owned by one project — and nothing else.

    Removes the source video (via the storage backend), the whole
    ``clips/<project_id>/`` directory, the clips record, the combined
    record and the analysis file. Missing files are skipped, never an
    error (a partially-deleted project still cleans up). Never touches
    ``demo/``, config JSONs, or any other project: every path is built
    from the project id, which must match the strict pattern above.
    """
    if not _PROJECT_ID_RE.match(project_id or ""):
        raise ValueError(f"Invalid project id: {project_id!r}.")
    roots = roots or _default_roots()
    deleted: list[str] = []
    missing: list[str] = []
    freed = 0

    # Source video via the storage backend. Size is read BEFORE the
    # delete so the freed bytes are real.
    key = (project or {}).get("storage_key")
    if key:
        try:
            from . import storage as storage_mod

            backend = storage_mod.get_storage()
            try:
                size_before = int(backend.size(key))
            except Exception:
                size_before = 0
            if backend.delete(key):
                deleted.append(f"source:{key}")
                freed += size_before
                # Remove the project's (now empty) upload directory —
                # leaving empty per-project dirs behind would pile up.
                # Only the project's own dir, only when empty.
                try:
                    if isinstance(backend, storage_mod.LocalStorage):
                        backend.path_for(key).parent.rmdir()
                except OSError:
                    pass
            else:
                missing.append(f"source:{key}")
        except Exception:
            missing.append(f"source:{key}")

    # Whole clips directory for this project (mp4s, srt/ass, combined
    # outputs, temp files). Resolve + containment check: the id regex
    # already forbids separators, this is belt-and-braces.
    clips_root = Path(roots["clips"]).resolve()
    clip_dir = (clips_root / project_id).resolve()
    if clip_dir == clips_root or clips_root not in clip_dir.parents:
        raise ValueError(f"Refusing to delete outside the clips directory: {clip_dir}.")
    if clip_dir.is_dir():
        freed += _dir_size(clip_dir)
        for p in sorted(clip_dir.rglob("*")):
            if p.is_file():
                deleted.append(f"clip:{p.name}")
        try:
            shutil.rmtree(clip_dir)
        except OSError:
            missing.append(f"clipdir:{project_id}")

    # Cached thumbnails for this project (thumbnails/<project_id>/).
    # Same containment check as the clips directory above. Callers
    # that supply their own roots (unit tests) may not include a
    # thumbnails root — then there is nothing to clean here.
    thumbs_root_raw = roots.get("thumbnails")
    if thumbs_root_raw:
        thumbs_root = Path(thumbs_root_raw).resolve()
        thumb_dir = (thumbs_root / project_id).resolve()
        if thumb_dir == thumbs_root or thumbs_root not in thumb_dir.parents:
            raise ValueError(f"Refusing to delete outside the thumbnails directory: {thumb_dir}.")
        if thumb_dir.is_dir():
            freed += _dir_size(thumb_dir)
            for p in sorted(thumb_dir.rglob("*")):
                if p.is_file():
                    deleted.append(f"thumbnail:{p.name}")
            try:
                shutil.rmtree(thumb_dir)
            except OSError:
                missing.append(f"thumbdir:{project_id}")

    # Per-project record files (tiny JSONs, but they are the project's).
    for label, path in (
        ("clips-record", Path(roots["clips"]) / f"{project_id}.json"),
        ("combined-record", Path(roots["combined"]) / f"{project_id}.json"),
        ("analysis", Path(roots["analysis"]) / f"{project_id}.json"),
    ):
        size = _size_of(path)
        if size or path.exists():
            try:
                path.unlink()
                deleted.append(f"{label}:{path.name}")
                freed += size
            except OSError:
                missing.append(f"{label}:{path.name}")
        else:
            missing.append(f"{label}:{path.name}")

    return {
        "project_id": project_id,
        "deleted": deleted,
        "missing": missing,
        "deleted_bytes": freed,
        "files_deleted": len(deleted),
    }
