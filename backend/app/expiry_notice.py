"""2-day auto-expiry notice (2026-11-25).

The retention sweeper (storage_sweep.py) already deletes expired
projects, but nobody was warned first. This module adds the advance
warning — nothing else. It does NOT change retention periods and
does NOT change what the sweeper deletes.

Single source of truth: the expiry used here is the project's stored
``expires_at`` — the exact value the sweeper reads — parsed with the
sweeper's own ``_parse_expiry``. Retention-per-plan math lives in
projects.create_project / set_retention (``expires_at`` =
created/changed time + retention_days); this module never recomputes
an expiry from a plan or a created_at, so it cannot drift from the
sweeper.

Warning rule: a project is warned ONCE when its expiry enters the
2-day window — ``now < expires_at <= now + 2 days`` — and never
again for that same expiry. The warning is recorded in
``expiry_notices.json`` (same data dir as the sweeper, env override
``SHORTSAGE_STORAGE_SWEEP_DATA_DIR``) keyed by project id + the exact
``expires_at`` warned for, so:
- a second sweep run does not re-warn (dedupe),
- extending retention (new ``expires_at``) re-arms the warning for
  the new expiry,
- a deleted project never gets warned again (stale rows pruned).

Delivery: an in-app notification (bell) via notifications.notify_user
with type ``"expiry"`` — which is in notifications.EMAIL_TYPES, so
the same call also attempts the email when SMTP is configured, and
records the honest email_status (``sent`` / ``skipped-no-smtp`` /
``failed``) on the notification row. A project with no owner email
gets no notice (there is nobody to address it to); nothing is ever
sent to an invented address. Permanent projects (``expires_at`` None)
are NEVER warned. Projects with a pending publish job are skipped
exactly like the sweeper skips deleting them — the clip is about to
be posted, so a deletion warning would be wrong.

Hook: storage_sweep.sweep() calls :func:`warn_due` first (dry runs
report ``would_warn`` and send/store nothing), then deletes the
expired ones as before. A warning failure never breaks the sweep.
"""
import json
import logging
import math
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import notifications as notifications_mod
from . import projects as projects_mod
from . import storage_sweep as sweep_mod

logger = logging.getLogger(__name__)

NOTICE_DAYS = 2
NOTICE_WINDOW = timedelta(days=NOTICE_DAYS)

NOTICES_PATH = sweep_mod.DATA_DIR / "expiry_notices.json"

_LOCK = threading.RLock()


# --- Countdown (display) ---------------------------------------------------
# Pure function of the stored expires_at — the same value the sweeper
# reads. The frontend mirrors these labels in lib/api.ts
# (expiryCountdown) from the same expires_at field.

def countdown(expires_at: str | None, now: datetime | None = None) -> dict:
    """Countdown to auto-deletion for one stored ``expires_at``.

    Returns {permanent, expired, expires_at, seconds_left,
    days_left, hours_left, label, urgency}. ``days_left`` / ``hours_left``
    are ceilings (48h exactly -> 2 days left; 90 min -> 2 hours left),
    so the label never claims more time than the user has.
    urgency: "none" (permanent / far off) | "soon" (in the 2-day
    window) | "urgent" (under 1 day left) | "expired".
    """
    now = now or datetime.now(timezone.utc)
    expiry = sweep_mod._parse_expiry(expires_at)
    if expiry is None:
        return {"permanent": True, "expired": False, "expires_at": None,
                "seconds_left": None, "days_left": None, "hours_left": None,
                "label": "Never auto-deletes", "urgency": "none"}
    seconds = (expiry - now).total_seconds()
    if seconds <= 0:
        return {"permanent": False, "expired": True,
                "expires_at": expiry.isoformat(), "seconds_left": 0,
                "days_left": 0, "hours_left": 0,
                "label": "Expired", "urgency": "expired"}
    days_left = math.ceil(seconds / 86400)
    hours_left = math.ceil(seconds / 3600)
    if days_left >= 2:
        label = f"Deletes in {days_left} days"
        urgency = "soon" if seconds <= NOTICE_WINDOW.total_seconds() else "none"
    elif seconds < 3600:
        label = "Expires in less than 1 hour"
        urgency = "urgent"
    elif hours_left >= 1:
        label = f"Expires in {hours_left} hour" + ("s" if hours_left != 1 else "")
        urgency = "urgent"
    return {"permanent": False, "expired": False,
            "expires_at": expiry.isoformat(),
            "seconds_left": int(seconds), "days_left": days_left,
            "hours_left": hours_left, "label": label, "urgency": urgency}


# --- Dedupe store ----------------------------------------------------------

def _load() -> dict:
    if NOTICES_PATH.exists():
        try:
            with open(NOTICES_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("warned"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"warned": {}}


def _save(store: dict) -> None:
    NOTICES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = NOTICES_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, NOTICES_PATH)


def was_warned(project_id: str, expires_at: str | None) -> bool:
    """True when this project was already warned for this exact expiry."""
    with _LOCK:
        row = _load().get("warned", {}).get(project_id or "")
    return bool(row and row.get("expires_at") == expires_at)


def _record_warned(project_id: str, expires_at: str, email_status: str | None) -> None:
    with _LOCK:
        store = _load()
        store["warned"][project_id] = {
            "expires_at": expires_at,
            "warned_at": datetime.now(timezone.utc).isoformat(),
            "email_status": email_status,
        }
        _save(store)


def _prune_stale() -> None:
    """Drop rows for projects that no longer exist (deleted projects
    must never be re-warned, and the file must not grow forever)."""
    with _LOCK:
        store = _load()
        live = {p.get("id") for p in projects_mod.list_projects()}
        kept = {pid: row for pid, row in store.get("warned", {}).items()
                if pid in live}
        if len(kept) != len(store.get("warned", {})):
            store["warned"] = kept
            _save(store)


# --- Finding + sending -----------------------------------------------------

def find_due_projects(now: datetime | None = None) -> list[dict]:
    """Projects whose expiry is inside the 2-day warning window,
    not yet warned for that expiry. Permanent, expired, no-owner,
    already-warned and pending-publish projects are excluded."""
    from . import publish_jobs as publish_jobs_mod

    now = now or datetime.now(timezone.utc)
    due = []
    for project in projects_mod.list_projects():
        expiry = sweep_mod._parse_expiry(project.get("expires_at"))
        if expiry is None:
            continue  # Permanent — never warned, never deleted.
        if not (now < expiry <= now + NOTICE_WINDOW):
            continue  # Too early, or already expired (deletion's job).
        if not (project.get("user_email") or "").strip():
            continue  # Nobody to address the notice to.
        if was_warned(project.get("id") or "", project.get("expires_at")):
            continue
        if publish_jobs_mod.has_pending_jobs_for_project(project.get("id") or ""):
            continue  # Same guard as the sweeper's delete skip.
        due.append(project)
    return due


def find_skipped_pending(now: datetime | None = None) -> list[dict]:
    """Due projects skipped only because a publish job is pending."""
    from . import publish_jobs as publish_jobs_mod

    now = now or datetime.now(timezone.utc)
    skipped = []
    for project in projects_mod.list_projects():
        expiry = sweep_mod._parse_expiry(project.get("expires_at"))
        if expiry is None or not (now < expiry <= now + NOTICE_WINDOW):
            continue
        if publish_jobs_mod.has_pending_jobs_for_project(project.get("id") or ""):
            skipped.append(project)
    return skipped


def warn_project(project: dict, now: datetime | None = None,
                 dry_run: bool = False) -> dict:
    """Warn one due project (in-app notice + email where configured).
    Dry run reports without notifying or recording. Never raises."""
    project_id = project.get("id") or ""
    name = project.get("name") or "Untitled project"
    email = (project.get("user_email") or "").strip().lower()
    expires_at = project.get("expires_at")
    cd = countdown(expires_at, now)
    expiry_date = cd["expires_at"] or ""
    title = f"Your project auto-deletes in {cd['days_left']} days" \
        if cd["days_left"] is not None and cd["days_left"] >= 2 else \
        "Your project auto-deletes within 24 hours"
    body = (
        f"Your project \"{name}\" and all its clips will be automatically "
        f"deleted on {expiry_date[:10]} ({cd['label'].lower()}). "
        f"Download any clips you want to keep, or extend the retention "
        f"period on the project page before then."
    )
    link = f"/dashboard/projects/{project_id}" if project_id else "/dashboard"
    if dry_run:
        return {"project_id": project_id, "name": name, "user_email": email,
                "expires_at": expires_at, "status": "would_warn",
                "label": cd["label"]}
    email_status: str | None = None
    try:
        row = notifications_mod.notify_user(email, "expiry", title, body, link)
        email_status = (row or {}).get("email_status")
    except Exception:  # noqa: BLE001 — a failed notice must never break the sweep
        logger.exception("Expiry notice failed for project %s", project_id)
    try:
        _record_warned(project_id, expires_at, email_status)
    except Exception:  # noqa: BLE001
        logger.exception("Could not record expiry notice for %s", project_id)
    return {"project_id": project_id, "name": name, "user_email": email,
            "expires_at": expires_at, "status": "warned",
            "label": cd["label"], "email_status": email_status}


def warn_due(now: datetime | None = None, dry_run: bool = False) -> dict:
    """Warn every due project. Returns {warned | would_warn,
    already_warned, skipped_pending_posts, errors}. Never raises."""
    now = now or datetime.now(timezone.utc)
    _prune_stale()
    due = find_due_projects(now)
    skipped = find_skipped_pending(now)
    out: dict = {
        "warned": [], "would_warn": [],
        "already_warned": 0,
        "skipped_pending_posts": [
            {"project_id": p.get("id"), "name": p.get("name"),
             "reason": "Has a pending scheduled or queued post — no deletion warning sent."}
            for p in skipped
        ],
        "errors": [],
    }
    # Count projects inside the window that were already warned, so a
    # second sweep run can prove it did not re-warn.
    for project in projects_mod.list_projects():
        expiry = sweep_mod._parse_expiry(project.get("expires_at"))
        if expiry is not None and now < expiry <= now + NOTICE_WINDOW \
                and was_warned(project.get("id") or "", project.get("expires_at")):
            out["already_warned"] += 1
    for project in due:
        try:
            result = warn_project(project, now=now, dry_run=dry_run)
            (out["would_warn"] if dry_run else out["warned"]).append(result)
        except Exception as e:  # noqa: BLE001 — one bad project must not stop the run
            logger.exception("Expiry warning failed for project %s", project.get("id"))
            out["errors"].append({"project_id": project.get("id"),
                                  "error": str(e)[:300]})
    return out
