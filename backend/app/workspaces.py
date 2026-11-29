"""Team workspaces (Phase 7, 2026-11-25).

A workspace is a shared room for a team: projects, processing
minutes, brand kit and social accounts are shared inside it. The
pool is the OWNER's weekly limit on the OWNER's billing-anchored
week; members bring no minutes in. Seats are taken at invite
ACCEPT, never at creation.

Stores (all under SHORTSAGE_WORKSPACES_DATA_DIR, None-aware form —
never `Path(os.environ.get("X", "")) or fallback`, because
`Path("")` is truthy; see referrals.py):
- workspaces.json: {"workspaces": {id: workspace}, "members": {workspace_id: [member, ...]}}
- workspace_invites.json: {"invites": [invite, ...]}
- workspace_share_links.json: {"links": [share_link, ...]}
- workspace_migration.json: migration log + rollback flag
- workspaces_audit.log: JSON-lines audit log (read by admin_audit
  under the source "workspaces").

Save pattern (copy referrals.py / devices.py): module-level
threading.RLock named _LOCK; _load() / _save() with tmp+replace.
All check-then-act sequences (seat check + member add, invite
accept) happen under one _LOCK hold.

IDs: ws_ + 12 hex chars (secrets.token_hex(6)). Member rows are
keyed by lower-cased email. All emails are lower-cased and stripped
on write, everywhere.

Invite tokens: the raw token is secrets.token_urlsafe(32), stored
only as a SHA-256 hex (token_hash) plus a Fernet-encrypted copy
(token_enc) used to re-send the same link on resend of a pending
invite — the encrypted copy is never logged and never returned by
any HTTP response (the creation URL is the only place the raw token
ever appears). The raw token never appears in plaintext in any
store file. Resend rule (decided 2026-11-26): a pending, unexpired
invite is re-sent with the SAME token and link; a resend of an
accepted or expired invite mints a FRESH token (new token_hash /
token_enc, status back to pending, fresh expiry); a revoked invite
stays blocked.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger("shortsage.workspaces")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_WORKSPACES_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
WORKSPACES_PATH = DATA_DIR / "workspaces.json"
INVITES_PATH = DATA_DIR / "workspace_invites.json"
SHARE_LINKS_PATH = DATA_DIR / "workspace_share_links.json"
MIGRATION_PATH = DATA_DIR / "workspace_migration.json"
AUDIT_PATH = DATA_DIR / "workspaces_audit.log"
APP_URL = os.getenv("APP_URL") or os.getenv("NEXT_PUBLIC_APP_URL") or "http://localhost:3000"

_LOCK = threading.RLock()

ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3, "owner": 4}
INVITE_ROLES = ("admin", "editor", "viewer")
MEMBER_ROLES = ("owner", "admin", "editor", "viewer")
INVITE_TTL_DAYS = 7
SHARE_MAX_DAYS = 30
SHARE_DEFAULT_DAYS = 7
WS_ID_RE = re.compile(r"^ws_[0-9a-f]{12}$")
INV_ID_RE = re.compile(r"^inv_[0-9a-f]{12}$")

SEAT_FULL_MESSAGE = "This workspace is full. Ask the owner to remove a member or upgrade the plan."


class WorkspaceError(Exception):
    """A workspace rule failure. Carries the HTTP status and the
    detail string the endpoint returns, plus optional structured
    data (e.g. rollback blockers). main.py maps it to HTTPException."""

    def __init__(self, status: int, detail: str, data: dict | None = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.data = data or {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def _hash_token(raw: str) -> str:
    return hashlib.sha256((raw or "").encode()).hexdigest()


def _encrypt_token(raw: str) -> str:
    """Fernet-encrypt one invite token for resend (see module
    docstring). Returns "" when encryption is unavailable."""
    try:
        from . import connections as connections_mod

        return connections_mod.encrypt_token(raw, connections_mod.DATA_DIR)
    except Exception:
        return ""


def _decrypt_token(stored: str) -> str:
    if not stored:
        return ""
    try:
        from . import connections as connections_mod

        return connections_mod.decrypt_token(stored, connections_mod.DATA_DIR)
    except Exception:
        return ""


# --- audit ------------------------------------------------------------------

def log_event(event: str, detail: str, email: str | None = "system",
              workspace_id: str | None = None) -> None:
    """Append one workspace event to workspaces_audit.log. Never
    raises and never records a secret — callers pass names/ids only,
    never a token or token hash."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps({
            "ts": int(time.time()),
            "at": _now_iso(),
            "event": event,
            "email": email or "system",
            "detail": (detail or "")[:500],
            "workspace_id": workspace_id,
        })
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def list_audit_events(workspace_id: str | None = None, limit: int = 100) -> list[dict]:
    """Workspace audit events, newest first, optionally filtered to
    one workspace."""
    limit = max(1, min(int(limit), 200))
    try:
        lines = AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if workspace_id and row.get("workspace_id") != workspace_id:
            continue
        out.append({
            "ts": int(row.get("ts") or 0),
            "at": str(row.get("at") or ""),
            "event": str(row.get("event") or ""),
            "source": "workspaces",
            "email": row.get("email"),
            "detail": str(row.get("detail") or ""),
            "workspace_id": row.get("workspace_id"),
        })
    out.sort(key=lambda r: r["ts"], reverse=True)
    return out[:limit]


# --- store helpers ------------------------------------------------------------

def _empty_workspaces() -> dict:
    return {"workspaces": {}, "members": {}}


def _load_workspaces() -> dict:
    if WORKSPACES_PATH.exists():
        try:
            with open(WORKSPACES_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                store = _empty_workspaces()
                if isinstance(data.get("workspaces"), dict):
                    store["workspaces"] = data["workspaces"]
                if isinstance(data.get("members"), dict):
                    store["members"] = data["members"]
                return store
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_workspaces()


def _atomic_save(path, payload: dict) -> None:
    """Write a JSON store atomically. The tmp name is unique per
    call (pid + randomness): two processes saving the same store
    at once must never share — or delete — each other's tmp file
    (a fixed ".tmp" name raises FileNotFoundError on os.replace
    when the other process moves it first)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


def _save_workspaces(store: dict) -> None:
    _atomic_save(WORKSPACES_PATH, store)


def _load_invites() -> dict:
    if INVITES_PATH.exists():
        try:
            with open(INVITES_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("invites"), list):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"invites": []}


def _save_invites(store: dict) -> None:
    _atomic_save(INVITES_PATH, store)


def _load_links() -> dict:
    if SHARE_LINKS_PATH.exists():
        try:
            with open(SHARE_LINKS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("links"), list):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"links": []}


def _save_links(store: dict) -> None:
    _atomic_save(SHARE_LINKS_PATH, store)


def _load_migration() -> dict:
    if MIGRATION_PATH.exists():
        try:
            with open(MIGRATION_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"migrated": False}


def _save_migration(data: dict) -> None:
    _atomic_save(MIGRATION_PATH, data)


def _personal_map() -> dict:
    """email -> personal workspace id, from the durable migration
    record (written by migration AND by lazy personal creation)."""
    return dict(_load_migration().get("personal_workspace_by_email") or {})


def _set_personal_map(email: str, workspace_id: str) -> None:
    data = _load_migration()
    mapping = dict(data.get("personal_workspace_by_email") or {})
    mapping[_norm_email(email)] = workspace_id
    data["personal_workspace_by_email"] = mapping
    _save_migration(data)


def _drop_personal_map(email: str) -> None:
    data = _load_migration()
    mapping = dict(data.get("personal_workspace_by_email") or {})
    mapping.pop(_norm_email(email), None)
    data["personal_workspace_by_email"] = mapping
    _save_migration(data)

# --- workspaces ---------------------------------------------------------------

def _validate_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean:
        raise WorkspaceError(422, "Give the workspace a name.")
    if len(clean) > 100:
        raise WorkspaceError(422, "Workspace name must be at most 100 characters.")
    return clean


def _new_member_row(email: str, role: str, invited_by: str | None,
                    can_post_social: bool = False,
                    cap_minutes: float | None = None) -> dict:
    return {
        "email": _norm_email(email),
        "role": role,
        "can_post_social": bool(can_post_social),
        "cap_minutes": cap_minutes,
        "status": "active",
        "invited_by": _norm_email(invited_by) if invited_by else None,
        "joined_at": _now_iso(),
        "removed_at": None,
        "removed_by": None,
    }


def get_workspace(workspace_id: str) -> dict | None:
    """A copy of the workspace row, or None when unknown."""
    if not workspace_id or not WS_ID_RE.match(str(workspace_id)):
        return None
    with _LOCK:
        ws = _load_workspaces()["workspaces"].get(workspace_id)
    return json.loads(json.dumps(ws)) if ws else None


def seat_limit_for(workspace: dict) -> int | None:
    """The seat limit: the admin per-workspace override wins, else
    the OWNER's plan seats (None = unlimited). A disabled plan never
    makes a workspace seatless — the disabled gate lives at
    payment-order creation, not here."""
    override = workspace.get("seat_limit_override")
    if override is not None:
        return int(override)
    from . import subscriptions as subscriptions_mod

    return subscriptions_mod.effective_plan(workspace["owner_email"]).seats


def seats_used(workspace_id: str, store: dict | None = None) -> int:
    store = store if store is not None else _load_workspaces()
    members = (store.get("members") or {}).get(workspace_id) or []
    return sum(1 for m in members if m.get("status") == "active")


def seats_remaining(workspace_id: str, store: dict | None = None) -> int | None:
    ws = get_workspace(workspace_id)
    if ws is None:
        return None
    limit = seat_limit_for(ws)
    if limit is None:
        return None
    return max(0, int(limit) - seats_used(workspace_id, store))


def list_members(workspace_id: str, include_removed: bool = False) -> list[dict]:
    """Member rows, active first (Owner, Admins, Editors, Viewers),
    then removed rows when asked."""
    with _LOCK:
        members = list((_load_workspaces().get("members") or {}).get(workspace_id) or [])
    active = [m for m in members if m.get("status") == "active"]
    removed = [m for m in members if m.get("status") != "active"]
    active.sort(key=lambda m: (ROLE_RANK.get(m.get("role") or "", 0), m.get("email") or ""),
                reverse=True)
    out = active + (removed if include_removed else [])
    return [json.loads(json.dumps(m)) for m in out]


def get_member(workspace_id: str, email: str) -> dict | None:
    """The ACTIVE member row for an email, or None."""
    email = _norm_email(email)
    with _LOCK:
        members = (_load_workspaces().get("members") or {}).get(workspace_id) or []
    for m in members:
        if m.get("email") == email and m.get("status") == "active":
            return json.loads(json.dumps(m))
    return None


def get_member_row(workspace_id: str, email: str) -> dict | None:
    """The newest member row for an email, whatever its status."""
    email = _norm_email(email)
    with _LOCK:
        members = (_load_workspaces().get("members") or {}).get(workspace_id) or []
    for m in reversed(members):
        if m.get("email") == email:
            return json.loads(json.dumps(m))
    return None


def require_member(workspace_id: str, email: str,
                   min_role: str = "viewer") -> tuple[dict, dict]:
    """The shared gate: (workspace, member). Raises WorkspaceError
    404 for non-members (never confirm the room exists) and 403 for
    insufficient role or a revoked workspace."""
    email = _norm_email(email)
    ws = get_workspace(workspace_id)
    if ws is None or ws.get("status") == "deleted":
        raise WorkspaceError(404, "Workspace not found.")
    member = get_member(workspace_id, email)
    if member is None:
        raise WorkspaceError(404, "Workspace not found.")
    if ws.get("status") == "revoked":
        raise WorkspaceError(403, "WORKSPACE_REVOKED")
    if ROLE_RANK.get(member.get("role") or "", 0) < ROLE_RANK.get(min_role, 1):
        raise WorkspaceError(403, "You do not have permission to do that in this workspace.")
    return ws, member


def list_workspaces_for(email: str) -> list[dict]:
    """Every workspace the caller is an active member of: personal
    first, then by updated_at desc. Each item carries my_role,
    seats_used, seat_limit, owner_email, member_count."""
    email = _norm_email(email)
    with _LOCK:
        store = _load_workspaces()
    out = []
    for ws_id, ws in (store.get("workspaces") or {}).items():
        if ws.get("status") == "deleted":
            continue
        members = (store.get("members") or {}).get(ws_id) or []
        mine = next((m for m in members
                     if m.get("email") == email and m.get("status") == "active"), None)
        if mine is None:
            continue
        out.append({
            "id": ws["id"], "name": ws.get("name"), "kind": ws.get("kind"),
            "my_role": mine.get("role"), "seats_used": seats_used(ws_id, store),
            "seat_limit": seat_limit_for(ws), "owner_email": ws.get("owner_email"),
            "member_count": seats_used(ws_id, store),
            "status": ws.get("status"),
            "updated_at": ws.get("updated_at"),
        })
    out.sort(key=lambda w: (0 if w.get("kind") == "personal" else 1,
                            w.get("updated_at") or ""), reverse=False)
    # Personal first, then updated_at desc within each group.
    personal = [w for w in out if w.get("kind") == "personal"]
    team = sorted([w for w in out if w.get("kind") != "personal"],
                  key=lambda w: w.get("updated_at") or "", reverse=True)
    personal = sorted(personal, key=lambda w: w.get("updated_at") or "", reverse=True)
    return [{k: v for k, v in w.items() if k != "updated_at"} for w in personal + team]


def create_workspace(name: str, owner_email: str, kind: str = "team",
                     created_by_migration: bool = False) -> dict:
    """Create a workspace with its single owner member row."""
    owner_email = _norm_email(owner_email)
    clean = _validate_name(name)
    if kind not in ("personal", "team"):
        raise WorkspaceError(422, "Workspace kind must be personal or team.")
    with _LOCK:
        store = _load_workspaces()
        ws_id = "ws_" + secrets.token_hex(6)
        while ws_id in store["workspaces"]:
            ws_id = "ws_" + secrets.token_hex(6)
        now = _now_iso()
        ws = {
            "id": ws_id, "name": clean, "kind": kind,
            "owner_email": owner_email, "status": "active",
            "seat_limit_override": None,
            "created_at": now, "updated_at": now,
            "created_by_migration": bool(created_by_migration),
        }
        store["workspaces"][ws_id] = ws
        store.setdefault("members", {})[ws_id] = [
            _new_member_row(owner_email, "owner", owner_email)]
        _save_workspaces(store)
    log_event("workspace_created",
              f"Workspace {clean} ({ws_id}) created by {owner_email}.",
              owner_email, ws_id)
    return json.loads(json.dumps(ws))


def rename_workspace(workspace_id: str, name: str, actor: str) -> dict:
    clean = _validate_name(name)
    with _LOCK:
        store = _load_workspaces()
        ws = store["workspaces"].get(workspace_id)
        if ws is None:
            raise WorkspaceError(404, "Workspace not found.")
        ws["name"] = clean
        ws["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("workspace_renamed",
              f'Workspace {workspace_id} renamed to "{clean}" by {actor}.',
              actor, workspace_id)
    return json.loads(json.dumps(ws))


def workspace_view(workspace: dict, member: dict | None = None) -> dict:
    """The Workspace shape (§3.6): server-computed seat limit,
    seats used, and the caller's own role/cap/posting permission."""
    return {
        "id": workspace["id"],
        "name": workspace.get("name"),
        "kind": workspace.get("kind"),
        "owner_email": workspace.get("owner_email"),
        "status": workspace.get("status"),
        "seat_limit": seat_limit_for(workspace),
        "seats_used": seats_used(workspace["id"]),
        "my_role": (member or {}).get("role"),
        "my_cap_minutes": (member or {}).get("cap_minutes"),
        "my_can_post_social": bool((member or {}).get("can_post_social", False)),
        "created_at": workspace.get("created_at"),
        "updated_at": workspace.get("updated_at"),
    }


def member_view(member: dict, cap_used: float | None = None) -> dict:
    """The Member shape (§3.2). cap_used/cap_remaining are computed
    for the current billing-anchored week; without a cap they are
    0 / None."""
    cap = member.get("cap_minutes")
    used = round(float(cap_used or 0), 2)
    return {
        "email": member.get("email"),
        "role": member.get("role"),
        "can_post_social": bool(member.get("can_post_social", False)),
        "cap_minutes": cap,
        "cap_used": used,
        "cap_remaining": (None if cap is None else round(max(0.0, float(cap) - used), 2)),
        "status": member.get("status"),
        "joined_at": member.get("joined_at"),
    }


def member_cap_usage(workspace_id: str, email: str) -> tuple[float, float | None, float | None]:
    """(cap_used, cap_minutes, cap_remaining) for one member in the
    OWNER's billing-anchored week. Used by the member list and the
    workspace usage shape."""
    email = _norm_email(email)
    member = get_member(workspace_id, email)
    if member is None:
        return 0.0, None, None
    cap = member.get("cap_minutes")
    ws = get_workspace(workspace_id)
    if ws is None:
        return 0.0, cap, cap
    from . import subscriptions as subscriptions_mod
    from . import usage_limits as usage_limits_mod

    owner = ws["owner_email"]
    tz_name = usage_limits_mod.get_timezone(owner)
    week_start, week_end = usage_limits_mod.billing_week_window(owner, tz_name)
    used = usage_limits_mod._used_in_window_for_member(
        workspace_id, email, week_start, week_end)
    remaining = None if cap is None else round(max(0.0, float(cap) - used), 2)
    return used, cap, remaining


# --- personal workspace ---------------------------------------------------------

def personal_workspace_id_for(email: str) -> str | None:
    """The caller's personal workspace id, without creating one:
    the durable map first, then a store scan as a fallback."""
    email = _norm_email(email)
    ws_id = _personal_map().get(email)
    if ws_id and get_workspace(ws_id) is not None:
        return ws_id
    with _LOCK:
        store = _load_workspaces()
    for ws_id, ws in (store.get("workspaces") or {}).items():
        if (ws.get("kind") == "personal" and ws.get("owner_email") == email
                and ws.get("status") != "deleted"):
            return ws_id
    return None


def get_or_create_personal_workspace(email: str) -> dict:
    """Lazy personal workspace (same auto-provision pattern as
    subscriptions.get_subscription): one function, one lock,
    idempotent. NOTE: no app code calls this today — production
    relies on the §8.2 migration (admin endpoint
    POST /api/admin/workspaces/migrate) and on
    personal_workspace_id_for for reads. The two workspace suites
    use it as the migration stand-in to provision a personal
    workspace in a fresh env (the public POST /api/workspaces
    creates team workspaces only, so there is no other way to make
    one). Keep it until a lazy-provision call site exists or the
    suites grow their own fixture."""
    email = _norm_email(email)
    with _LOCK:
        existing = personal_workspace_id_for(email)
        if existing:
            ws = get_workspace(existing)
            if ws is not None:
                return ws
        local = email.split("@", 1)[0] or email
        ws = create_workspace(f"{local}'s personal workspace", email,
                              kind="personal", created_by_migration=False)
        _set_personal_map(email, ws["id"])
        return ws


def maybe_reattach_project(project: dict | None) -> dict | None:
    """The only auto-migration in the system (§8.1): a legacy
    project (workspace_id null, user_email set) is re-attached to
    its owner's personal workspace on first sight after a restart,
    using the durable map in workspace_migration.json. Idempotent
    by construction — a project that already has a workspace_id is
    never touched, and the ownerless demo project never moves."""
    if not project or project.get("workspace_id"):
        return project
    if project.get("id") == "demo":
        return project
    owner = _norm_email(project.get("user_email") or "")
    if not owner:
        return project
    ws_id = personal_workspace_id_for(owner)
    if ws_id:
        project["workspace_id"] = ws_id
    return project

# --- member management ----------------------------------------------------------

def _manage_guard(ws: dict, actor_member: dict, target_email: str,
                  target_member: dict | None) -> None:
    """Shared guard for role/cap/posting/remove: the actor must be
    Owner/Admin; nobody manages the Owner or another Admin except
    the Owner; nobody manages themselves on role (cap on self is
    allowed for Owner/Admin — see set_member_cap)."""
    actor_email = _norm_email(actor_member.get("email") or "")
    target_email = _norm_email(target_email)
    if actor_member.get("role") not in ("owner", "admin"):
        raise WorkspaceError(403, "Only the workspace owner or an admin can manage members.")
    if target_member is None:
        raise WorkspaceError(404, "That person is not a member of this workspace.")
    if target_member.get("email") == ws.get("owner_email"):
        raise WorkspaceError(403, "CANNOT_MANAGE_ADMIN")
    if (actor_member.get("role") == "admin"
            and target_member.get("role") == "admin"
            and actor_email != target_email):
        raise WorkspaceError(403, "CANNOT_MANAGE_ADMIN")


def set_member_role(workspace_id: str, target_email: str, role: str,
                    actor_email: str) -> dict:
    """Change a member's role. role 'owner' is 422 (ownership moves
    only via transfer); changing your own role is 403."""
    target_email = _norm_email(target_email)
    actor_email = _norm_email(actor_email)
    role = (role or "").strip().lower()
    if role == "owner":
        raise WorkspaceError(422, "Ownership moves only by transfer — invite them as admin first, then transfer.")
    if role not in ("admin", "editor", "viewer"):
        raise WorkspaceError(422, f"Unknown role: {role}.")
    if actor_email == target_email:
        raise WorkspaceError(403, "You cannot change your own role.")
    ws, actor = require_member(workspace_id, actor_email, min_role="admin")
    target = get_member(workspace_id, target_email)
    _manage_guard(ws, actor, target_email, target)
    with _LOCK:
        store = _load_workspaces()
        row = next((m for m in (store.get("members") or {}).get(workspace_id) or []
                    if m.get("email") == target_email and m.get("status") == "active"), None)
        if row is None:
            raise WorkspaceError(404, "That person is not a member of this workspace.")
        row["role"] = role
        store["workspaces"][workspace_id]["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("member_role_changed",
              f"{target_email} role in workspace {workspace_id} changed to {role} by {actor_email}.",
              actor_email, workspace_id)
    return json.loads(json.dumps(row))


def set_member_cap(workspace_id: str, target_email: str,
                   cap_minutes: float | None, actor_email: str) -> dict:
    """Set/clear a member's weekly cap (None clears). The owner's
    own cap may be set (including by the owner); role changes on
    self stay 403, cap changes on self are allowed for Owner/Admin."""
    target_email = _norm_email(target_email)
    actor_email = _norm_email(actor_email)
    if cap_minutes is not None:
        try:
            cap_minutes = round(float(cap_minutes), 2)
        except (TypeError, ValueError):
            raise WorkspaceError(422, "cap_minutes must be a number of minutes.") from None
        if cap_minutes < 0:
            raise WorkspaceError(422, "cap_minutes cannot be negative.")
    ws, actor = require_member(workspace_id, actor_email, min_role="admin")
    target = get_member(workspace_id, target_email)
    if target is None:
        raise WorkspaceError(404, "That person is not a member of this workspace.")
    if target_email != actor_email:
        _manage_guard(ws, actor, target_email, target)
    with _LOCK:
        store = _load_workspaces()
        row = next((m for m in (store.get("members") or {}).get(workspace_id) or []
                    if m.get("email") == target_email and m.get("status") == "active"), None)
        if row is None:
            raise WorkspaceError(404, "That person is not a member of this workspace.")
        row["cap_minutes"] = cap_minutes
        store["workspaces"][workspace_id]["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("member_cap_set",
              f"{target_email} weekly cap in workspace {workspace_id} set to "
              f"{cap_minutes if cap_minutes is not None else 'none'} minutes by {actor_email}.",
              actor_email, workspace_id)
    return json.loads(json.dumps(row))


def set_member_posting(workspace_id: str, target_email: str,
                       can_post_social: bool, actor_email: str) -> dict:
    """Set a member's social-posting permission."""
    target_email = _norm_email(target_email)
    actor_email = _norm_email(actor_email)
    ws, actor = require_member(workspace_id, actor_email, min_role="admin")
    target = get_member(workspace_id, target_email)
    if target is None:
        raise WorkspaceError(404, "That person is not a member of this workspace.")
    if target_email != actor_email:
        _manage_guard(ws, actor, target_email, target)
    with _LOCK:
        store = _load_workspaces()
        row = next((m for m in (store.get("members") or {}).get(workspace_id) or []
                    if m.get("email") == target_email and m.get("status") == "active"), None)
        if row is None:
            raise WorkspaceError(404, "That person is not a member of this workspace.")
        row["can_post_social"] = bool(can_post_social)
        store["workspaces"][workspace_id]["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("member_post_permission_changed",
              f"{target_email} social posting in workspace {workspace_id} set to "
              f"{bool(can_post_social)} by {actor_email}.",
              actor_email, workspace_id)
    return json.loads(json.dumps(row))


def _remove_member_row(store: dict, workspace_id: str, target_email: str,
                       actor_email: str) -> dict | None:
    """Mark a member row removed (caller holds the lock and has
    already checked the rules)."""
    row = next((m for m in (store.get("members") or {}).get(workspace_id) or []
                if m.get("email") == target_email and m.get("status") == "active"), None)
    if row is None:
        return None
    row["status"] = "removed"
    row["removed_at"] = _now_iso()
    row["removed_by"] = _norm_email(actor_email)
    return row


def remove_member(workspace_id: str, target_email: str, actor_email: str) -> dict:
    """Remove a member (Owner/Admin). Cannot remove the Owner, cannot
    remove another Admin as Admin, cannot remove self (use leave)."""
    target_email = _norm_email(target_email)
    actor_email = _norm_email(actor_email)
    if actor_email == target_email:
        raise WorkspaceError(403, "You cannot remove yourself — leave the workspace instead.")
    ws, actor = require_member(workspace_id, actor_email, min_role="admin")
    if target_email == ws.get("owner_email"):
        raise WorkspaceError(409, "CANNOT_REMOVE_OWNER")
    target = get_member(workspace_id, target_email)
    _manage_guard(ws, actor, target_email, target)
    with _LOCK:
        store = _load_workspaces()
        row = _remove_member_row(store, workspace_id, target_email, actor_email)
        if row is None:
            raise WorkspaceError(404, "That person is not a member of this workspace.")
        store["workspaces"][workspace_id]["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("member_removed",
              f"{target_email} removed from workspace {workspace_id} by {actor_email}.",
              actor_email, workspace_id)
    return {"detail": "Member removed."}


def leave_workspace(workspace_id: str, email: str) -> dict:
    """Leave a workspace. The Owner must transfer first; a personal
    workspace always has its owner (LAST_MEMBER)."""
    email = _norm_email(email)
    ws, member = require_member(workspace_id, email)
    if member.get("role") == "owner":
        raise WorkspaceError(409, "OWNER_MUST_TRANSFER")
    if ws.get("kind") == "personal":
        raise WorkspaceError(409, "LAST_MEMBER")
    with _LOCK:
        store = _load_workspaces()
        row = _remove_member_row(store, workspace_id, email, email)
        if row is None:
            raise WorkspaceError(404, "Workspace not found.")
        store["workspaces"][workspace_id]["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("member_removed",
              f"{email} left workspace {workspace_id}.", email, workspace_id)
    return {"detail": "You left the workspace."}


def transfer_ownership(workspace_id: str, new_owner_email: str,
                       actor_email: str) -> dict:
    """Move ownership to an active Admin member. The old owner
    becomes Admin. Pool, week anchor and storage limit move to the
    new owner on the next call (nothing is migrated — the pool is
    computed from the owner every time)."""
    new_owner_email = _norm_email(new_owner_email)
    actor_email = _norm_email(actor_email)
    ws, actor = require_member(workspace_id, actor_email, min_role="owner")
    if ws.get("kind") == "personal":
        raise WorkspaceError(409, "PERSONAL_WORKSPACE_TRANSFER")
    target = get_member(workspace_id, new_owner_email)
    if target is None:
        raise WorkspaceError(422, "That person is not a member of this workspace.")
    if target.get("role") != "admin":
        raise WorkspaceError(409, "NEW_OWNER_NOT_ADMIN")
    old_owner = ws["owner_email"]
    with _LOCK:
        store = _load_workspaces()
        rows = (store.get("members") or {}).get(workspace_id) or []
        old_row = next((m for m in rows if m.get("email") == old_owner
                        and m.get("status") == "active"), None)
        new_row = next((m for m in rows if m.get("email") == new_owner_email
                        and m.get("status") == "active"), None)
        if old_row is None or new_row is None:
            raise WorkspaceError(404, "Workspace not found.")
        old_row["role"] = "admin"
        new_row["role"] = "owner"
        store["workspaces"][workspace_id]["owner_email"] = new_owner_email
        store["workspaces"][workspace_id]["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("ownership_transferred",
              f"Workspace {workspace_id} ownership moved from {old_owner} to "
              f"{new_owner_email} by {old_owner}.",
              actor_email, workspace_id)
    return get_workspace(workspace_id)


def delete_workspace_record(workspace_id: str, actor_email: str,
                            projects_removed: int = 0) -> dict:
    """Tombstone a team workspace: members/invites/share links are
    removed, workspace buckets are voided. The caller deletes the
    projects + files first and passes the count for the audit line.
    Personal workspaces can never be deleted."""
    actor_email = _norm_email(actor_email)
    ws, actor = require_member(workspace_id, actor_email, min_role="owner")
    if ws.get("kind") == "personal":
        raise WorkspaceError(409, "PERSONAL_WORKSPACE_DELETE")
    with _LOCK:
        store = _load_workspaces()
        row = store["workspaces"].get(workspace_id)
        if row is None:
            raise WorkspaceError(404, "Workspace not found.")
        row["status"] = "deleted"
        row["deleted_at"] = _now_iso()
        row["updated_at"] = _now_iso()
        store["members"].pop(workspace_id, None)
        _save_workspaces(store)
        invites = _load_invites()
        invites["invites"] = [i for i in invites["invites"]
                              if i.get("workspace_id") != workspace_id]
        _save_invites(invites)
        links = _load_links()
        links["links"] = [lk for lk in links["links"]
                          if lk.get("workspace_id") != workspace_id]
        _save_links(links)
    # Void unspent workspace top-up minutes (best effort — the
    # workspace is gone either way).
    try:
        from . import topups as topups_mod

        ws_key = f"ws:{workspace_id}"
        for bucket in topups_mod.list_buckets(ws_key, include_expired=True):
            try:
                topups_mod.revoke_bucket(bucket["id"], "workspace deleted", actor_email)
            except ValueError:
                continue
    except Exception:
        pass
    # The workspace's connected social accounts die with it (§11.5):
    # a deleted workspace's tokens must not linger on disk, and a
    # later workspace must never inherit them.
    try:
        from . import connections as connections_mod

        connections_mod.delete_workspace_connections(workspace_id)
    except Exception:
        pass
    log_event("workspace_deleted",
              f"Workspace {workspace_id} deleted by {actor_email}; "
              f"{projects_removed} projects removed.",
              actor_email, workspace_id)
    return json.loads(json.dumps(row))

# --- invites --------------------------------------------------------------------

def _refresh_invite_statuses(store: dict | None = None) -> bool:
    """Lazy expiry: flip pending invites past expires_at to
    expired (persisted) the first time they are seen. Returns True
    when anything changed."""
    now = datetime.now(timezone.utc)
    store = store if store is not None else _load_invites()
    changed = False
    for inv in store.get("invites") or []:
        if inv.get("status") == "pending":
            exp = _parse_iso(inv.get("expires_at"))
            if exp is not None and exp <= now:
                inv["status"] = "expired"
                changed = True
                log_event("invite_expired",
                          f"Invite {inv.get('id')} for workspace "
                          f"{inv.get('workspace_id')} expired.",
                          "system", inv.get("workspace_id"))
    if changed:
        _save_invites(store)
    return changed


def invite_view(invite: dict, workspace_name: str | None = None) -> dict:
    """The public invite shape — no token, no token hash, ever."""
    return {
        "id": invite.get("id"),
        "workspace_id": invite.get("workspace_id"),
        "workspace_name": workspace_name,
        "email": invite.get("email"),
        "role": invite.get("role"),
        "can_post_social": bool(invite.get("can_post_social", False)),
        "status": invite.get("status"),
        "invited_by": invite.get("invited_by"),
        "created_at": invite.get("created_at"),
        "expires_at": invite.get("expires_at"),
        "accepted_at": invite.get("accepted_at"),
    }


def create_invite(workspace_id: str, email: str, role: str,
                  can_post_social: bool, invited_by: str) -> tuple[dict, str]:
    """Create an invite. Returns (invite_public, raw_token). Seats
    are NOT checked here — they are taken at accept (§1.3). The raw
    token is returned once, to the inviter, so it can be shared by
    hand when email is not configured."""
    email = _norm_email(email)
    invited_by = _norm_email(invited_by)
    role = (role or "").strip().lower()
    if "@" not in email or not email:
        raise WorkspaceError(422, "Give a valid email address to invite.")
    if role == "owner":
        raise WorkspaceError(422, "CANNOT_INVITE_OWNER")
    if role not in INVITE_ROLES:
        raise WorkspaceError(422, f"Unknown role: {role}.")
    ws = get_workspace(workspace_id)
    if ws is None:
        raise WorkspaceError(404, "Workspace not found.")
    if ws.get("kind") == "personal":
        raise WorkspaceError(422, "PERSONAL_WORKSPACE")
    if get_member(workspace_id, email) is not None:
        raise WorkspaceError(409, "ALREADY_MEMBER")
    with _LOCK:
        store = _load_invites()
        _refresh_invite_statuses(store)
        for inv in store.get("invites") or []:
            if (inv.get("workspace_id") == workspace_id
                    and inv.get("email") == email
                    and inv.get("status") == "pending"):
                raise WorkspaceError(409, "INVITE_ALREADY_PENDING")
        raw_token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        invite = {
            "id": "inv_" + secrets.token_hex(6),
            "workspace_id": workspace_id,
            "email": email,
            "role": role,
            "can_post_social": bool(can_post_social),
            "token_hash": _hash_token(raw_token),
            "token_enc": _encrypt_token(raw_token),
            "status": "pending",
            "invited_by": invited_by,
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(days=INVITE_TTL_DAYS)).isoformat(),
            "accepted_at": None,
            "revoked_at": None,
            "revoked_by": None,
            "resent_count": 0,
            "last_sent_at": now.isoformat(),
        }
        store.setdefault("invites", []).append(invite)
        _save_invites(store)
    log_event("member_invited",
              f"Invite to {email} for workspace {workspace_id} as {role} by {invited_by}.",
              invited_by, workspace_id)
    remaining = seats_remaining(workspace_id)
    public = invite_view(invite, ws.get("name"))
    public["seats_remaining"] = remaining
    return public, raw_token


def list_invites(workspace_id: str, status: str | None = None) -> list[dict]:
    with _LOCK:
        store = _load_invites()
        _refresh_invite_statuses(store)
        store = _load_invites()
    ws = get_workspace(workspace_id)
    out = [i for i in store.get("invites") or []
           if i.get("workspace_id") == workspace_id
           and (status is None or i.get("status") == status)]
    out.sort(key=lambda i: i.get("created_at") or "", reverse=True)
    return [invite_view(i, (ws or {}).get("name")) for i in out]


def _find_invite_by_hash(token_hash: str) -> dict | None:
    store = _load_invites()
    for inv in store.get("invites") or []:
        if hmac.compare_digest(str(inv.get("token_hash") or ""), token_hash):
            return json.loads(json.dumps(inv))
    return None


def find_invite_by_token(raw_token: str) -> dict | None:
    """Look an invite up by its raw token (hash + constant-time
    compare). Returns a copy, or None when unknown."""
    if not raw_token:
        return None
    return _find_invite_by_hash(_hash_token(raw_token))


def accept_invite(raw_token: str, email: str) -> tuple[dict, dict]:
    """Accept an invite: token known (404), pending (410/409),
    email matches (422 EMAIL_MISMATCH), email verified when
    verification is on (422 EMAIL_NOT_VERIFIED), not already a
    member (409 ALREADY_MEMBER), seat available (409 SEAT_LIMIT).
    The seat check + member insert + invite flip happen under one
    lock. The invite's can_post_social is copied VERBATIM onto the
    member row. Returns (workspace, member)."""
    email = _norm_email(email)
    with _LOCK:
        invite = find_invite_by_token(raw_token)
        if invite is None:
            raise WorkspaceError(404, "Invite not found.")
        store = _load_invites()
        _refresh_invite_statuses(store)
        invite = next((i for i in store.get("invites") or []
                       if i.get("id") == invite.get("id")), None)
        if invite is None:
            raise WorkspaceError(404, "Invite not found.")
        if invite.get("status") == "expired":
            raise WorkspaceError(410, "INVITE_EXPIRED")
        if invite.get("status") in ("accepted", "revoked"):
            raise WorkspaceError(409, "INVITE_ALREADY_USED")
        if invite.get("status") != "pending":
            raise WorkspaceError(409, "INVITE_ALREADY_USED")
        if _norm_email(invite.get("email") or "") != email:
            raise WorkspaceError(422, "EMAIL_MISMATCH")
        # Email verification: reuse the referrals gate — verified
        # email, or verification turned off (then every account
        # counts as confirmed).
        try:
            from . import referrals as referrals_mod

            if not referrals_mod.referee_is_confirmed(email):
                raise WorkspaceError(
                    422, "Verify your email first, then accept the invite.")
        except WorkspaceError:
            raise
        except Exception:
            pass
        ws_id = invite["workspace_id"]
        ws = get_workspace(ws_id)
        if ws is None or ws.get("status") == "deleted":
            raise WorkspaceError(404, "Workspace not found.")
        if ws.get("status") == "revoked":
            raise WorkspaceError(403, "WORKSPACE_REVOKED")
        if get_member(ws_id, email) is not None:
            raise WorkspaceError(409, "ALREADY_MEMBER")
        limit = seat_limit_for(ws)
        if limit is not None and seats_used(ws_id) >= int(limit):
            raise WorkspaceError(409, SEAT_FULL_MESSAGE)
        # One locked section: member row + invite flip.
        wstore = _load_workspaces()
        row = _new_member_row(email, invite["role"], invite.get("invited_by"),
                              can_post_social=bool(invite.get("can_post_social", False)))
        wstore.setdefault("members", {}).setdefault(ws_id, []).append(row)
        wstore["workspaces"][ws_id]["updated_at"] = _now_iso()
        _save_workspaces(wstore)
        for inv in store.get("invites") or []:
            if inv.get("id") == invite.get("id"):
                inv["status"] = "accepted"
                inv["accepted_at"] = _now_iso()
        _save_invites(store)
    log_event("invite_accepted",
              f"{email} joined workspace {ws_id} as {invite.get('role')}.",
              email, ws_id)
    return get_workspace(ws_id), json.loads(json.dumps(row))


def revoke_invite(workspace_id: str, invite_id: str, actor_email: str) -> dict:
    actor_email = _norm_email(actor_email)
    with _LOCK:
        store = _load_invites()
        _refresh_invite_statuses(store)
        inv = next((i for i in store.get("invites") or []
                    if i.get("id") == invite_id
                    and i.get("workspace_id") == workspace_id), None)
        if inv is None:
            raise WorkspaceError(404, "Invite not found.")
        if inv.get("status") != "pending":
            raise WorkspaceError(409, "That invite is no longer pending.")
        inv["status"] = "revoked"
        inv["revoked_at"] = _now_iso()
        inv["revoked_by"] = actor_email
        _save_invites(store)
    log_event("invite_revoked",
              f"Invite {invite_id} for workspace {workspace_id} revoked by {actor_email}.",
              actor_email, workspace_id)
    return {"detail": "Invite revoked."}


def resend_invite(workspace_id: str, invite_id: str,
                  actor_email: str) -> tuple[dict, str | None]:
    """Resend an invite (decided 2026-11-26).

    - Pending + unexpired: the SAME token and link, same expiry.
    - Accepted or expired: a FRESH token is minted (new token_hash
      / token_enc, status back to pending, fresh expiry) and the
      old link stops working.
    - Revoked: stays blocked (409).
    At most 3 resends per invite per 24 hours — the 4th answers
    429. The cap counts resends, not tokens: it is checked before
    any minting, and the count is never reset by a fresh mint.
    Returns (invite_public, raw_token_or_None): the raw token is
    returned in-process only so the caller can rebuild the emailed
    link; it is never part of an HTTP response body except through
    the email itself."""
    actor_email = _norm_email(actor_email)
    with _LOCK:
        store = _load_invites()
        _refresh_invite_statuses(store)
        inv = next((i for i in store.get("invites") or []
                    if i.get("id") == invite_id
                    and i.get("workspace_id") == workspace_id), None)
        if inv is None:
            raise WorkspaceError(404, "Invite not found.")
        if inv.get("status") == "revoked":
            raise WorkspaceError(409, "That invite is no longer pending.")
        if inv.get("status") not in ("pending", "accepted", "expired"):
            raise WorkspaceError(409, "That invite is no longer pending.")
        last_sent = _parse_iso(inv.get("last_sent_at"))
        now = datetime.now(timezone.utc)
        if (int(inv.get("resent_count") or 0) >= 3 and last_sent is not None
                and (now - last_sent) < timedelta(hours=24)):
            raise WorkspaceError(429, "Too many resends — try again tomorrow.")
        if last_sent is not None and (now - last_sent) >= timedelta(hours=24):
            inv["resent_count"] = 0
        inv["resent_count"] = int(inv.get("resent_count") or 0) + 1
        inv["last_sent_at"] = now.isoformat()
        if inv.get("status") in ("accepted", "expired"):
            # Fresh token: the old link dies (its hash is replaced)
            # and the invite is pending again with a fresh expiry.
            raw_token = secrets.token_urlsafe(32)
            inv["token_hash"] = _hash_token(raw_token)
            inv["token_enc"] = _encrypt_token(raw_token)
            inv["status"] = "pending"
            inv["expires_at"] = (now + timedelta(days=INVITE_TTL_DAYS)).isoformat()
            inv["accepted_at"] = None
        else:
            raw_token = _decrypt_token(inv.get("token_enc") or "")
        _save_invites(store)
    log_event("invite_resent",
              f"Invite {invite_id} for workspace {workspace_id} resent by "
              f"{actor_email} (count {inv.get('resent_count')}).",
              actor_email, workspace_id)
    ws = get_workspace(workspace_id)
    return invite_view(inv, (ws or {}).get("name")), (raw_token or None)


# --- share links --------------------------------------------------------------

def _refresh_link_statuses(store: dict | None = None) -> bool:
    """Lazy expiry for share links (same pattern as invites)."""
    now = datetime.now(timezone.utc)
    store = store if store is not None else _load_links()
    changed = False
    for link in store.get("links") or []:
        if link.get("revoked_at") is None and link.get("status") != "expired":
            exp = _parse_iso(link.get("expires_at"))
            if exp is not None and exp <= now:
                link["status"] = "expired"
                changed = True
                log_event("share_link_expired",
                          f"Share link {link.get('id')} expired.",
                          "system", link.get("workspace_id"))
    if changed:
        _save_links(store)
    return changed


def share_link_view(link: dict, project_name: str | None = None) -> dict:
    """The public share-link shape — no token, no token hash."""
    return {
        "id": link.get("id"),
        "workspace_id": link.get("workspace_id"),
        "project_id": link.get("project_id"),
        "project_name": project_name,
        "created_by": link.get("created_by"),
        "created_at": link.get("created_at"),
        "expires_at": link.get("expires_at"),
        "revoked_at": link.get("revoked_at"),
        "view_count": int(link.get("view_count") or 0),
        "last_viewed_at": link.get("last_viewed_at"),
    }


def create_share_link(workspace_id: str, project_id: str, created_by: str,
                      expires_in_days: int | None = None) -> tuple[dict, str]:
    """Create a share link. Returns (share_link_public, raw_token) —
    the ONLY place a raw share token is ever returned."""
    created_by = _norm_email(created_by)
    days = SHARE_DEFAULT_DAYS if expires_in_days is None else expires_in_days
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise WorkspaceError(422, "SHARE_EXPIRY_TOO_LONG") from None
    if days < 1 or days > SHARE_MAX_DAYS:
        raise WorkspaceError(422, "SHARE_EXPIRY_TOO_LONG")
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with _LOCK:
        store = _load_links()
        link = {
            "id": "sl_" + secrets.token_hex(6),
            "workspace_id": workspace_id,
            "project_id": project_id,
            "token_hash": _hash_token(raw_token),
            "created_by": created_by,
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(days=days)).isoformat(),
            "revoked_at": None,
            "revoked_by": None,
            "view_count": 0,
            "last_viewed_at": None,
            "status": "active",
        }
        store.setdefault("links", []).append(link)
        _save_links(store)
    log_event("share_link_created",
              f"Share link {link['id']} for project {project_id} in workspace "
              f"{workspace_id} created by {created_by}, expires "
              f"{link['expires_at'][:10]}.",
              created_by, workspace_id)
    return share_link_view(link), raw_token


def list_share_links(workspace_id: str, project_id: str | None = None) -> list[dict]:
    with _LOCK:
        store = _load_links()
        _refresh_link_statuses(store)
        store = _load_links()
    out = [lk for lk in store.get("links") or []
           if lk.get("workspace_id") == workspace_id
           and (project_id is None or lk.get("project_id") == project_id)]
    out.sort(key=lambda lk: lk.get("created_at") or "", reverse=True)
    return [share_link_view(lk) for lk in out]


def find_share_link_by_token(raw_token: str) -> dict | None:
    """Look a share link up by its raw token. Unknown, expired and
    revoked all answer the same way to the caller (404) — this
    helper returns None for expired/revoked so the endpoint cannot
    tell them apart either."""
    if not raw_token:
        return None
    token_hash = _hash_token(raw_token)
    with _LOCK:
        store = _load_links()
        _refresh_link_statuses(store)
        store = _load_links()
    for link in store.get("links") or []:
        if hmac.compare_digest(str(link.get("token_hash") or ""), token_hash):
            if link.get("revoked_at") is not None or link.get("status") == "expired":
                return None
            return json.loads(json.dumps(link))
    return None


def record_share_view(link_id: str) -> None:
    with _LOCK:
        store = _load_links()
        link = next((lk for lk in store.get("links") or []
                     if lk.get("id") == link_id), None)
        if link is None:
            return
        link["view_count"] = int(link.get("view_count") or 0) + 1
        link["last_viewed_at"] = _now_iso()
        _save_links(store)


def revoke_share_link(workspace_id: str, link_id: str, actor_email: str) -> dict:
    """Revoke a share link. The caller also calls
    signed_urls.revoke_for_path() for every file of the project so
    already-minted media URLs die immediately."""
    actor_email = _norm_email(actor_email)
    with _LOCK:
        store = _load_links()
        _refresh_link_statuses(store)
        link = next((lk for lk in store.get("links") or []
                     if lk.get("id") == link_id
                     and lk.get("workspace_id") == workspace_id), None)
        if link is None:
            raise WorkspaceError(404, "Share link not found.")
        if link.get("revoked_at") is not None or link.get("status") == "expired":
            raise WorkspaceError(409, "That share link is already revoked or expired.")
        link["revoked_at"] = _now_iso()
        link["revoked_by"] = actor_email
        link["status"] = "revoked"
        _save_links(store)
    log_event("share_link_revoked",
              f"Share link {link_id} revoked by {actor_email}.",
              actor_email, workspace_id)
    # Return the link record (not just a detail string): the caller
    # needs project_id to revoke the signed media URLs minted for
    # that project's files.
    return json.loads(json.dumps(link))

# --- migration + rollback -------------------------------------------------------

def migration_status() -> dict:
    """The stored workspace_migration.json summary, or
    {"migrated": false} when migration has never run."""
    data = _load_migration()
    if not data.get("migrated"):
        return {"migrated": False}
    return json.loads(json.dumps(data))


def run_migration() -> dict:
    """Create one personal workspace per existing user and move
    their projects into it. Admin-triggered ONLY (no auto-run, no
    startup hook). Idempotent: a second run returns the stored
    summary with already_migrated=True; an interrupted run skips
    every email that already has a personal workspace and finishes
    the rest. A failure for one user is recorded and the run
    continues. Ledger rows are NOT moved; top-up buckets are NOT
    moved; brand kit / connections are NOT moved (they are already
    keyed by the owner's email). The seeded demo project is never
    moved (it has no owner)."""
    with _LOCK:
        existing = _load_migration()
        if existing.get("migrated") is True:
            out = dict(existing)
            out["already_migrated"] = True
            return out
        from . import projects as projects_mod
        from . import subscriptions as subscriptions_mod

        emails: set[str] = set()
        try:
            for sub in subscriptions_mod.list_subscriptions():
                if sub.get("email"):
                    emails.add(_norm_email(sub["email"]))
        except Exception:
            pass
        for project in list(projects_mod.PROJECTS.values()):
            owner = _norm_email(project.get("user_email") or "")
            if owner:
                emails.add(owner)
        created = 0
        moved = 0
        failures: list[dict] = []
        mapping = dict(existing.get("personal_workspace_by_email") or {})
        store = _load_workspaces()
        for email in sorted(emails):
            try:
                personal = next(
                    (ws for ws in (store.get("workspaces") or {}).values()
                     if ws.get("kind") == "personal"
                     and ws.get("owner_email") == email
                     and ws.get("status") != "deleted"),
                    None)
                if personal is None:
                    local = email.split("@", 1)[0] or email
                    personal = {
                        "id": "ws_" + secrets.token_hex(6),
                        "name": f"{local}'s personal workspace",
                        "kind": "personal",
                        "owner_email": email,
                        "status": "active",
                        "seat_limit_override": None,
                        "created_at": _now_iso(),
                        "updated_at": _now_iso(),
                        "created_by_migration": True,
                    }
                    while personal["id"] in store["workspaces"]:
                        personal["id"] = "ws_" + secrets.token_hex(6)
                    store["workspaces"][personal["id"]] = personal
                    store.setdefault("members", {})[personal["id"]] = [
                        _new_member_row(email, "owner", email)]
                    created += 1
                mapping[email] = personal["id"]
                for project in list(projects_mod.PROJECTS.values()):
                    if (project.get("id") == "demo"
                            or not project.get("user_email")
                            or _norm_email(project.get("user_email") or "") != email):
                        continue
                    if not project.get("workspace_id"):
                        project["workspace_id"] = personal["id"]
                        moved += 1
            except Exception as e:  # noqa: BLE001 — one user must not abort the run
                failures.append({"email": email, "error": str(e)[:200]})
        _save_workspaces(store)
        summary = {
            "migrated": True,
            "migrated_at": _now_iso(),
            "workspaces_created": created,
            "projects_moved": moved,
            "users_seen": len(emails),
            "demo_skipped": True,
            "failures": failures,
            "rollback": False,
            "personal_workspace_by_email": mapping,
        }
        _save_migration(summary)
    log_event("workspace_migrated",
              f"Migration created {created} personal workspaces, moved {moved} projects.",
              "system", None)
    return json.loads(json.dumps(summary))


def rollback_migration() -> dict:
    """Data rollback: remove migration-created personal workspaces
    that are still just the owner's own moved projects, and set
    their projects' workspace_id back to null. Any workspace that
    gained a second member, a pending invite, a share link, or a
    project from another member is a BLOCKER: the endpoint answers
    409 listing every blocker and rolls back NOTHING. Team
    workspaces are never touched."""
    with _LOCK:
        existing = _load_migration()
        if existing.get("migrated") is not True:
            raise WorkspaceError(409, "Workspace migration has not run.")
        from . import projects as projects_mod

        store = _load_workspaces()
        invites = _load_invites()
        links = _load_links()
        migration_ws = [ws for ws in (store.get("workspaces") or {}).values()
                        if ws.get("created_by_migration") is True
                        and ws.get("status") != "deleted"]
        blockers: list[dict] = []
        for ws in migration_ws:
            ws_id = ws["id"]
            members = [m for m in (store.get("members") or {}).get(ws_id) or []
                       if m.get("status") == "active"]
            reasons = []
            if len(members) != 1:
                reasons.append("has extra members")
            if any(i.get("workspace_id") == ws_id and i.get("status") == "pending"
                   for i in invites.get("invites") or []):
                reasons.append("has pending invites")
            if any(lk.get("workspace_id") == ws_id for lk in links.get("links") or []):
                reasons.append("has share links")
            if any(p.get("workspace_id") == ws_id
                   and _norm_email(p.get("user_email") or "") != ws.get("owner_email")
                   for p in projects_mod.PROJECTS.values()):
                reasons.append("has projects from other members")
            if reasons:
                blockers.append({"workspace_id": ws_id,
                                 "reason": "; ".join(reasons)})
        if blockers:
            raise WorkspaceError(
                409, "Some workspaces cannot be rolled back.",
                data={"blockers": blockers})
        removed = 0
        restored = 0
        mapping = dict(existing.get("personal_workspace_by_email") or {})
        for ws in migration_ws:
            ws_id = ws["id"]
            for project in list(projects_mod.PROJECTS.values()):
                if project.get("workspace_id") == ws_id:
                    project["workspace_id"] = None
                    restored += 1
            store["workspaces"].pop(ws_id, None)
            store.get("members", {}).pop(ws_id, None)
            mapping.pop(ws.get("owner_email"), None)
            removed += 1
        _save_workspaces(store)
        summary = {
            "migrated": False,
            "rollback": True,
            "rolled_back_at": _now_iso(),
            "workspaces_removed": removed,
            "projects_restored": restored,
            "personal_workspace_by_email": mapping,
        }
        _save_migration(summary)
    log_event("workspace_rollback",
              f"Rollback removed {removed} personal workspaces, restored "
              f"{restored} projects.",
              "system", None)
    return json.loads(json.dumps(summary))


# --- admin helpers --------------------------------------------------------------

def admin_list_workspaces(search: str | None = None, status: str | None = None,
                          limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    """Every workspace (a platform admin may read any of them),
    with project counts. Search matches name or owner email."""
    from . import projects as projects_mod

    search = (search or "").strip().lower()
    with _LOCK:
        store = _load_workspaces()
    rows = []
    project_counts: dict[str, int] = {}
    for project in projects_mod.PROJECTS.values():
        ws_id = project.get("workspace_id")
        if ws_id:
            project_counts[ws_id] = project_counts.get(ws_id, 0) + 1
    for ws in (store.get("workspaces") or {}).values():
        if status and ws.get("status") != status:
            continue
        if search and search not in (ws.get("name") or "").lower() \
                and search not in (ws.get("owner_email") or "").lower():
            continue
        rows.append({
            "id": ws["id"], "name": ws.get("name"), "kind": ws.get("kind"),
            "owner_email": ws.get("owner_email"), "status": ws.get("status"),
            "seats_used": seats_used(ws["id"], store),
            "seat_limit": seat_limit_for(ws),
            "member_count": seats_used(ws["id"], store),
            "project_count": project_counts.get(ws["id"], 0),
            "created_at": ws.get("created_at"),
        })
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    return rows[offset:offset + max(1, limit)], total


def admin_set_revoked(workspace_id: str, revoked: bool, reason: str,
                      admin_email: str) -> dict:
    """Revoke (members lose access immediately, nothing deleted) or
    restore a workspace. reason is required."""
    reason = (reason or "").strip()
    if not reason:
        raise WorkspaceError(422, "A revoke/restore needs a reason.")
    with _LOCK:
        store = _load_workspaces()
        ws = store["workspaces"].get(workspace_id)
        if ws is None:
            raise WorkspaceError(404, "Workspace not found.")
        if revoked and ws.get("status") == "revoked":
            raise WorkspaceError(409, "Workspace is already revoked.")
        if revoked and ws.get("status") == "deleted":
            raise WorkspaceError(409, "Workspace is deleted.")
        if not revoked and ws.get("status") != "revoked":
            raise WorkspaceError(409, "Workspace is not revoked.")
        ws["status"] = "revoked" if revoked else "active"
        ws["updated_at"] = _now_iso()
        _save_workspaces(store)
    event = "workspace_revoked" if revoked else "workspace_restored"
    verb = "revoked" if revoked else "restored"
    log_event(event,
              f"Workspace {workspace_id} {verb} by admin {admin_email}; reason: {reason}.",
              admin_email, workspace_id)
    return get_workspace(workspace_id)


def admin_set_seat_override(workspace_id: str, override: int | None,
                            admin_email: str) -> dict:
    """Set (or clear with null) the per-workspace seat override.
    Lowering it below the current member count removes nobody — it
    blocks the next invite accept with SEAT_LIMIT."""
    if override is not None:
        try:
            override = int(override)
        except (TypeError, ValueError):
            raise WorkspaceError(422, "seat_limit_override must be a whole number.") from None
        if override < 1:
            raise WorkspaceError(422, "seat_limit_override must be at least 1.")
    with _LOCK:
        store = _load_workspaces()
        ws = store["workspaces"].get(workspace_id)
        if ws is None:
            raise WorkspaceError(404, "Workspace not found.")
        ws["seat_limit_override"] = override
        ws["updated_at"] = _now_iso()
        _save_workspaces(store)
    log_event("workspace_seat_override_set",
              f"Workspace {workspace_id} seat override set to "
              f"{override if override is not None else 'cleared'} by admin {admin_email}.",
              admin_email, workspace_id)
    return get_workspace(workspace_id)
