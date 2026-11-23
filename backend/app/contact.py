"""Business / contact-form enquiries for ShortSage.

A visitor on a "contact" plan (Business) reaches /contact instead of
checkout. The form is public, server-validated and rate-limited
(POST /api/contact, "contact" rule in rate_limits.py). Submissions
are stored locally in ``backend/data/contact_submissions.json`` with
status ``new`` / ``replied``; the admin panel lists them and marks
them replied (GET/PATCH /api/admin/contact).

Email is best-effort and NEVER blocks the form: the submission is
saved and the success message is returned even when SMTP is not
configured or sending fails (standing rule — do not go fix SMTP).
When sending works, the admin gets an email at the admin login
address plus an in-app admin notification, so the enquiry is never
lost silently.
"""
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_CONTACT_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SUBMISSIONS_PATH = DATA_DIR / "contact_submissions.json"

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
MAX_MESSAGE_LEN = 2000

# Serialises load-append-save so two concurrent submissions cannot
# read the same rows and overwrite each other (lost submission).
_SAVE_LOCK = threading.RLock()


class ContactCreate(BaseModel):
    """One contact-form submission. plan_interest is a plan slug
    (e.g. "business") or a plan display name (e.g. "Business") —
    normalised to the plan's display name on save."""
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=254)
    company: str | None = Field(default=None, max_length=120)
    plan_interest: str = Field(default="Business", min_length=1, max_length=60)
    minutes_per_month: int | None = Field(default=None, ge=0, le=1000000)
    message: str = Field(min_length=10, max_length=MAX_MESSAGE_LEN)


class ContactSubmission(BaseModel):
    id: str
    name: str
    email: str
    company: str | None = None
    plan_interest: str
    minutes_per_month: int | None = None
    message: str
    status: str = "new"  # "new" | "replied"
    created_at: int
    replied_at: int | None = None


def _load() -> list[dict]:
    if SUBMISSIONS_PATH.exists():
        try:
            with open(SUBMISSIONS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []
    return []


def _save(rows: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Unique tmp name per save: a fixed ".tmp" suffix lets two
    # concurrent saves write the same temp file and corrupt each other.
    tmp = SUBMISSIONS_PATH.with_name(f".contact_submissions.{uuid.uuid4().hex}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2)
    os.replace(tmp, SUBMISSIONS_PATH)


def validate_create(body: ContactCreate) -> tuple[bool, str]:
    """Extra validation beyond pydantic (email shape)."""
    if not _EMAIL_RE.match(body.email.strip()):
        return False, "Enter a valid email address."
    if not body.name.strip():
        return False, "Enter your name."
    if not body.message.strip():
        return False, "Enter a message."
    return True, "OK"


def create_submission(body: ContactCreate) -> ContactSubmission:
    """Save a submission. Resolves plan_interest to the plan's
    display name when it matches a known plan slug or name."""
    plan_interest = body.plan_interest.strip()
    try:
        from . import plans as plans_mod

        for plan in plans_mod.load_all_plans():
            if plan_interest.lower() in (plan.slug.lower(), plan.name.lower()):
                plan_interest = plan.name
                break
    except Exception:  # noqa: BLE001 — a plan-store failure must not block the form
        pass
    row = ContactSubmission(
        id=uuid.uuid4().hex[:12],
        name=body.name.strip(),
        email=body.email.strip().lower(),
        company=(body.company or "").strip() or None,
        plan_interest=plan_interest,
        minutes_per_month=body.minutes_per_month,
        message=body.message.strip(),
        status="new",
        created_at=int(time.time()),
        replied_at=None,
    )
    with _SAVE_LOCK:
        rows = _load()
        rows.append(row.model_dump())
        _save(rows)
    return row


def list_submissions() -> list[ContactSubmission]:
    rows = _load()
    rows.sort(key=lambda r: r.get("created_at", 0), reverse=True)
    return [ContactSubmission(**r) for r in rows]


def mark_replied(submission_id: str) -> ContactSubmission | None:
    with _SAVE_LOCK:
        rows = _load()
        for row in rows:
            if row.get("id") == submission_id:
                row["status"] = "replied"
                row["replied_at"] = int(time.time())
                _save(rows)
                return ContactSubmission(**row)
    return None


def notify_admin_of_submission(sub: ContactSubmission) -> None:
    """Best-effort admin email + in-app notification. Never raises —
    a failed email must never break the contact form."""
    title = f"New Business enquiry from {sub.name} ({sub.plan_interest})"
    body = (
        f"Name: {sub.name}\nEmail: {sub.email}\n"
        f"Company/channel: {sub.company or '—'}\nPlan interest: {sub.plan_interest}\n"
        f"Approx. video minutes/month: {sub.minutes_per_month if sub.minutes_per_month is not None else '—'}\n\n"
        f"{sub.message}"
    )
    try:
        from . import notifications as notifications_mod

        notifications_mod.notify_admin("contact", title, body)
    except Exception:  # noqa: BLE001 — in-app notify must not break the form
        pass
    try:
        from . import admin_auth as admin_auth_mod
        from . import email as email_mod

        creds = admin_auth_mod._load()
        admin_email = (creds or {}).get("email") or ""
        if admin_email:
            email_mod.send_email(
                admin_email,
                f"[ShortSage] {title}",
                body + f"\n\nReply to {sub.email}. Mark it replied in /handrika/contact.",
            )
    except Exception:  # noqa: BLE001 — SMTP not configured / send failed: form still succeeds
        pass
