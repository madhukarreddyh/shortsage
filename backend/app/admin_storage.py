"""Admin storage overview (Part 4 of the admin-panel bundle,
2026-11-23).

One read-only endpoint's worth of logic: system-wide storage, live.

- Totals and every per-user row are computed LIVE from disk on every
  call via :func:`storage_usage.compute_usage` — no cached numbers,
  no stored totals. A project added or deleted moves the numbers on
  the very next call, because the computation re-reads the disk.
- Users are enumerated from the local subscription records PLUS any
  project owner found in the project list, so no user with files on
  disk is missed. Every row corresponds to a real user/record —
  nothing is invented. A project owner with no subscription record
  is reported on their effective plan (Starter, auto-provisioned by
  the same call ``/api/me/storage`` already makes).
- Sweeper settings + last sweep come from the existing sweep module
  and the existing admin audit log — reused, never duplicated. The
  last sweep is the newest audit row for a sweep run or a
  sweeper-deleted project; ``null`` when no sweep has ever run (the
  daemon only writes per-project rows when it actually deletes
  something, and the manual endpoint writes one row per run).

Read-only: this module writes nothing and logs no audit rows.
"""
from . import admin_audit as admin_audit_mod
from . import projects as projects_mod
from . import storage_sweep as storage_sweep_mod
from . import storage_usage as storage_usage_mod
from . import subscriptions as subscriptions_mod

GB = 1024 ** 3

# Audit events that prove a sweep happened. The manual endpoint logs
# "storage_sweep_run" once per run; the daemon logs
# "storage_sweep_deleted" once per project it deletes.
_SWEEP_EVENTS = ("storage_sweep_run", "storage_sweep_deleted")


def _last_sweep() -> dict | None:
    """Newest sweep evidence from the admin audit log, or None."""
    for row in admin_audit_mod.list_audit(limit=100):
        if row.get("event") in _SWEEP_EVENTS:
            return {
                "at": row.get("at") or None,
                "ts": row.get("ts") or None,
                "event": row.get("event"),
                "detail": row.get("detail") or "",
            }
    return None


def storage_overview() -> dict:
    """Live system-wide storage overview (see module docstring)."""
    emails: set[str] = set()
    for rec in subscriptions_mod.list_subscriptions():
        email = (rec.get("email") or "").strip().lower()
        if email:
            emails.add(email)
    for project in projects_mod.list_projects():
        owner = (project.get("user_email") or "").strip().lower()
        if owner:
            emails.add(owner)

    users: list[dict] = []
    total_used = 0
    total_limit = 0
    full_count = 0
    for email in sorted(emails):
        # Live from disk, every call — never a cached counter.
        usage = storage_usage_mod.compute_usage(email)
        used = int(usage["usage_bytes"])
        limit = int(usage["limit_bytes"])
        storage_full = used >= limit
        total_used += used
        total_limit += limit
        if storage_full:
            full_count += 1
        users.append({
            "email": email,
            "plan_slug": usage["plan_slug"],
            "plan_name": usage["plan_name"],
            "used_bytes": used,
            "limit_bytes": limit,
            "percent_used": usage["percent_used"],
            "storage_full": storage_full,
            "project_count": len(usage["projects"]),
        })
    users.sort(key=lambda u: u["used_bytes"], reverse=True)

    return {
        "total_used_bytes": total_used,
        "total_limit_bytes": total_limit,
        "total_percent_used": (
            round(100.0 * total_used / total_limit, 2) if total_limit
            else (100.0 if total_used else 0.0)
        ),
        "user_count": len(users),
        "storage_full_count": full_count,
        "users": users,
        "sweeper": storage_sweep_mod.get_settings(),
        "last_sweep": _last_sweep(),
    }
