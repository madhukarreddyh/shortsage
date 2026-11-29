"""In-app + email notifications for ShortSage (bell).

What this is: every notification the user or the admin sees in the
bell comes from here, created server-side, stored in
``backend/data/notifications.json`` (env override
``SHORTSAGE_NOTIFICATIONS_DATA_DIR`` — the None-aware form).
The frontend only ever displays what this module stored; it never
creates a notification.

A notification is one row:
    {id, audience, type, title, body, link, read, created_at,
     email_status, email_error}
- audience is one user's email, or "admin" for the admin inbox.
  Broadcasts are FANNED OUT at send time: one row per recipient, so
  each user has their own read state. A user who registers after a
  broadcast does not get the old announcement (documented limit).
- type is one of: task, payment, refund, referral, plan, update,
  terms, beta, admin, expiry (2-day auto-deletion warning), support
  (support tickets + Business contact: created / replied / resolved).
- email_status is honest, always: "sent" | "skipped-no-smtp" |
  "failed" | "not-applicable". Email is attempted ONLY for types in
  EMAIL_TYPES (update, terms, refund, payment, beta, expiry) — a task or
  referral notice is in-app only and records "not-applicable".
  Admin rows are in-app only too (no admin email is stored
  server-side): "not-applicable".

Email: SMTP is currently NOT working (the user stopped SMTP work
2026-11-21 and the stored app password is wrong). The stored host +
user + wrong password make smtp_configured() True, so a send is
attempted and fails fast — email_status is "failed" in practice,
recorded honestly, never hidden, and the in-app notification is
always delivered anyway. If SMTP is ever unconfigured, the status
is "skipped-no-smtp" instead. When SMTP is configured later with a
working password, the same code path sends the mail — nothing else
has to change. A failed send never breaks the notification: notify
calls never raise.

Triggers (the one-line hook calls live where the event happens):
- refund success -> buyer + admin (main.py admin_refund_order)
- payment activation -> buyer (main.py payment_webhook); a payment
  that fails amount verification -> buyer (same handler)
- referral reward paid -> referrer + referee (main.py verify_email);
  upgrade bonus -> referrer (main.py admin_upgrade_bonus)
- a job reaching done / failed -> the job owner (progress.py
  mark_done / report_progress error branch — the single choke
  point for every worker)
- plan changed -> the user (main.py admin_set_user_plan /
  admin_cancel_user_plan)
- new release / new Terms / new beta feature -> the admin sends it
  with POST /api/admin/notifications/broadcast (that IS the trigger;
  TERMS_VERSION is a constant, so a terms update is announced by
  broadcasting it, not by bumping the constant)
"""
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("shortsage.notifications")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_NOTIFICATIONS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "notifications.json"

# Notification types that also attempt an email (when SMTP is set).
# "expiry" is the 2-day auto-deletion warning (expiry_notice.py):
# in-app bell row + email where the owner has email configured.
EMAIL_TYPES = {"update", "terms", "refund", "payment", "beta", "expiry"}

# email_status values (see module docstring — always honest).
EMAIL_SENT = "sent"
EMAIL_SKIPPED_NO_SMTP = "skipped-no-smtp"
EMAIL_FAILED = "failed"
EMAIL_NOT_APPLICABLE = "not-applicable"

MAX_NOTIFICATIONS_PER_USER = 500

_LOCK = threading.RLock()

# Job kinds -> plain-words title for the "task complete" notice.
_JOB_TITLES = {
    "upload": "Video checked",
    "analyze": "Analysis complete",
    "render": "Your clips are ready",
    "trim": "Clip trimmed",
    "combine": "Combined video ready",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _empty_store() -> dict:
    return {"notifications": []}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("notifications"), list):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _prune(store: dict) -> None:
    """Keep the newest N rows per audience so the file never grows
    without bound. Oldest rows go first."""
    kept: dict[str, list[dict]] = {}
    for row in sorted(store.get("notifications", []), key=lambda r: r.get("created_at") or ""):
        kept.setdefault(row.get("audience") or "", []).append(row)
    out: list[dict] = []
    for rows in kept.values():
        out.extend(rows[-MAX_NOTIFICATIONS_PER_USER:])
    store["notifications"] = sorted(out, key=lambda r: r.get("created_at") or "")


def _public(row: dict) -> dict:
    return {
        "id": row["id"],
        "audience": row.get("audience"),
        "type": row["type"],
        "title": row["title"],
        "body": row["body"],
        "link": row.get("link"),
        "read": bool(row.get("read")),
        "created_at": row["created_at"],
        "email_status": row.get("email_status", EMAIL_NOT_APPLICABLE),
    }


def _send_email(to: str, subject: str, body: str) -> tuple[str, str | None]:
    """Attempt the email for one notification. Returns
    (email_status, email_error). Never raises."""
    from . import email as email_mod

    try:
        if not email_mod.smtp_configured():
            return EMAIL_SKIPPED_NO_SMTP, "SMTP is not configured."
        email_mod.send_email(to, subject, body)
        return EMAIL_SENT, None
    except Exception as e:  # noqa: BLE001 — a failed email must never break the notification
        logger.warning("Notification email to %s failed: %s", to, e)
        return EMAIL_FAILED, str(e)[:200]


def _create(audience: str, ntype: str, title: str, body: str,
            link: str | None = None) -> dict | None:
    """Store one row (and email it when the type is email-eligible).
    Never raises — a notification must never break the action that
    triggered it."""
    audience = (audience or "").strip().lower()
    if not audience or not title:
        return None
    email_status = EMAIL_NOT_APPLICABLE
    email_error: str | None = None
    if ntype in EMAIL_TYPES and audience != "admin":
        email_status, email_error = _send_email(
            audience, f"[ShortSage] {title}", f"{title}\n\n{body}")
    row = {
        "id": f"ntf_{uuid.uuid4().hex[:12]}",
        "audience": audience,
        "type": ntype,
        "title": title,
        "body": body,
        "link": link,
        "read": False,
        "created_at": _now_iso(),
        "email_status": email_status,
        "email_error": email_error,
    }
    try:
        with _LOCK:
            store = _load()
            store["notifications"].append(row)
            _prune(store)
            _save(store)
    except Exception:  # noqa: BLE001 — storage failure must not break the caller
        logger.exception("Could not store notification for %s", audience)
        return None
    return _public(row)


def notify_user(email: str, ntype: str, title: str, body: str,
                link: str | None = None) -> dict | None:
    """One notification for one user. Never raises."""
    try:
        return _create(email, ntype, title, body, link)
    except Exception:  # noqa: BLE001 — see _create
        logger.exception("notify_user failed for %s", email)
        return None


def notify_admin(ntype: str, title: str, body: str,
                 link: str | None = None) -> dict | None:
    """One notification for the admin inbox (in-app only — no admin
    email is stored server-side, so email_status is not-applicable).
    Never raises."""
    try:
        return _create("admin", ntype, title, body, link)
    except Exception:  # noqa: BLE001 — see _create
        logger.exception("notify_admin failed")
        return None


def _all_user_emails() -> list[str]:
    """Every known user email (the subscriptions store is the local
    user registry — every user auto-provisions on first access).
    Never raises; an empty list means nobody to fan out to."""
    try:
        from . import subscriptions as subscriptions_mod

        return [str(r.get("email") or "").strip().lower()
                for r in subscriptions_mod.list_subscriptions()
                if r.get("email")]
    except Exception:  # noqa: BLE001 — fan-out must not break the broadcast call
        logger.exception("Could not list users for broadcast")
        return []


def _segment_emails(segment: str) -> list[str]:
    """Emails in one broadcast segment: "all" | "paid" | "free" |
    a single email address. Paid = any plan with a price above zero
    (Starter is free; Creator / Studio Pro / Enterprise are paid)."""
    segment = (segment or "all").strip().lower()
    if "@" in segment:
        return [segment]
    emails = _all_user_emails()
    if segment == "all":
        return emails
    try:
        from . import subscriptions as subscriptions_mod

        paid: list[str] = []
        free: list[str] = []
        for email in emails:
            plan = subscriptions_mod.effective_plan(email)
            (paid if (plan.price_monthly_inr_paise or 0) > 0 or (plan.price_monthly_usd_cents or 0) > 0 else free).append(email)
        return paid if segment == "paid" else free if segment == "free" else emails
    except Exception:  # noqa: BLE001
        logger.exception("Could not segment users for broadcast")
        return emails if segment == "all" else []


def notify_all(ntype: str, title: str, body: str, link: str | None = None,
               segment: str = "all") -> int:
    """Fan a broadcast out to every user in the segment — one row
    each, so every user has their own read state. Returns how many
    rows were created. Never raises."""
    count = 0
    for email in _segment_emails(segment):
        if _create(email, ntype, title, body, link) is not None:
            count += 1
    return count


def broadcast(audience: str, ntype: str, title: str, body: str,
              link: str | None = None) -> dict:
    """Admin broadcast: validate the audience, fan one row out per
    recipient, and report the delivery honestly — how many rows were
    created and how many emails were actually sent vs skipped (no
    SMTP) vs failed. Raises ValueError for a bad audience (the
    endpoint maps it to 422). This is also how a new release / new
    Terms version is announced — the broadcast IS the trigger."""
    audience = (audience or "").strip().lower()
    if "@" in audience:
        local, _, domain = audience.partition("@")
        if not local or "." not in domain or " " in audience:
            raise ValueError("Enter a valid email address for a single-user broadcast.")
        recipients = [audience]
    elif audience in ("all", "paid", "free"):
        recipients = _segment_emails(audience)
    else:
        raise ValueError("Audience must be 'all', 'paid', 'free' or one email address.")
    sent = skipped = failed = 0
    for email in recipients:
        row = _create(email, ntype, title, body, link)
        if row is None:
            continue
        status = row.get("email_status")
        if status == EMAIL_SENT:
            sent += 1
        elif status == EMAIL_SKIPPED_NO_SMTP:
            skipped += 1
        elif status == EMAIL_FAILED:
            failed += 1
    return {"recipients": len(recipients), "emails_sent": sent,
            "emails_skipped": skipped, "emails_failed": failed,
            "sent_to": recipients}


def list_for(email: str, limit: int = 100) -> list[dict]:
    """One user's inbox, newest first. Only their own rows — another
    user's notifications are never visible here."""
    email = (email or "").strip().lower()
    with _LOCK:
        rows = [r for r in _load().get("notifications", []) if r.get("audience") == email]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [_public(r) for r in rows[: max(1, min(limit, 200))]]


def list_admin(limit: int = 100) -> list[dict]:
    """The admin inbox, newest first."""
    with _LOCK:
        rows = [r for r in _load().get("notifications", []) if r.get("audience") == "admin"]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [_public(r) for r in rows[: max(1, min(limit, 200))]]


def unread_count(email: str) -> int:
    email = (email or "").strip().lower()
    with _LOCK:
        return sum(1 for r in _load().get("notifications", [])
                   if r.get("audience") == email and not r.get("read"))


def unread_count_admin() -> int:
    with _LOCK:
        return sum(1 for r in _load().get("notifications", [])
                   if r.get("audience") == "admin" and not r.get("read"))


def mark_read(notification_id: str, email: str) -> bool:
    """Mark ONE of the caller's own rows read. False when the row
    does not exist or belongs to someone else (never leaks which)."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        for row in store.get("notifications", []):
            if row.get("id") == notification_id and row.get("audience") == email:
                row["read"] = True
                _save(store)
                return True
    return False


def mark_read_admin(notification_id: str) -> bool:
    with _LOCK:
        store = _load()
        for row in store.get("notifications", []):
            if row.get("id") == notification_id and row.get("audience") == "admin":
                row["read"] = True
                _save(store)
                return True
    return False


def mark_all_read(email: str) -> int:
    """Mark the caller's whole inbox read. Returns how many changed."""
    email = (email or "").strip().lower()
    changed = 0
    with _LOCK:
        store = _load()
        for row in store.get("notifications", []):
            if row.get("audience") == email and not row.get("read"):
                row["read"] = True
                changed += 1
        if changed:
            _save(store)
    return changed


def mark_all_read_admin() -> int:
    changed = 0
    with _LOCK:
        store = _load()
        for row in store.get("notifications", []):
            if row.get("audience") == "admin" and not row.get("read"):
                row["read"] = True
                changed += 1
        if changed:
            _save(store)
    return changed


def notify_job_done(job: dict) -> dict | None:
    """'Task complete' for a job that reached done. Called from
    progress.mark_done — the single choke point for every worker.
    Demo jobs (advanced by hand) do not notify. Never raises."""
    try:
        email = (job.get("user_email") or "").strip().lower()
        if not email or job.get("demo"):
            return None
        kind = str(job.get("kind") or "upload")
        title = _JOB_TITLES.get(kind, "Task complete")
        video = (job.get("video_name") or "").strip()
        body = job.get("message") or title
        if video:
            body = f"{body} — {video}"
        project_id = job.get("project_id")
        link = f"/dashboard/projects/{project_id}" if project_id else "/dashboard"
        return notify_user(email, "task", title, body, link)
    except Exception:  # noqa: BLE001
        logger.exception("notify_job_done failed")
        return None


def notify_job_failed(job: dict) -> dict | None:
    """'Task failed' for a job that failed. Called from
    progress.report_progress's error branch. Never raises."""
    try:
        email = (job.get("user_email") or "").strip().lower()
        if not email or job.get("demo"):
            return None
        kind = str(job.get("kind") or "upload")
        title = f"{_JOB_TITLES.get(kind, 'Task')} failed"
        video = (job.get("video_name") or "").strip()
        body = (job.get("error") or job.get("message") or "Something went wrong.").strip()
        if video:
            body = f"{video}: {body}"
        project_id = job.get("project_id")
        link = f"/dashboard/projects/{project_id}" if project_id else "/dashboard"
        return notify_user(email, "task", title, body, link)
    except Exception:  # noqa: BLE001
        logger.exception("notify_job_failed failed")
        return None
