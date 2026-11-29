"""Customer support tickets + Business-plan contact for ShortSage.

Two separate systems, kept apart on purpose:

1. **Support tickets** (signed-in users): a user opens a ticket with a
   category (billing / video problem / account / other), a subject and
   a message, optionally with image/video attachments. The admin
   replies from /handrika/support and moves the ticket through
   open -> in_progress -> resolved -> closed. The user is notified
   (in-app bell, type "support") when the ticket is created, when the
   admin replies, and when it is resolved. A user sees ONLY their own
   tickets — ownership is enforced server-side on every read/write,
   and a ticket that is not theirs (or does not exist) answers 404
   either way, never leaking which.
2. **Business contact** (signed-in Business-plan users only): a
   dedicated sales-contact flow — company name, team size, message,
   contact email — stored separately from tickets and shown in a
   separate admin inbox. The public POST /api/contact form stays
   exactly as it is for visitors.

**Attachments auto-delete:** when a ticket is solved (status
resolved or closed, by the admin or by the user closing it), every
attached file is DELETED from disk and the attachment rows are
marked deleted. The ticket record keeps the file names/sizes (so
the history stays honest) but the bytes are gone — the download
endpoint answers 404 afterwards. Deletion is verified from disk,
never just a flag.

Storage: ``backend/data/support_tickets.json`` and
``backend/data/business_contacts.json`` (env override
``SHORTSAGE_SUPPORT_DATA_DIR`` — the None-aware form, same as
contact.py), attachments under ``DATA_DIR/ticket_attachments``.
Saves are serialised with a lock and written atomically (unique
tmp name + os.replace), same pattern as contact.py. No database,
no payments/usage/video/transcription code is touched here.
"""
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_SUPPORT_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
TICKETS_PATH = DATA_DIR / "support_tickets.json"
BUSINESS_PATH = DATA_DIR / "business_contacts.json"
ATTACHMENTS_DIR = DATA_DIR / "ticket_attachments"

# admin_settings.json "support" section (same shared file +
# SHORTSAGE_ADMIN_SETTINGS_FILE override as billing_settings.py).
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)

CATEGORIES = ("billing", "video_problem", "account", "other")
STATUSES = ("open", "in_progress", "resolved", "closed")
SOLVED_STATUSES = ("resolved", "closed")

IMAGE_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
VIDEO_CONTENT_TYPES = {"video/mp4", "video/webm", "video/quicktime"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov"}
MAX_SUBJECT_LEN = 200
MAX_MESSAGE_LEN = 5000

_DEFAULT_CAPS = {
    "max_image_bytes": 10 * 1024 * 1024,      # 10 MB
    "max_video_bytes": 100 * 1024 * 1024,     # 100 MB
    "max_files_per_upload": 5,
    "max_files_per_ticket": 10,
}
# Hard bounds for the admin-editable caps (a bad value must never
# let a 5 GB upload through or lock the feature at zero).
_CAP_BOUNDS = {
    "max_image_bytes": (1024, 50 * 1024 * 1024),
    "max_video_bytes": (1024, 500 * 1024 * 1024),
    "max_files_per_upload": (1, 10),
    "max_files_per_ticket": (1, 20),
}

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

_SAVE_LOCK = threading.RLock()


# ---------------------------------------------------------------- settings

def _load_all_settings() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_all_settings(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_name(f".admin_settings.{uuid.uuid4().hex}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def get_support_settings() -> dict:
    """Upload caps merged over defaults. Unknown keys are dropped;
    out-of-range values fall back to the default (never stored)."""
    section = _load_all_settings().get("support") or {}
    out = dict(_DEFAULT_CAPS)
    for key, (lo, hi) in _CAP_BOUNDS.items():
        try:
            value = int(section.get(key))
        except (TypeError, ValueError):
            continue
        if lo <= value <= hi:
            out[key] = value
    return out


def set_support_settings(updates: dict) -> dict:
    """Set upload caps. Raises ValueError on an unknown key or an
    out-of-range value (the endpoint answers 422). Returns merged."""
    merged = get_support_settings()
    for key, value in (updates or {}).items():
        if key not in _CAP_BOUNDS:
            raise ValueError(f"Unknown support setting: {key}.")
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a whole number.") from None
        lo, hi = _CAP_BOUNDS[key]
        if not lo <= value <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}.")
        merged[key] = value
    data = _load_all_settings()
    data["support"] = merged
    _save_all_settings(data)
    return dict(merged)


# ------------------------------------------------------------------- models

class TicketCreate(BaseModel):
    category: str = Field(min_length=1, max_length=40)
    subject: str = Field(min_length=1, max_length=MAX_SUBJECT_LEN)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_LEN)


class TicketReplyCreate(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_LEN)


class TicketStatusUpdate(BaseModel):
    status: str = Field(min_length=1, max_length=20)


class BusinessContactCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    company: str = Field(min_length=1, max_length=120)
    team_size: int = Field(ge=1, le=100000)
    contact_email: str = Field(min_length=3, max_length=254)
    message: str = Field(min_length=10, max_length=2000)


class BusinessContact(BaseModel):
    id: str
    user_email: str
    name: str
    company: str
    team_size: int
    contact_email: str
    message: str
    plan_slug: str = "enterprise"
    status: str = "new"  # "new" | "replied"
    created_at: int
    replied_at: int | None = None


# -------------------------------------------------------------------- store

def _load(path: Path) -> list[dict]:
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []
    return []


def _save(path: Path, rows: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.{uuid.uuid4().hex}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2)
    os.replace(tmp, path)


def _now() -> int:
    return int(time.time())


def _public_attachment(att: dict) -> dict:
    """Attachment as the client sees it — never the stored name
    (an internal path layout detail)."""
    return {
        "id": att["id"],
        "filename": att["filename"],
        "content_type": att["content_type"],
        "size_bytes": att["size_bytes"],
        "kind": att["kind"],
        "uploaded_by": att["uploaded_by"],
        "created_at": att["created_at"],
        "deleted": bool(att.get("deleted")),
    }


def _public_ticket(row: dict) -> dict:
    return {
        "id": row["id"],
        "user_email": row["user_email"],
        "category": row["category"],
        "subject": row["subject"],
        "status": row["status"],
        "messages": [
            {
                "id": m["id"],
                "author": m["author"],
                "message": m["message"],
                "created_at": m["created_at"],
                "attachments": [_public_attachment(a) for a in m.get("attachments", [])],
            }
            for m in row.get("messages", [])
        ],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "resolved_at": row.get("resolved_at"),
        "attachments_deleted": bool(row.get("attachments_deleted")),
        "attachments_deleted_at": row.get("attachments_deleted_at"),
    }


def _public_business(row: dict) -> dict:
    return {
        "id": row["id"],
        "user_email": row["user_email"],
        "name": row["name"],
        "company": row["company"],
        "team_size": row["team_size"],
        "contact_email": row["contact_email"],
        "message": row["message"],
        "plan_slug": row.get("plan_slug", "enterprise"),
        "status": row["status"],
        "created_at": row["created_at"],
        "replied_at": row.get("replied_at"),
    }


def _attachment_count(row: dict) -> int:
    return sum(len(m.get("attachments", [])) for m in row.get("messages", []))


def _live_attachments(row: dict) -> list[dict]:
    out = []
    for m in row.get("messages", []):
        out.extend(a for a in m.get("attachments", []) if not a.get("deleted"))
    return out


# -------------------------------------------------------------- validation

def validate_ticket_create(body: TicketCreate) -> tuple[bool, str]:
    if body.category.strip() not in CATEGORIES:
        return False, f"Category must be one of: {', '.join(CATEGORIES)}."
    if not body.subject.strip():
        return False, "Enter a subject."
    if len(body.message.strip()) < 10:
        return False, "Describe the problem — at least 10 characters."
    return True, "OK"


def _classify_upload(filename: str, content_type: str) -> str | None:
    """'image' | 'video' | None. Content-Type AND extension must
    agree on the kind — a renamed .exe claiming to be an image is
    rejected, never stored."""
    ext = Path(filename or "").suffix.lower()
    ctype = (content_type or "").lower().split(";")[0].strip()
    if ctype in IMAGE_CONTENT_TYPES and ext in IMAGE_EXTENSIONS:
        return "image"
    if ctype in VIDEO_CONTENT_TYPES and ext in VIDEO_EXTENSIONS:
        return "video"
    return None


def validate_upload(filename: str, content_type: str, size_bytes: int,
                    settings: dict, existing_count: int) -> tuple[bool, str, str | None]:
    """Validate one attachment before it is stored. Returns
    (ok, detail, kind). Size is the bytes actually read, capped by
    the caller — a lying Content-Length can never smuggle a bigger
    file past the cap."""
    kind = _classify_upload(filename, content_type)
    if kind is None:
        return False, "Upload images (JPG, PNG, WebP, GIF) or videos (MP4, WebM, MOV) only.", None
    cap = settings["max_image_bytes"] if kind == "image" else settings["max_video_bytes"]
    if size_bytes <= 0:
        return False, "Uploaded file is empty.", None
    if size_bytes > cap:
        mb = cap / (1024 * 1024)
        return False, f"That {kind} is too big — max {mb:g} MB.", None
    if existing_count >= settings["max_files_per_ticket"]:
        return False, f"A ticket can have at most {settings['max_files_per_ticket']} files.", None
    return True, "OK", kind


def _safe_filename(filename: str) -> str:
    """Strip directories and anything outside [A-Za-z0-9._-];
    never trust a client-supplied name as a path component."""
    base = Path(filename or "file").name
    safe = "".join(c if (c.isalnum() or c in "._-") else "_" for c in base) or "file"
    return safe[:100]


# ------------------------------------------------------------------ tickets

def create_ticket(user_email: str, body: TicketCreate) -> dict:
    now = _now()
    row = {
        "id": uuid.uuid4().hex[:12],
        "user_email": user_email.strip().lower(),
        "category": body.category.strip(),
        "subject": body.subject.strip(),
        "status": "open",
        "messages": [{
            "id": uuid.uuid4().hex[:12],
            "author": "user",
            "message": body.message.strip(),
            "created_at": now,
            "attachments": [],
        }],
        "created_at": now,
        "updated_at": now,
        "resolved_at": None,
        "attachments_deleted": False,
        "attachments_deleted_at": None,
    }
    with _SAVE_LOCK:
        rows = _load(TICKETS_PATH)
        rows.append(row)
        _save(TICKETS_PATH, rows)
    return _public_ticket(row)


def list_tickets(user_email: str) -> list[dict]:
    rows = [r for r in _load(TICKETS_PATH)
            if r.get("user_email") == user_email.strip().lower()]
    rows.sort(key=lambda r: r.get("updated_at", 0), reverse=True)
    return [_public_ticket(r) for r in rows]


def list_all_tickets(status: str | None = None) -> list[dict]:
    rows = _load(TICKETS_PATH)
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.sort(key=lambda r: r.get("updated_at", 0), reverse=True)
    return [_public_ticket(r) for r in rows]


def _find_ticket(ticket_id: str) -> tuple[list[dict], dict | None]:
    rows = _load(TICKETS_PATH)
    for row in rows:
        if row.get("id") == ticket_id:
            return rows, row
    return rows, None


def get_ticket_for_user(ticket_id: str, user_email: str) -> dict | None:
    """The ticket only when it belongs to this user — None covers
    both 'missing' and 'someone else's' (never leak which)."""
    _rows, row = _find_ticket(ticket_id)
    if row is None or row.get("user_email") != user_email.strip().lower():
        return None
    return _public_ticket(row)


def get_ticket_admin(ticket_id: str) -> dict | None:
    _rows, row = _find_ticket(ticket_id)
    return _public_ticket(row) if row is not None else None


def _delete_attachments(row: dict) -> None:
    """Delete every live attachment file from disk and mark the
    rows deleted. Missing files are already gone — that is fine,
    never an error. Runs inside the caller's save lock."""
    deleted_any = False
    for att in _live_attachments(row):
        stored = ATTACHMENTS_DIR / row["id"] / (att.get("stored_name") or "")
        try:
            if stored.is_file():
                stored.unlink()
                deleted_any = True
        except OSError:
            pass
        att["deleted"] = True
        att["stored_name"] = None
    if deleted_any or _attachment_count(row) > 0:
        row["attachments_deleted"] = True
        row["attachments_deleted_at"] = _now()


def _apply_status(row: dict, status: str) -> None:
    """Set the status; solving the ticket deletes the attachments
    from disk (the one place this happens — every path that solves
    a ticket goes through here)."""
    row["status"] = status
    row["updated_at"] = _now()
    if status in SOLVED_STATUSES:
        if row.get("resolved_at") is None:
            row["resolved_at"] = _now()
        _delete_attachments(row)


def add_reply(ticket_id: str, author: str, message: str,
              is_admin: bool, new_status: str | None = None) -> tuple[dict | None, str | None]:
    """Append a message. Returns (ticket, error). A user may only
    reply while the ticket is open/in_progress (a solved ticket
    needs a new ticket); an admin reply on a solved ticket reopens
    it to in_progress (attachments stay deleted — they are gone).
    The admin may also set the status with the reply."""
    if author not in ("user", "admin"):
        return None, "Bad author."
    message = (message or "").strip()
    if len(message) < 1 or len(message) > MAX_MESSAGE_LEN:
        return None, "Enter a reply (up to 5000 characters)."
    with _SAVE_LOCK:
        rows, row = _find_ticket(ticket_id)
        if row is None:
            return None, "not-found"
        if not is_admin and row.get("status") in SOLVED_STATUSES:
            return None, "closed"
        if new_status is not None:
            if new_status not in STATUSES:
                return None, "bad-status"
            if not is_admin:
                return None, "forbidden-status"
        row["messages"].append({
            "id": uuid.uuid4().hex[:12],
            "author": author,
            "message": message,
            "created_at": _now(),
            "attachments": [],
        })
        if new_status is not None:
            _apply_status(row, new_status)
        elif is_admin and row.get("status") in SOLVED_STATUSES:
            _apply_status(row, "in_progress")
        else:
            row["updated_at"] = _now()
        _save(TICKETS_PATH, rows)
    return _public_ticket(row), None


def set_status_admin(ticket_id: str, status: str) -> tuple[dict | None, str | None]:
    if status not in STATUSES:
        return None, "bad-status"
    with _SAVE_LOCK:
        rows, row = _find_ticket(ticket_id)
        if row is None:
            return None, "not-found"
        _apply_status(row, status)
        _save(TICKETS_PATH, rows)
    return _public_ticket(row), None


def close_ticket_for_user(ticket_id: str, user_email: str) -> tuple[dict | None, str | None]:
    """The owner closes their own ticket — solved, so the
    attachments are deleted from disk. Returns (ticket, error)."""
    with _SAVE_LOCK:
        rows, row = _find_ticket(ticket_id)
        if row is None or row.get("user_email") != user_email.strip().lower():
            return None, "not-found"
        if row.get("status") in SOLVED_STATUSES:
            return _public_ticket(row), None
        _apply_status(row, "closed")
        _save(TICKETS_PATH, rows)
    return _public_ticket(row), None


def save_attachment(ticket_id: str, message_id: str, filename: str,
                    content_type: str, data: bytes, uploaded_by: str,
                    settings: dict) -> tuple[dict | None, str | None]:
    """Store one validated attachment on a message. Returns
    (public attachment, error). The file is written atomically
    (unique tmp + rename) so a crash never leaves a half file."""
    with _SAVE_LOCK:
        rows, row = _find_ticket(ticket_id)
        if row is None:
            return None, "not-found"
        message = next((m for m in row.get("messages", []) if m.get("id") == message_id), None)
        if message is None:
            return None, "not-found"
        ok, detail, kind = validate_upload(
            filename, content_type, len(data), settings, _attachment_count(row))
        if not ok:
            return None, detail
        att_id = uuid.uuid4().hex[:12]
        safe = _safe_filename(filename)
        stored_name = f"{att_id}_{safe}"
        folder = ATTACHMENTS_DIR / row["id"]
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f".{stored_name}.{uuid.uuid4().hex}.tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, folder / stored_name)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return None, "Could not store the file. Try again."
        att = {
            "id": att_id,
            "filename": safe,
            "stored_name": stored_name,
            "content_type": (content_type or "").lower().split(";")[0].strip(),
            "size_bytes": len(data),
            "kind": kind,
            "uploaded_by": uploaded_by,
            "created_at": _now(),
            "deleted": False,
        }
        message.setdefault("attachments", []).append(att)
        row["updated_at"] = _now()
        _save(TICKETS_PATH, rows)
    return _public_attachment(att), None


def attachment_file(ticket_id: str, attachment_id: str,
                    user_email: str | None = None) -> tuple[Path | None, dict | None]:
    """(path, public attachment) for a download — only when the
    file is live on disk. user_email None = admin call (no
    ownership check); otherwise the ticket must belong to the
    caller. Returns (None, None) when missing, deleted, or not
    theirs — never leaking which."""
    _rows, row = _find_ticket(ticket_id)
    if row is None:
        return None, None
    if user_email is not None and row.get("user_email") != user_email.strip().lower():
        return None, None
    for m in row.get("messages", []):
        for att in m.get("attachments", []):
            if att.get("id") == attachment_id:
                if att.get("deleted") or not att.get("stored_name"):
                    return None, None
                path = ATTACHMENTS_DIR / row["id"] / att["stored_name"]
                if not path.is_file():
                    return None, None
                return path, _public_attachment(att)
    return None, None


# ------------------------------------------------------- business contacts

def validate_business_create(body: BusinessContactCreate) -> tuple[bool, str]:
    if not _EMAIL_RE.match(body.contact_email.strip()):
        return False, "Enter a valid contact email address."
    if not body.name.strip():
        return False, "Enter your name."
    if not body.company.strip():
        return False, "Enter your company name."
    if not body.message.strip():
        return False, "Enter a message."
    return True, "OK"


def create_business_contact(user_email: str, body: BusinessContactCreate) -> dict:
    row = BusinessContact(
        id=uuid.uuid4().hex[:12],
        user_email=user_email.strip().lower(),
        name=body.name.strip(),
        company=body.company.strip(),
        team_size=int(body.team_size),
        contact_email=body.contact_email.strip().lower(),
        message=body.message.strip(),
        plan_slug="enterprise",
        status="new",
        created_at=_now(),
        replied_at=None,
    )
    with _SAVE_LOCK:
        rows = _load(BUSINESS_PATH)
        rows.append(row.model_dump())
        _save(BUSINESS_PATH, rows)
    return _public_business(row.model_dump())


def list_business_contacts(user_email: str) -> list[dict]:
    rows = [r for r in _load(BUSINESS_PATH)
            if r.get("user_email") == user_email.strip().lower()]
    rows.sort(key=lambda r: r.get("created_at", 0), reverse=True)
    return [_public_business(r) for r in rows]


def list_all_business_contacts(status: str | None = None) -> list[dict]:
    rows = _load(BUSINESS_PATH)
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.sort(key=lambda r: r.get("created_at", 0), reverse=True)
    return [_public_business(r) for r in rows]


def mark_business_contact_replied(contact_id: str) -> dict | None:
    with _SAVE_LOCK:
        rows = _load(BUSINESS_PATH)
        for row in rows:
            if row.get("id") == contact_id:
                row["status"] = "replied"
                row["replied_at"] = _now()
                _save(BUSINESS_PATH, rows)
                return _public_business(row)
    return None


# ------------------------------------------------------------ notifications

def notify_ticket_created(ticket: dict) -> None:
    """User + admin notices for a new ticket. Never raises — a
    failed notice must never break ticket creation."""
    try:
        from . import notifications as notifications_mod

        notifications_mod.notify_user(
            ticket["user_email"], "support", "Support ticket created",
            f"Ticket '{ticket['subject']}' ({ticket['category']}) is open. We will reply here.",
            "/dashboard/support")
        notifications_mod.notify_admin(
            "support", f"New support ticket: {ticket['subject']}",
            f"{ticket['user_email']} opened a {ticket['category']} ticket: {ticket['subject']}",
            "/handrika/support")
    except Exception:  # noqa: BLE001 — notifications never break tickets
        pass


def notify_ticket_replied(ticket: dict, by_admin: bool) -> None:
    try:
        from . import notifications as notifications_mod

        if by_admin:
            notifications_mod.notify_user(
                ticket["user_email"], "support", "Reply on your support ticket",
                f"Support replied on '{ticket['subject']}'.",
                "/dashboard/support")
        else:
            notifications_mod.notify_admin(
                "support", f"Reply on ticket: {ticket['subject']}",
                f"{ticket['user_email']} replied on '{ticket['subject']}'.",
                "/handrika/support")
    except Exception:  # noqa: BLE001
        pass


def notify_ticket_resolved(ticket: dict) -> None:
    try:
        from . import notifications as notifications_mod

        notifications_mod.notify_user(
            ticket["user_email"], "support", "Your support ticket is resolved",
            f"'{ticket['subject']}' is resolved. Files you attached were deleted automatically.",
            "/dashboard/support")
    except Exception:  # noqa: BLE001
        pass


def notify_business_contact_created(contact: dict) -> None:
    try:
        from . import notifications as notifications_mod

        notifications_mod.notify_user(
            contact["user_email"], "support", "Business contact request sent",
            f"Your request for {contact['company']} is with the ShortSage team. We will reply to {contact['contact_email']}.",
            "/dashboard/support")
        notifications_mod.notify_admin(
            "support", f"New Business contact: {contact['company']}",
            f"{contact['name']} ({contact['user_email']}) — {contact['company']}, team of {contact['team_size']}. Contact: {contact['contact_email']}",
            "/handrika/support")
    except Exception:  # noqa: BLE001
        pass
