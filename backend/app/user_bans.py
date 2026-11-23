"""User bans (Part 6): the server-side ban store + enforcement wording.

Ban store contract (read tolerantly by the admin users dashboard,
written here and by the anti-cheat auto-ban):

  backend/data/user_bans.json
  {"<email>": {"reason": str, "banned_at": ISO string, "banned_by": str}}

Env override ``SHORTSAGE_USER_BANS_DATA_DIR`` points the store at a
temp dir in tests — the same override the admin users reader honours.

Support contact: the support email is shortsage.app@gmail.com
(user decision 2026-11-23), stored in backend/data/admin_settings.json
under "support" ({"support_email": ...}) and read by
get_support_contact() on every call, so an admin change takes effect
without a restart. When no setting exists (tests, fresh installs)
the default below is used. Never invent a different address here.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

# NOTE: Path("") is truthy, so `Path(os.environ.get("X", "")) or <fallback>`
# would silently resolve to the process CWD. Read the var as None-aware.
_BANS_DIR_ENV = os.environ.get("SHORTSAGE_USER_BANS_DATA_DIR")
_BANS_DIR = Path(_BANS_DIR_ENV) if _BANS_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
BANS_PATH = _BANS_DIR / "user_bans.json"

# The support email, resolved per call (see module docstring).
DEFAULT_SUPPORT_EMAIL = "shortsage.app@gmail.com"


def get_support_contact() -> str:
    """The support email from admin_settings.json ("support" section),
    or the default when unset/invalid. Read on every call so an admin
    change takes effect without a restart; never raises."""
    try:
        settings = json.loads(
            (BANS_PATH.parent / "admin_settings.json").read_text(encoding="utf-8")
        )
        email = (settings.get("support") or {}).get("support_email") or ""
        email = str(email).strip()
        if email and "@" in email:
            return email
    except (FileNotFoundError, json.JSONDecodeError, OSError, AttributeError):
        pass
    return DEFAULT_SUPPORT_EMAIL


_LOCK = threading.Lock()


def banned_message(reason: str) -> str:
    """The exact user-facing banned wording, with the reason and the
    support contact. Every banned 403 in the app uses this string."""
    reason = (reason or "").strip() or "No reason given."
    return (
        f"Your account has been banned. Reason: {reason}. "
        f"Contact customer support for more details. (Support: {get_support_contact()})"
    )


def _normalise_email(email: str | None) -> str:
    return (email or "").strip().lower()


def load_bans() -> dict[str, dict]:
    """The ban store, read tolerantly: missing file, bad JSON or a
    malformed entry all mean 'no ban' for that email, never a 500."""
    try:
        data = json.loads(BANS_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for email, entry in data.items():
        if not isinstance(email, str) or not email.strip():
            continue
        if not isinstance(entry, dict):
            continue
        out[email.strip().lower()] = entry
    return out


def get_ban(email: str | None) -> dict | None:
    """The ban entry for one email, or None when not banned."""
    email = _normalise_email(email)
    if not email:
        return None
    return load_bans().get(email)


def is_banned(email: str | None) -> bool:
    return get_ban(email) is not None


def _save_bans(bans: dict) -> None:
    BANS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = BANS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(bans, indent=2), encoding="utf-8")
    os.replace(tmp, BANS_PATH)


def ban_user(email: str, reason: str, banned_by: str = "admin") -> dict:
    """Ban one email (overwrites any existing ban for it). Returns
    the stored entry. Never raises for a bad reason — callers
    validate the reason first (the admin endpoint answers 422)."""
    email = _normalise_email(email)
    entry = {
        "reason": (reason or "").strip(),
        "banned_at": datetime.now(timezone.utc).isoformat(),
        "banned_by": (banned_by or "admin").strip() or "admin",
    }
    with _LOCK:
        bans = load_bans()
        bans[email] = entry
        _save_bans(bans)
    return entry


def unban_user(email: str) -> bool:
    """Lift a ban. Returns False when the email was not banned."""
    email = _normalise_email(email)
    with _LOCK:
        bans = load_bans()
        if email not in bans:
            return False
        del bans[email]
        _save_bans(bans)
    return True
