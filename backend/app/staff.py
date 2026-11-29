"""Staff system for ShortSage — admin roles, teams, invites, staff
login with 2FA, verification, and the staff agreement.

Separate from the admin panel (/handrika is the owner only) and from
ordinary users: staff work in their own path (/staff) with their own
session. Every rule here is enforced server-side — a hidden UI
button is never the protection.

How it works
- A staff member is a real Supabase Auth user (created when they
  accept an admin invite) PLUS a staff record in
  ``backend/data/staff.json`` (env override
  ``SHORTSAGE_STAFF_DATA_DIR``). The record holds their role, teams,
  status, verification state, 2FA secret and shift.
- Staff login is email + password (checked against Supabase) and
  then TOTP (staff_totp.py). The password check mints a short-lived
  pending token (5 minutes); the TOTP step exchanges it for a
  24-hour staff session (HMAC-signed, cookie ``shortsage-staff``,
  also returned in the body for API clients). Raw Supabase tokens
  are NEVER accepted on staff endpoints — otherwise 2FA could be
  bypassed by signing in to Supabase directly.
- Roles: MD, Manager, HR, Financial Manager, Employee/Staff, plus
  custom roles the Super Admin creates. Teams (e.g. Customer
  Support, Financial, Managers) have their own members, a lead and
  permissions. A member's access = role permissions + team
  permissions. Only the Super Admin adds members, assigns roles and
  sets permissions.
- Staff powers (all permission-gated, server-enforced, audited):
  see users (users.view); UNBAN users (users.unban) — staff can
  NEVER ban (ban stays Super Admin only); remove users
  (users.remove); manage offers (offers.manage); reply in live chat
  (chat.reply); review KYC (kyc.review); view/process salary
  (salary.view, salary.mark_paid — amounts are set by the Super
  Admin only); approve leave (leave.approve); review reports
  (reports.view); manage complaints (complaints.manage); view
  attendance (attendance.view).
- Verification: email codes (6 digits, 10 minutes, 5 attempts,
  hashed at rest) and phone OTP via the existing phone_verification
  module (Twilio / MSG91 / mock). Both are admin toggles
  (staff_email_verification, staff_phone_verification) — OFF by
  default, like the app's own phone OTP which shipped disabled;
  the admin turns them on when sending is set up.
- Staff agreement: versioned text the admin edits. A member must
  agree to the current version before their account works; every
  acceptance (who, which version, when) is saved.
- Status: active | disabled (temporary, admin can re-enable) |
  fired (termination — access revoked at once, reason + date
  recorded, login blocked unless the admin re-hires).
- Gates: before any staff FEATURE works, the member must be
  active, have agreed to the current agreement, have KYC approved,
  and have completed the verifications the admin turned on. A
  member whose KYC is pending sees "verification under review".
"""

from __future__ import annotations

import base64
import hashlib
import hmac as hmac_mod
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import staff_totp as totp_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_STAFF_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "staff.json"

SESSION_TTL_SEC = 24 * 3600
PENDING_TTL_SEC = 5 * 60
INVITE_TTL_SEC = 7 * 24 * 3600
CODE_TTL_SEC = 10 * 60
CODE_MAX_ATTEMPTS = 5
ONLINE_WINDOW_SEC = 120

_LOCK = threading.RLock()

# Permission strings (permission -> plain-words label for the UI).
PERMISSIONS = {
    "users.view": "See users",
    "users.unban": "Unban users (never ban)",
    "users.remove": "Remove users",
    "offers.view": "See offers",
    "offers.manage": "Manage offers",
    "chat.reply": "Reply in live chat",
    "kyc.review": "Review staff KYC",
    "salary.view": "See staff salaries",
    "salary.mark_paid": "Mark salary paid",
    "leave.approve": "Approve or reject leave",
    "reports.view": "Review work reports",
    "complaints.manage": "Manage staff complaints",
    "attendance.view": "See attendance",
    "teams.view": "See teams and their work",
}

# Built-in roles: id -> (name, permissions). Custom roles are stored
# in the same shape; only the Super Admin creates/edits them.
BUILTIN_ROLES = {
    "md": ("MD", ["users.view", "users.unban", "offers.view", "offers.manage",
                  "chat.reply", "salary.view", "kyc.review", "leave.approve",
                  "reports.view", "complaints.manage", "attendance.view",
                  "teams.view"]),
    "manager": ("Manager", ["users.view", "users.unban", "chat.reply",
                            "leave.approve", "reports.view",
                            "complaints.manage", "attendance.view",
                            "offers.view", "teams.view"]),
    "hr": ("HR", ["users.view", "salary.view", "salary.mark_paid",
                  "leave.approve", "reports.view", "complaints.manage",
                  "attendance.view", "teams.view"]),
    "financial_manager": ("Financial Manager", ["salary.view",
                                                "salary.mark_paid",
                                                "offers.view",
                                                "reports.view"]),
    "employee": ("Employee / Staff", []),
}

# Shifts (exact times, user order 2026-11-28). Lunch applies to the
# general shift only. Night shift runs past midnight.
SHIFTS = {
    "general": {"name": "General shift", "start": "09:00", "end": "17:00",
                "lunch_start": "13:00", "lunch_end": "13:45"},
    "morning": {"name": "Morning shift", "start": "08:00", "end": "14:00",
                "lunch_start": None, "lunch_end": None},
    "evening": {"name": "Evening shift", "start": "14:00", "end": "20:00",
                "lunch_start": None, "lunch_end": None},
    "night": {"name": "Night shift", "start": "20:00", "end": "08:00",
              "lunch_start": None, "lunch_end": None},
}

DEFAULT_AGREEMENT_TEXT = (
    "ShortSage staff agreement — rules every staff member must follow.\n\n"
    "1. Never share your login (email, password or 2FA codes) with anyone, inside or outside ShortSage.\n"
    "2. Never share confidential details — user data, payment details, internal settings, keys or passwords — with anyone outside the staff.\n"
    "3. Never share anything happening inside ShortSage (plans, numbers, problems, user cases) with anyone outside the staff.\n"
    "4. Use your access only for the work you were given. Never look at data you do not need for that work.\n"
    "5. If you leave ShortSage, your access ends at once and you must not keep or share anything from inside.\n\n"
    "Breaking these rules can end your staff account."
)


class StaffError(Exception):
    """A staff-domain error the API maps to an HTTP status."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_email(email: str | None) -> str:
    return (email or "").strip().lower()


def _default_settings() -> dict:
    return {
        "email_verification_enabled": False,
        "phone_verification_enabled": False,
    }


def _default_store() -> dict:
    return {
        "members": [],
        "roles": [
            {"id": rid, "name": name, "permissions": list(perms),
             "builtin": True}
            for rid, (name, perms) in BUILTIN_ROLES.items()
        ],
        "teams": [],
        "invites": [],
        "settings": _default_settings(),
        "agreement": {"version": 1, "text": DEFAULT_AGREEMENT_TEXT,
                      "updated_at": _now_iso(), "updated_by": "system"},
        "acceptances": [],
        "email_codes": {},
    }


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                base = _default_store()
                for key, value in base.items():
                    data.setdefault(key, value)
                # Settings keep their defaults for missing keys.
                for key, value in _default_settings().items():
                    data["settings"].setdefault(key, value)
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return _default_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


# --- members -----------------------------------------------------------

def get_member(email: str) -> dict | None:
    email = _norm_email(email)
    with _LOCK:
        for member in _load().get("members", []):
            if _norm_email(member.get("email")) == email:
                return member
    return None


def get_member_by_id(member_id: str) -> dict | None:
    with _LOCK:
        for member in _load().get("members", []):
            if member.get("id") == member_id:
                return member
    return None


def get_member_by_phone(phone: str) -> dict | None:
    phone = (phone or "").strip()
    if not phone:
        return None
    with _LOCK:
        for member in _load().get("members", []):
            if (member.get("phone") or "").strip() == phone:
                return member
    return None


def list_members() -> list[dict]:
    with _LOCK:
        return [dict(m) for m in _load().get("members", [])]


def _public_member(member: dict) -> dict:
    """A member without secrets: no TOTP secret, no code hashes."""
    out = {k: v for k, v in member.items() if k != "totp"}
    totp = member.get("totp") or {}
    out["totp_enabled"] = bool(totp.get("enabled"))
    out["online"] = is_online(member)
    # The frontend needs the shift's exact times to show them; the
    # stored member only carries the shift id.
    out["shift_times"] = dict(SHIFTS.get(member.get("shift") or "general", {}))
    return out


def public_member(member: dict) -> dict:
    return _public_member(member)


def create_member(email: str, name: str, role_id: str,
                  team_ids: list[str] | None, invited_by: str,
                  phone: str | None = None) -> dict:
    email = _norm_email(email)
    if not email or "@" not in email:
        raise StaffError(422, "Enter a valid email address.")
    if get_member(email) is not None:
        raise StaffError(409, "This email is already a staff member.")
    name = (name or "").strip()
    if not name:
        raise StaffError(422, "Enter the staff member's name.")
    with _LOCK:
        store = _load()
        if not any(r.get("id") == role_id for r in store.get("roles", [])):
            raise StaffError(422, "Unknown role.")
        team_ids = [t for t in (team_ids or [])
                    if any(tm.get("id") == t for tm in store.get("teams", []))]
        member = {
            "id": f"stf_{uuid.uuid4().hex[:12]}",
            "email": email,
            "name": name,
            "phone": (phone or "").strip(),
            "role_id": role_id,
            "team_ids": team_ids,
            "status": "active",
            "email_verified": not bool(store["settings"].get("email_verification_enabled")),
            "phone_verified": not bool(store["settings"].get("phone_verification_enabled")),
            "totp": {"enabled": False, "secret": ""},
            "kyc_status": "not_submitted",
            "shift": None,
            "created_at": _now_iso(),
            "created_by": invited_by,
            "last_seen_at": None,
            "fired_reason": None,
            "fired_at": None,
            "disabled_at": None,
        }
        store["members"].append(member)
        _save(store)
        return dict(member)


def update_member(email: str, patch: dict) -> dict | None:
    email = _norm_email(email)
    with _LOCK:
        store = _load()
        for member in store.get("members", []):
            if _norm_email(member.get("email")) == email:
                member.update(patch)
                _save(store)
                return dict(member)
    return None


def set_kyc_status(email: str, status: str) -> dict | None:
    return update_member(email, {"kyc_status": status})


def set_shift(email: str, shift: str | None) -> dict:
    if shift is not None and shift not in SHIFTS:
        raise StaffError(422, "Unknown shift. Use general, morning, evening or night.")
    member = update_member(_norm_email(email), {"shift": shift})
    if member is None:
        raise StaffError(404, "Staff member not found.")
    return member


# --- roles & teams ------------------------------------------------------

def list_roles() -> list[dict]:
    with _LOCK:
        return [dict(r) for r in _load().get("roles", [])]


def get_role(role_id: str) -> dict | None:
    with _LOCK:
        for role in _load().get("roles", []):
            if role.get("id") == role_id:
                return role
    return None


def create_role(name: str, permissions: list[str]) -> dict:
    name = (name or "").strip()
    if not name:
        raise StaffError(422, "Enter a role name.")
    bad = [p for p in (permissions or []) if p not in PERMISSIONS]
    if bad:
        raise StaffError(422, f"Unknown permission: {', '.join(bad)}.")
    with _LOCK:
        store = _load()
        role = {"id": f"role_{uuid.uuid4().hex[:10]}", "name": name,
                "permissions": sorted(set(permissions or [])), "builtin": False}
        store["roles"].append(role)
        _save(store)
        return dict(role)


def update_role(role_id: str, name: str | None = None,
                permissions: list[str] | None = None) -> dict:
    with _LOCK:
        store = _load()
        for role in store.get("roles", []):
            if role.get("id") == role_id:
                if name is not None:
                    name = name.strip()
                    if not name:
                        raise StaffError(422, "Enter a role name.")
                    role["name"] = name
                if permissions is not None:
                    bad = [p for p in permissions if p not in PERMISSIONS]
                    if bad:
                        raise StaffError(422, f"Unknown permission: {', '.join(bad)}.")
                    role["permissions"] = sorted(set(permissions))
                _save(store)
                return dict(role)
    raise StaffError(404, "Role not found.")


def delete_role(role_id: str) -> None:
    with _LOCK:
        store = _load()
        for role in store.get("roles", []):
            if role.get("id") == role_id:
                if role.get("builtin"):
                    raise StaffError(422, "A built-in role cannot be deleted.")
                if any(m.get("role_id") == role_id for m in store.get("members", [])):
                    raise StaffError(409, "This role still has members. Move them first.")
                store["roles"] = [r for r in store["roles"] if r.get("id") != role_id]
                _save(store)
                return
    raise StaffError(404, "Role not found.")


def list_teams() -> list[dict]:
    with _LOCK:
        return [dict(t) for t in _load().get("teams", [])]


def get_team(team_id: str) -> dict | None:
    with _LOCK:
        for team in _load().get("teams", []):
            if team.get("id") == team_id:
                return team
    return None


def create_team(name: str, lead_email: str | None = None,
                permissions: list[str] | None = None) -> dict:
    name = (name or "").strip()
    if not name:
        raise StaffError(422, "Enter a team name.")
    bad = [p for p in (permissions or []) if p not in PERMISSIONS]
    if bad:
        raise StaffError(422, f"Unknown permission: {', '.join(bad)}.")
    if lead_email:
        lead_email = _norm_email(lead_email)
        if get_member(lead_email) is None:
            raise StaffError(422, "The team lead must be a staff member.")
    with _LOCK:
        store = _load()
        team = {"id": f"team_{uuid.uuid4().hex[:10]}", "name": name,
                "lead_email": lead_email or None,
                "member_emails": [],
                "permissions": sorted(set(permissions or [])),
                "created_at": _now_iso()}
        store["teams"].append(team)
        _save(store)
        return dict(team)


def update_team(team_id: str, name: str | None = None,
                lead_email: str | None = None,
                permissions: list[str] | None = None) -> dict:
    with _LOCK:
        store = _load()
        for team in store.get("teams", []):
            if team.get("id") == team_id:
                if name is not None:
                    name = name.strip()
                    if not name:
                        raise StaffError(422, "Enter a team name.")
                    team["name"] = name
                if lead_email is not None:
                    lead_email = _norm_email(lead_email) if lead_email else None
                    if lead_email and get_member(lead_email) is None:
                        raise StaffError(422, "The team lead must be a staff member.")
                    team["lead_email"] = lead_email
                if permissions is not None:
                    bad = [p for p in permissions if p not in PERMISSIONS]
                    if bad:
                        raise StaffError(422, f"Unknown permission: {', '.join(bad)}.")
                    team["permissions"] = sorted(set(permissions))
                _save(store)
                return dict(team)
    raise StaffError(404, "Team not found.")


def add_team_member(team_id: str, email: str) -> dict:
    email = _norm_email(email)
    member = get_member(email)
    if member is None:
        raise StaffError(404, "Staff member not found.")
    with _LOCK:
        store = _load()
        for team in store.get("teams", []):
            if team.get("id") == team_id:
                if email not in (team.get("member_emails") or []):
                    team.setdefault("member_emails", []).append(email)
                for m in store.get("members", []):
                    if _norm_email(m.get("email")) == email and team_id not in (m.get("team_ids") or []):
                        m.setdefault("team_ids", []).append(team_id)
                _save(store)
                return dict(team)
    raise StaffError(404, "Team not found.")


def remove_team_member(team_id: str, email: str) -> dict:
    email = _norm_email(email)
    with _LOCK:
        store = _load()
        for team in store.get("teams", []):
            if team.get("id") == team_id:
                team["member_emails"] = [e for e in (team.get("member_emails") or []) if _norm_email(e) != email]
                for m in store.get("members", []):
                    if _norm_email(m.get("email")) == email:
                        m["team_ids"] = [t for t in (m.get("team_ids") or []) if t != team_id]
                _save(store)
                return dict(team)
    raise StaffError(404, "Team not found.")


def effective_permissions(member: dict) -> list[str]:
    """Role permissions + every team permission the member holds."""
    perms: set[str] = set()
    role = get_role(member.get("role_id") or "")
    if role:
        perms.update(role.get("permissions") or [])
    with _LOCK:
        store = _load()
        team_ids = set(member.get("team_ids") or [])
        for team in store.get("teams", []):
            if team.get("id") in team_ids:
                perms.update(team.get("permissions") or [])
    return sorted(perms)


def has_permission(member: dict, permission: str) -> bool:
    return permission in effective_permissions(member)


def is_team_lead(member: dict, team_id: str | None = None) -> bool:
    email = _norm_email(member.get("email"))
    with _LOCK:
        for team in _load().get("teams", []):
            if team_id and team.get("id") != team_id:
                continue
            if _norm_email(team.get("lead_email")) == email:
                return True
    return False


def team_members(team_id: str) -> list[dict]:
    team = get_team(team_id)
    if team is None:
        return []
    emails = {_norm_email(e) for e in (team.get("member_emails") or [])}
    return [m for m in list_members() if _norm_email(m.get("email")) in emails]


# --- settings ------------------------------------------------------------

def get_settings() -> dict:
    with _LOCK:
        return dict(_load().get("settings") or _default_settings())


def update_settings(patch: dict) -> dict:
    allowed = ("email_verification_enabled", "phone_verification_enabled")
    with _LOCK:
        store = _load()
        for key in allowed:
            if key in patch:
                store["settings"][key] = bool(patch[key])
        _save(store)
        return dict(store["settings"])


# --- invites -------------------------------------------------------------

def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _encrypt_token(raw: str) -> str:
    from . import connections as connections_mod

    return connections_mod.encrypt_token(raw, DATA_DIR)


def _decrypt_token(stored: str) -> str:
    from . import connections as connections_mod

    return connections_mod.decrypt_token(stored, DATA_DIR)


def create_invite(admin_email: str, email: str, role_id: str,
                  team_ids: list[str] | None = None) -> tuple[dict, str]:
    """Mint an invite. Returns (invite row without the raw token, raw
    token). The raw token is shown once — only its hash is stored
    (plus a Fernet-encrypted copy so the same link can be re-sent)."""
    email = _norm_email(email)
    if not email or "@" not in email:
        raise StaffError(422, "Enter a valid email address.")
    if get_member(email) is not None:
        raise StaffError(409, "This email is already a staff member.")
    if get_role(role_id) is None:
        raise StaffError(422, "Unknown role.")
    with _LOCK:
        store = _load()
        team_ids = [t for t in (team_ids or [])
                    if any(tm.get("id") == t for tm in store.get("teams", []))]
        now = int(time.time())
        # A pending, unexpired invite for the same email keeps its
        # token (re-send sends the same link); anything else mints
        # a fresh one.
        for inv in store.get("invites", []):
            if (_norm_email(inv.get("email")) == email
                    and inv.get("status") == "pending"
                    and int(inv.get("expires_at") or 0) > now):
                return dict(inv), _decrypt_token(inv.get("token_enc") or "")
        raw = secrets.token_urlsafe(32)
        invite = {
            "id": f"inv_{uuid.uuid4().hex[:10]}",
            "email": email,
            "role_id": role_id,
            "team_ids": team_ids,
            "token_hash": _hash_token(raw),
            "token_enc": _encrypt_token(raw),
            "status": "pending",
            "expires_at": now + INVITE_TTL_SEC,
            "invited_by": admin_email,
            "created_at": _now_iso(),
        }
        store["invites"].append(invite)
        _save(store)
        return dict(invite), raw


def list_invites() -> list[dict]:
    with _LOCK:
        return [dict(i) for i in _load().get("invites", [])]


def public_invite(invite: dict) -> dict:
    """An invite without the token hash / encrypted copy — those
    are internal. The raw token itself travels only in the invite
    link, shown once when the invite is created or re-sent."""
    out = dict(invite)
    out.pop("token_hash", None)
    out.pop("token_enc", None)
    return out


def find_invite_by_token(raw: str) -> dict | None:
    digest = _hash_token(raw or "")
    with _LOCK:
        for inv in _load().get("invites", []):
            if inv.get("token_hash") == digest:
                return dict(inv)
    return None


def invite_link(raw: str) -> str:
    return f"/staff/register?invite={raw}"


def revoke_invite(invite_id: str) -> dict:
    with _LOCK:
        store = _load()
        for inv in store.get("invites", []):
            if inv.get("id") == invite_id:
                if inv.get("status") != "pending":
                    raise StaffError(409, "Only a pending invite can be revoked.")
                inv["status"] = "revoked"
                _save(store)
                return dict(inv)
    raise StaffError(404, "Invite not found.")


def mark_invite_accepted(invite_id: str) -> None:
    with _LOCK:
        store = _load()
        for inv in store.get("invites", []):
            if inv.get("id") == invite_id:
                inv["status"] = "accepted"
                _save(store)
                return


# --- email verification codes --------------------------------------------

def _hash_code(email: str, code: str) -> str:
    return hashlib.sha256(f"staff-email-code:{email}:{code}".encode()).hexdigest()


def issue_email_code(email: str) -> str:
    """Create a 6-digit email code (hash stored, 10 minutes, 5
    attempts). Returns the plain code — the caller sends it by
    email; the code itself is never stored or logged."""
    email = _norm_email(email)
    if get_member(email) is None:
        raise StaffError(404, "Staff member not found.")
    code = f"{secrets.randbelow(900000) + 100000:06d}"
    now = int(time.time())
    with _LOCK:
        store = _load()
        store.setdefault("email_codes", {})[email] = {
            "code_hash": _hash_code(email, code),
            "expires": now + CODE_TTL_SEC,
            "attempts": 0,
            "created_at": now,
        }
        _save(store)
    return code


def verify_email_code(email: str, code: str) -> tuple[bool, str]:
    email = _norm_email(email)
    code = (code or "").strip()
    with _LOCK:
        store = _load()
        rec = (store.get("email_codes") or {}).get(email)
        if rec is None:
            return False, "Invalid or expired code. Request a new one."
        now = int(time.time())
        if now > int(rec.get("expires", 0)):
            del store["email_codes"][email]
            _save(store)
            return False, "This code has expired (10 minutes). Request a new one."
        if int(rec.get("attempts", 0)) >= CODE_MAX_ATTEMPTS:
            del store["email_codes"][email]
            _save(store)
            return False, "Too many wrong attempts. This code is invalid — request a new one."
        if not hmac_mod.compare_digest(rec.get("code_hash") or "", _hash_code(email, code)):
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
            if rec["attempts"] >= CODE_MAX_ATTEMPTS:
                del store["email_codes"][email]
                _save(store)
                return False, "Too many wrong attempts. This code is invalid — request a new one."
            remaining = CODE_MAX_ATTEMPTS - int(rec["attempts"])
            _save(store)
            return False, f"Wrong code. {remaining} attempt(s) left."
        del store["email_codes"][email]
        for member in store.get("members", []):
            if _norm_email(member.get("email")) == email:
                member["email_verified"] = True
        _save(store)
        return True, "Email verified."

# --- sessions ------------------------------------------------------------

def _secret() -> bytes | None:
    token = os.getenv("ADMIN_TOKEN")
    if not token:
        return None
    return hashlib.sha256(f"shortsage-staff-session:{token}".encode()).digest()


def _pending_secret() -> bytes | None:
    token = os.getenv("ADMIN_TOKEN")
    if not token:
        return None
    return hashlib.sha256(f"shortsage-staff-pending:{token}".encode()).digest()


def _mint(payload: str, secret: bytes) -> str:
    sig = hmac_mod.new(secret, payload.encode(), hashlib.sha256).hexdigest()
    b64 = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    return f"stf.{b64}.{sig}"


def create_session(email: str) -> dict | None:
    secret = _secret()
    if secret is None:
        return None
    email = _norm_email(email)
    expiry = int(time.time()) + SESSION_TTL_SEC
    nonce = secrets.token_hex(8)
    token = _mint(f"{email}.{expiry}.{nonce}", secret)
    return {"token": token, "email": email, "expires_in": SESSION_TTL_SEC}


def verify_session_token(token: str | None) -> str | None:
    """Email for a valid staff session token, else None. A raw
    Supabase JWT is not a staff token and is refused here."""
    secret = _secret()
    if not token or secret is None or not token.startswith("stf."):
        return None
    try:
        _prefix, b64, sig = token.split(".", 2)
        payload = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
        expected = hmac_mod.new(secret, payload, hashlib.sha256).hexdigest()
        if not hmac_mod.compare_digest(sig, expected):
            return None
        text = payload.decode()
        email, expiry = text.rsplit(".", 2)[0], text.rsplit(".", 2)[1]
        if int(expiry) < int(time.time()):
            return None
        return email
    except (ValueError, TypeError, UnicodeDecodeError):
        return None


def create_pending_token(email: str) -> dict | None:
    """Short-lived proof that the password step passed (5 minutes).
    The TOTP step exchanges it for a session."""
    secret = _pending_secret()
    if secret is None:
        return None
    email = _norm_email(email)
    expiry = int(time.time()) + PENDING_TTL_SEC
    nonce = secrets.token_hex(8)
    token = _mint(f"{email}.{expiry}.{nonce}", secret)
    return {"token": token, "email": email, "expires_in": PENDING_TTL_SEC}


def verify_pending_token(token: str | None) -> str | None:
    secret = _pending_secret()
    if not token or secret is None or not token.startswith("stf."):
        return None
    try:
        _prefix, b64, sig = token.split(".", 2)
        payload = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
        expected = hmac_mod.new(secret, payload, hashlib.sha256).hexdigest()
        if not hmac_mod.compare_digest(sig, expected):
            return None
        text = payload.decode()
        email, expiry = text.rsplit(".", 2)[0], text.rsplit(".", 2)[1]
        if int(expiry) < int(time.time()):
            return None
        return email
    except (ValueError, TypeError, UnicodeDecodeError):
        return None


# --- 2FA (TOTP) ----------------------------------------------------------

def setup_totp(email: str) -> dict:
    """Generate a fresh secret for this member (stored, not yet
    enabled). Returns the secret + otpauth URL once, so it can be
    scanned into an authenticator app."""
    email = _norm_email(email)
    secret = totp_mod.generate_secret()
    member = update_member(email, {"totp": {"enabled": False, "secret": secret}})
    if member is None:
        raise StaffError(404, "Staff member not found.")
    return {"secret": secret, "otpauth_url": totp_mod.otpauth_url(secret, email)}


def enable_totp(email: str, code: str) -> bool:
    email = _norm_email(email)
    member = get_member(email)
    if member is None:
        return False
    secret = (member.get("totp") or {}).get("secret") or ""
    if not secret or not totp_mod.verify_code(secret, code):
        return False
    update_member(email, {"totp": {"enabled": True, "secret": secret}})
    return True


def totp_enabled(email: str) -> bool:
    member = get_member(email)
    if member is None:
        return False
    totp = member.get("totp") or {}
    return bool(totp.get("enabled")) and bool(totp.get("secret"))


def verify_totp(email: str, code: str) -> bool:
    member = get_member(email)
    if member is None:
        return False
    secret = (member.get("totp") or {}).get("secret") or ""
    return totp_mod.verify_code(secret, code)


def disable_totp(email: str) -> None:
    """Admin reset: forget the member's 2FA so they enroll again on
    next login. Only the Super Admin calls this."""
    update_member(_norm_email(email), {"totp": {"enabled": False, "secret": ""}})


# --- agreement -----------------------------------------------------------

def get_agreement() -> dict:
    with _LOCK:
        return dict(_load().get("agreement") or {})


def set_agreement(text: str, updated_by: str) -> dict:
    text = (text or "").strip()
    if len(text) < 20:
        raise StaffError(422, "The agreement text is too short.")
    with _LOCK:
        store = _load()
        current = store.get("agreement") or {}
        version = int(current.get("version") or 0) + 1
        agreement = {"version": version, "text": text,
                     "updated_at": _now_iso(), "updated_by": updated_by}
        store["agreement"] = agreement
        _save(store)
        return dict(agreement)


def accept_agreement(email: str, version: int) -> dict:
    email = _norm_email(email)
    if get_member(email) is None:
        raise StaffError(404, "Staff member not found.")
    with _LOCK:
        store = _load()
        current = store.get("agreement") or {}
        if int(version) != int(current.get("version") or 0):
            raise StaffError(422, "This agreement version is no longer current. Read the latest version and agree again.")
        record = {"email": email, "version": int(version),
                  "accepted_at": _now_iso()}
        store.setdefault("acceptances", []).append(record)
        _save(store)
        return dict(record)


def has_accepted_current(email: str) -> bool:
    email = _norm_email(email)
    with _LOCK:
        store = _load()
        current = int((store.get("agreement") or {}).get("version") or 0)
        return any(_norm_email(a.get("email")) == email
                   and int(a.get("version") or 0) == current
                   for a in store.get("acceptances", []))


def list_acceptances() -> list[dict]:
    with _LOCK:
        return [dict(a) for a in _load().get("acceptances", [])]


# --- status: disable / enable / fire / re-hire --------------------------

def disable_member(email: str, admin_email: str) -> dict:
    member = update_member(_norm_email(email),
                           {"status": "disabled", "disabled_at": _now_iso()})
    if member is None:
        raise StaffError(404, "Staff member not found.")
    return member


def enable_member(email: str) -> dict:
    member = get_member(email)
    if member is None:
        raise StaffError(404, "Staff member not found.")
    if member.get("status") == "fired":
        raise StaffError(409, "A fired member cannot be enabled — re-hire them first.")
    member = update_member(email, {"status": "active", "disabled_at": None})
    return member  # type: ignore[return-value]


def fire_member(email: str, reason: str) -> dict:
    """Terminate a staff member: access revoked at once, login
    blocked, reason + date recorded. Firing is not a temporary
    disable — only a re-hire brings them back."""
    reason = (reason or "").strip()
    if not reason:
        raise StaffError(422, "Give a reason for firing this staff member.")
    member = update_member(_norm_email(email), {
        "status": "fired", "fired_reason": reason, "fired_at": _now_iso()})
    if member is None:
        raise StaffError(404, "Staff member not found.")
    return member


def rehire_member(email: str) -> dict:
    member = get_member(email)
    if member is None:
        raise StaffError(404, "Staff member not found.")
    if member.get("status") != "fired":
        raise StaffError(409, "Only a fired member can be re-hired.")
    member = update_member(email, {"status": "active", "fired_reason": None,
                                   "fired_at": None, "disabled_at": None})
    return member  # type: ignore[return-value]


def set_role(email: str, role_id: str) -> dict:
    if get_role(role_id) is None:
        raise StaffError(422, "Unknown role.")
    member = update_member(_norm_email(email), {"role_id": role_id})
    if member is None:
        raise StaffError(404, "Staff member not found.")
    return member


# --- presence (online / offline) -----------------------------------------

def touch_presence(email: str) -> None:
    update_member(_norm_email(email), {"last_seen_at": _now_iso()})


def is_online(member: dict) -> bool:
    last = member.get("last_seen_at")
    if not last:
        return False
    try:
        seen = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
    except ValueError:
        return False
    now = datetime.now(timezone.utc)
    return (now - seen).total_seconds() <= ONLINE_WINDOW_SEC


# --- gates ----------------------------------------------------------------

def gates_for(member: dict) -> dict:
    """What still blocks this member's features (all server-side)."""
    settings = get_settings()
    email_blocked = bool(settings.get("email_verification_enabled")) and not member.get("email_verified")
    phone_blocked = bool(settings.get("phone_verification_enabled")) and not member.get("phone_verified")
    return {
        "status": member.get("status"),
        "agreement_accepted": has_accepted_current(member.get("email") or ""),
        "agreement_version": int((get_agreement().get("version") or 0)),
        "kyc_status": member.get("kyc_status") or "not_submitted",
        "totp_enabled": totp_enabled(member.get("email") or ""),
        "email_verified": bool(member.get("email_verified")),
        "email_verification_required": bool(settings.get("email_verification_enabled")),
        "email_blocked": email_blocked,
        "phone_verified": bool(member.get("phone_verified")),
        "phone_verification_required": bool(settings.get("phone_verification_enabled")),
        "phone_blocked": phone_blocked,
        "shift": member.get("shift"),
        "online": is_online(member),
    }


def check_features(member: dict) -> None:
    """Raise StaffError when this member may not use staff features.
    The KYC message is the exact wording the member sees: their
    verification is under review."""
    status = member.get("status")
    if status == "fired":
        raise StaffError(403, "Your staff account is closed.")
    if status == "disabled":
        raise StaffError(403, "Your staff account is disabled.")
    if status != "active":
        raise StaffError(403, "Your staff account is not active.")
    if not has_accepted_current(member.get("email") or ""):
        raise StaffError(403, "Read and agree to the staff agreement first.")
    gates = gates_for(member)
    if gates["email_blocked"]:
        raise StaffError(403, "Email verification is required.")
    if gates["phone_blocked"]:
        raise StaffError(403, "Phone verification is required.")
    kyc = member.get("kyc_status") or "not_submitted"
    if kyc in ("pending", "under_review", "not_submitted"):
        raise StaffError(403, "Your verification is under review.")
    if kyc == "rejected":
        raise StaffError(403, "Your verification was rejected. Contact the admin.")
    if kyc != "approved":
        raise StaffError(403, "Your verification is under review.")


def check_login_allowed(member: dict) -> None:
    """The login-time gate: status + verifications only (agreement
    and KYC are checked on feature use, so a new member can still
    sign in to finish them)."""
    status = member.get("status")
    if status == "fired":
        raise StaffError(403, "Your staff account is closed.")
    if status == "disabled":
        raise StaffError(403, "Your staff account is disabled.")
    if status != "active":
        raise StaffError(403, "Your staff account is not active.")
    gates = gates_for(member)
    if gates["email_blocked"]:
        raise StaffError(403, "Email verification is required.")
    if gates["phone_blocked"]:
        raise StaffError(403, "Phone verification is required.")
