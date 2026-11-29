"""Anti-cheat / points / lockout / ban system (redesign 2026-11-27).

The old design is superseded: points used to land on the TARGET
account, wrong passwords could auto-ban a victim, and everything
lived in local JSON files. The new rules:

- Points go to the ACTOR (the IP and device making the attempt),
  never to the targeted account. A wrong password gives the target
  account NO points — only a progressive login lock (below).
- Progressive lock (per email, created for ANY attempted email so a
  wrong password for an unknown address behaves identically):
  1-2 failures normal error; 3rd failure turns on a human check
  (Turnstile when active); 5th failure locks 15 minutes; the next
  lock inside a rolling 24 hours is 1 hour, then 24 hours. Never
  permanent. A successful login or a password reset clears the lock.
  The owner on a trusted device (a device already bound to the
  account) can still get in while locked.
- Actor thresholds (admin editable, stored in settings): score >=
  flag points (default 100) flags the actor for review; score >=
  block points (default 150) blocks the ACTOR (IP/device) for up to
  24 hours (default 24). Points expire after 24 hours. Temp-block
  counts use a rolling 30 days; reaching the ban limit (default 2,
  minimum 2) only flags the actor for admin ban review — it never
  bans anything by itself.
- Serious signals (confirmed referral abuse, payment fraud, repeated
  copyright violations) create "suspended pending review": login is
  blocked, data is kept, the admin is alerted, and a decision is due
  within 24 hours (a reminder fires when overdue).
- Permanent ban: admin action ONLY, with a required reason. Never
  automatic. Unban clears every active block, counter and flag for
  the account in one audited action.

All security state lives in Supabase (security_store.py) — no JSON
files, no in-memory-only state. A store error is treated as "no
record" (fail open, like the old JSON store) and logged loudly;
nothing here ever raises into a request path.

Messages: a wrong email or password always gets the same generic
message. A suspended/banned message is shown ONLY after the correct
password was verified. Nothing here accuses anyone, and nothing
reveals whether an email exists.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from . import security_store as store

logger = logging.getLogger(__name__)

# --- thresholds (defaults; admin editable, stored in settings) --------
DEFAULT_FLAG_POINTS = 100
DEFAULT_BLOCK_POINTS = 150
DEFAULT_BLOCK_HOURS = 24
DEFAULT_BAN_LIMIT = 2
MIN_BAN_LIMIT = 2
MAX_BAN_LIMIT = 10
MAX_BLOCK_HOURS = 24

# --- progressive login lock --------------------------------------------
HUMAN_CHECK_AFTER = 3
LOCK_AFTER = 5
LOCK_DURATIONS = (15 * 60, 60 * 60, 24 * 60 * 60)  # 15 min, 1 h, 24 h
LOCK_WINDOW_SECONDS = 24 * 3600  # rolling window for lock escalation

# --- points ---------------------------------------------------------------
POINTS_WINDOW_SECONDS = 24 * 3600  # points expire after 24 hours
TEMP_BLOCK_WINDOW_DAYS = 30  # temp-block counts use a rolling 30 days
REFERRAL_ABUSE_SUSPEND_AFTER = 3  # repeated confirmed abuse -> suspension

# Points per event, on the ACTOR only. A lone mistake never flags
# anyone: 10 failed logins from one actor = 100 -> flag; 15 = 150
# -> actor block. Failed logins never score on the target account.
RULE_POINTS = {
    "failed_login": 10,
    "failed_admin_login": 15,
    "rapid_register": 15,
    "referral_abuse": 25,
    "rate_limit_burst": 5,
    "plan_limit_exceeded": 10,
    "multi_account_device": 25,
}

RULE_LABELS = {
    "failed_login": "Repeated failed logins",
    "failed_admin_login": "Repeated failed admin logins",
    "rapid_register": "Many registrations in 24h",
    "referral_abuse": "Referral abuse attempt",
    "rate_limit_burst": "Rate-limit (429) burst",
    "plan_limit_exceeded": "Upload past the plan limit",
    "multi_account_device": "Second account on one device",
    "ban_candidate": "Actor reached the ban-review limit",
}

# --- user-facing messages (exact wording; see module docstring) --------
GENERIC_LOGIN_ERROR = "Incorrect email or password."
LOCKED_MESSAGE = "Too many attempts. Try again later or reset your password."
ACTOR_BLOCKED_MESSAGE = (
    "Too many suspicious attempts from this device or network. Try again later."
)
DEVICE_NOTICE_MESSAGE = (
    "This device is linked to another ShortSage account. "
    "Request unbind to use it here."
)

DEFAULT_SUPPORT_EMAIL = "shortsage.app@gmail.com"

# Settings file (same admin_settings.json every other admin setting
# uses). Env override mirrors the old anticheat settings location.
_SETTINGS_DIR_ENV = os.environ.get("SHORTSAGE_ANTICHEAT_DATA_DIR")
_SETTINGS_DIR = Path(_SETTINGS_DIR_ENV) if _SETTINGS_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = _SETTINGS_DIR / "admin_settings.json"

_NOW_OVERRIDE: int | None = None  # tests only: freeze "now"


def set_now_override(epoch_seconds: int | None) -> None:
    """Tests only: freeze time for decay/lock tests. None clears it."""
    global _NOW_OVERRIDE
    _NOW_OVERRIDE = int(epoch_seconds) if epoch_seconds is not None else None


def _now() -> int:
    return _NOW_OVERRIDE if _NOW_OVERRIDE is not None else int(time.time())


def _iso(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat()


def _parse_ts(value) -> int | None:
    """ISO timestamp (or epoch) -> epoch seconds, None when unparsable."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return int(datetime.fromisoformat(text).timestamp())
    except (ValueError, TypeError, OverflowError):
        return None


def get_support_contact() -> str:
    """The support email from admin_settings.json ("support" section),
    or the default when unset/invalid. Never raises."""
    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        email = (settings.get("support") or {}).get("support_email") or ""
        email = str(email).strip()
        if email and "@" in email:
            return email
    except (FileNotFoundError, json.JSONDecodeError, OSError, AttributeError):
        pass
    return DEFAULT_SUPPORT_EMAIL


def suspended_message() -> str:
    return (
        "Your account is suspended. Contact support to appeal. "
        f"(Support: {get_support_contact()})"
    )


def banned_message() -> str:
    return (
        "Your account is banned. Contact support to appeal. "
        f"(Support: {get_support_contact()})"
    )


# Backwards-compatible name (the old module exposed it).
BLOCKED_MESSAGE = ACTOR_BLOCKED_MESSAGE


class UnblockRequest(BaseModel):
    identity: str


def _identity_key(kind: str, value: str | None) -> str | None:
    value = (value or "").strip().lower()
    if not value:
        return None
    return f"{kind}:{value}"


def email_key(email: str | None) -> str | None:
    return _identity_key("email", email)


def device_key(device_id: str | None) -> str | None:
    return _identity_key("device", device_id)


def ip_key(ip: str | None) -> str | None:
    return _identity_key("ip", ip)


# --- settings (thresholds) ------------------------------------------------

def get_thresholds() -> dict:
    """Admin-editable thresholds. Missing/malformed values fall back
    to the defaults, never a crash."""
    defaults = {
        "flag_points": DEFAULT_FLAG_POINTS,
        "block_points": DEFAULT_BLOCK_POINTS,
        "block_hours": DEFAULT_BLOCK_HOURS,
        "ban_limit": DEFAULT_BAN_LIMIT,
    }
    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        saved = (settings or {}).get("anticheat") or {}
    except (FileNotFoundError, json.JSONDecodeError, OSError, AttributeError):
        return defaults
    out = dict(defaults)
    try:
        flag = int(saved.get("flag_points", defaults["flag_points"]))
        if flag >= 1:
            out["flag_points"] = flag
    except (TypeError, ValueError):
        pass
    try:
        block = int(saved.get("block_points", defaults["block_points"]))
        if block > out["flag_points"]:
            out["block_points"] = block
    except (TypeError, ValueError):
        pass
    try:
        hours = int(saved.get("block_hours", defaults["block_hours"]))
        if 1 <= hours <= MAX_BLOCK_HOURS:
            out["block_hours"] = hours
    except (TypeError, ValueError):
        pass
    try:
        limit = int(saved.get("ban_limit", defaults["ban_limit"]))
        if MIN_BAN_LIMIT <= limit <= MAX_BAN_LIMIT:
            out["ban_limit"] = limit
    except (TypeError, ValueError):
        pass
    return out


def set_thresholds(patch: dict, confirmed: bool = False) -> dict:
    """Admin-only: persist new thresholds. ``confirmed`` must be True
    (the admin UI asks for confirmation). The ban limit rejects
    values below 2. Raises ValueError for anything invalid. The
    caller writes the audit row."""
    if not confirmed:
        raise ValueError("Changing these limits needs confirmation. Confirm and try again.")
    current = get_thresholds()
    merged = dict(current)
    for key in ("flag_points", "block_points", "block_hours", "ban_limit"):
        if key in patch and patch[key] is not None:
            try:
                merged[key] = int(patch[key])
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a whole number.") from None
    if merged["flag_points"] < 1:
        raise ValueError("flag_points must be at least 1.")
    if merged["block_points"] <= merged["flag_points"]:
        raise ValueError("block_points must be greater than flag_points.")
    if not 1 <= merged["block_hours"] <= MAX_BLOCK_HOURS:
        raise ValueError(f"block_hours must be between 1 and {MAX_BLOCK_HOURS}.")
    if not MIN_BAN_LIMIT <= merged["ban_limit"] <= MAX_BAN_LIMIT:
        raise ValueError(f"ban_limit must be between {MIN_BAN_LIMIT} and {MAX_BAN_LIMIT}.")
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if not isinstance(settings, dict):
            settings = {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        settings = {}
    settings["anticheat"] = merged
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)
    return merged


# --- audit ------------------------------------------------------------------

def audit(action: str, actor: str | None, target: str | None, detail: str = "",
          admin_email: str | None = None) -> None:
    """One row in security_audit_log. Never raises."""
    store.insert("security_audit_log", {
        "actor": (actor or "")[:200] or None,
        "action": str(action)[:100],
        "target": (target or "")[:200] or None,
        "detail": str(detail or "")[:1000],
        "admin_email": (admin_email or "")[:200] or None,
    })


def list_audit(limit: int = 100) -> list[dict]:
    return store.select("security_audit_log", limit=limit)


# --- actor points -------------------------------------------------------------

def actor_score(ip: str | None, device_id: str | None, now: int | None = None) -> int:
    """Points for one actor (IP and/or device) inside the last 24h.
    Each event row counts once even when it names both."""
    now = _now() if now is None else int(now)
    cutoff = _iso(now - POINTS_WINDOW_SECONDS)
    groups: list[tuple[str, str, str]] = []
    if (ip or "").strip():
        groups.append(("actor_ip", "eq", (ip or "").strip().lower()))
    if (device_id or "").strip():
        groups.append(("actor_device_id", "eq", (device_id or "").strip()))
    if not groups:
        return 0
    rows = store.select_or("points_events", groups,
                           filters={"created_at": ("gte", cutoff)}, limit=1000)
    return sum(int(r.get("points") or 0) for r in rows)


def _open_flag_for_actor(ip: str | None, device_id: str | None) -> dict | None:
    groups: list[tuple[str, str, str]] = []
    if (ip or "").strip():
        groups.append(("actor_ip", "eq", (ip or "").strip().lower()))
    if (device_id or "").strip():
        groups.append(("actor_device_id", "eq", (device_id or "").strip()))
    if not groups:
        return None
    rows = store.select_or("flags", groups, filters={"status": "open"}, limit=10)
    return rows[0] if rows else None


def _active_block_for_actor(ip: str | None, device_id: str | None, now: int | None = None) -> dict | None:
    now = _now() if now is None else int(now)
    groups: list[tuple[str, str, str]] = []
    if (ip or "").strip():
        groups.append(("actor_ip", "eq", (ip or "").strip().lower()))
    if (device_id or "").strip():
        groups.append(("actor_device_id", "eq", (device_id or "").strip()))
    if not groups:
        return None
    rows = store.select_or("device_blocks", groups, limit=50)
    for row in rows:
        until = _parse_ts(row.get("blocked_until"))
        if until is not None and until > now:
            return row
    return None


def is_actor_blocked(ip: str | None, device_id: str | None, now: int | None = None) -> bool:
    return _active_block_for_actor(ip, device_id, now) is not None


def actor_block_remaining(ip: str | None, device_id: str | None, now: int | None = None) -> int:
    """Seconds left on the actor's block, 0 when not blocked."""
    now = _now() if now is None else int(now)
    row = _active_block_for_actor(ip, device_id, now)
    if not row:
        return 0
    until = _parse_ts(row.get("blocked_until")) or now
    return max(0, until - now)


def _temp_blocks_in_30d(ip: str | None, device_id: str | None, now: int | None = None) -> int:
    now = _now() if now is None else int(now)
    cutoff = _iso(now - TEMP_BLOCK_WINDOW_DAYS * 24 * 3600)
    groups: list[tuple[str, str, str]] = []
    if (ip or "").strip():
        groups.append(("actor_ip", "eq", (ip or "").strip().lower()))
    if (device_id or "").strip():
        groups.append(("actor_device_id", "eq", (device_id or "").strip()))
    if not groups:
        return 0
    rows = store.select_or("device_blocks", groups,
                           filters={"created_at": ("gte", cutoff)}, limit=1000)
    return len(rows)


def record_event(rule: str, ip: str | None = None, device_id: str | None = None,
                 account_email: str | None = None, evidence: str = "",
                 source: str = "auto") -> dict | None:
    """Record one abuse signal against the ACTOR (IP/device). The
    account_email is stored only when the event is about a verified
    account action — never for a failed login (the target gets no
    points). Returns the actor's new state, or None for an unknown
    rule. Never raises."""
    if rule not in RULE_POINTS:
        return None
    ip = (ip or "").strip().lower() or None
    device_id = (device_id or "").strip() or None
    if not ip and not device_id:
        return None
    now = _now()
    points = RULE_POINTS[rule]
    store.insert("points_events", {
        "actor_ip": ip,
        "actor_device_id": device_id,
        "account_email": (account_email or "").strip().lower() or None,
        "rule": rule,
        "points": points,
        "evidence": str(evidence or "")[:500],
        "source": str(source or "auto")[:100],
    })
    thresholds = get_thresholds()
    score = actor_score(ip, device_id, now)
    flagged = False
    blocked = False
    if score >= thresholds["flag_points"] and _open_flag_for_actor(ip, device_id) is None:
        store.insert("flags", {
            "actor_ip": ip,
            "actor_device_id": device_id,
            "account_email": (account_email or "").strip().lower() or None,
            "rule": rule,
            "reason": f"{RULE_LABELS.get(rule, rule)} — actor score {score} reached the flag limit {thresholds['flag_points']}.",
            "evidence": str(evidence or "")[:500],
            "status": "open",
            "created_by": "auto",
        })
        flagged = True
    if score >= thresholds["block_points"] and _active_block_for_actor(ip, device_id, now) is None:
        store.insert("device_blocks", {
            "actor_ip": ip,
            "actor_device_id": device_id,
            "reason": f"Actor score {score} reached the block limit {thresholds['block_points']}.",
            "blocked_until": _iso(now + thresholds["block_hours"] * 3600),
            "created_by": "auto",
        })
        blocked = True
        # Ban review: repeated temp blocks in 30 days only flag the
        # actor for an admin to review — never a ban by itself.
        blocks_30d = _temp_blocks_in_30d(ip, device_id, now)
        if blocks_30d >= thresholds["ban_limit"]:
            store.insert("flags", {
                "actor_ip": ip,
                "actor_device_id": device_id,
                "account_email": (account_email or "").strip().lower() or None,
                "rule": "ban_candidate",
                "reason": f"Actor reached {blocks_30d} temporary blocks in 30 days (limit {thresholds['ban_limit']}) — review for a manual ban.",
                "evidence": str(evidence or "")[:500],
                "status": "open",
                "created_by": "auto",
            })
    return {"score": score, "flagged": flagged, "blocked": blocked}


def flag_referral_abuse(referrer_email: str, referee_email: str, evidence: str = "") -> dict | None:
    """Referral abuse: flag the REFERRER for admin review, with
    evidence — never the referee. The 3rd referral-abuse flag for
    the same referrer inside 24 hours suspends the referrer pending
    review (admin alerted, decision due in 24h). Returns the flag
    row, or None when the referrer is unknown."""
    referrer = (referrer_email or "").strip().lower()
    if not referrer:
        return None
    now = _now()
    row = store.insert("flags", {
        "actor_ip": None,
        "actor_device_id": None,
        "account_email": referrer,
        "rule": "referral_abuse",
        "reason": f"Referral abuse involving referee {referee_email or 'unknown'}.",
        "evidence": str(evidence or "")[:500],
        "status": "open",
        "created_by": "auto",
    })
    audit("flag_created", "auto", referrer, f"Referral abuse involving {referee_email or 'unknown'}")
    recent = [f for f in store.select("flags", limit=200)
              if f.get("account_email") == referrer
              and f.get("rule") == "referral_abuse"
              and f.get("status") == "open"
              and (_parse_ts(f.get("created_at")) or 0) >= now - 24 * 3600]
    if len(recent) >= 3 and get_active_suspension(referrer) is None:
        create_suspension(
            referrer, "Repeated referral abuse (3 flags in 24 hours)",
            f"Referral abuse involving {referee_email or 'unknown'}: {evidence[:300]}")
    return row


def list_events(limit: int = 50) -> list[dict]:
    """Newest points events first, capped at 200."""
    limit = max(1, min(int(limit), 200))
    return store.select("points_events", limit=limit)


def unblock_actor(identity: str) -> bool:
    """Admin-only: lift an actor's temporary block(s). Returns True
    when at least one active block was removed."""
    key = (identity or "").strip().lower()
    if not key or ":" not in key:
        return False
    kind, value = key.split(":", 1)
    if kind not in ("ip", "device"):
        return False
    now = _now()
    column = "actor_ip" if kind == "ip" else "actor_device_id"
    rows = store.select("device_blocks", filters={column: value}, limit=100)
    removed = False
    for row in rows:
        until = _parse_ts(row.get("blocked_until"))
        if until is not None and until > now:
            if store.delete_by_filter("device_blocks", {"id": row["id"]}):
                removed = True
    return removed


# --- progressive login lock -------------------------------------------------

def _lock_row(email: str) -> dict | None:
    rows = store.select("account_locks", filters={"email": (email or "").strip().lower()}, limit=1)
    return rows[0] if rows else None


def get_lock_state(email: str) -> dict | None:
    """The account's lock row (or None). Never raises."""
    try:
        return _lock_row(email)
    except Exception:  # noqa: BLE001 - store errors mean "no lock"
        logger.exception("get_lock_state failed for %s", email)
        return None


def lock_status_from_row(row: dict | None) -> dict:
    """Lock state from an already-fetched lock row (or None) — the
    same rule as lock_status, without another store round trip.
    Used by the user-list bulk path."""
    if not row:
        return {"locked": False, "retry_after_seconds": None, "human_check_required": False}
    now = _now()
    until = _parse_ts(row.get("locked_until"))
    if until is not None and until > now:
        return {"locked": True, "retry_after_seconds": until - now,
                "human_check_required": False}
    return {"locked": False, "retry_after_seconds": None,
            "human_check_required": bool(row.get("human_check_required"))}


def lock_status(email: str) -> dict:
    """Public lock state for the login response: whether the account
    is currently locked, seconds until it lifts, and whether a human
    check is required. Never raises."""
    now = _now()
    row = get_lock_state(email)
    return lock_status_from_row(row)


def check_login_allowed(email: str, ip: str | None, device_id: str | None,
                        trusted_device: bool = False) -> tuple[str, int | None]:
    """("ok"|"actor_blocked"|"locked"|"human_check", retry_after_seconds).
    The actor block and the lock are checked BEFORE the password so a
    brute-force attempt cannot learn anything from timing; the human
    check is a flag on the lock row. A trusted device bypasses the
    account lock only (the owner can still get in while locked)."""
    now = _now()
    if is_actor_blocked(ip, device_id, now):
        return "actor_blocked", actor_block_remaining(ip, device_id, now)
    row = get_lock_state(email)
    if row:
        until = _parse_ts(row.get("locked_until"))
        if until is not None and until > now and not trusted_device:
            return "locked", until - now
        if row.get("human_check_required"):
            return "human_check", None
    return "ok", None


def is_trusted_device(email: str, device_id: str | None, fingerprint: str | None = None) -> bool:
    """A device already bound to this account (a previous successful
    login/register bound it). Never raises."""
    try:
        from . import devices as devices_mod
    except Exception:  # noqa: BLE001
        return False
    email = (email or "").strip().lower()
    try:
        if device_id and devices_mod.device_owner(device_id) == email:
            return True
        if fingerprint and devices_mod.fingerprint_owner(fingerprint) == email:
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


def record_failed_login(email: str, ip: str | None, device_id: str | None) -> dict:
    """One wrong password. Records the attempt and the ACTOR's points
    (never the target account's), then advances the account's
    progressive lock. Returns the lock state."""
    email = (email or "").strip().lower()
    now = _now()
    store.insert("login_attempts", {
        "email": email, "ip": (ip or "").strip().lower() or None,
        "device_id": (device_id or "").strip() or None,
        "success": False, "failure_reason": "wrong_password",
        "human_check_required": False,
    })
    # Actor points only — the target account gets none.
    record_event("failed_login", ip=ip, device_id=device_id,
                 evidence=f"Failed login for {email}")
    row = _lock_row(email)
    if row is None:
        row = store.insert("account_locks", {
            "email": email, "failures": 1, "locked_until": None,
            "lock_level": 0, "locks_in_24h": 0, "lock_window_start": None,
            "human_check_required": False,
        }) or {"email": email, "failures": 1, "lock_level": 0,
               "locks_in_24h": 0, "human_check_required": False}
        return row
    failures = int(row.get("failures") or 0) + 1
    patch: dict = {"failures": failures, "updated_at": _iso(now)}
    if failures >= HUMAN_CHECK_AFTER:
        patch["human_check_required"] = True
    locked = False
    lock_seconds = 0
    if failures >= LOCK_AFTER:
        # Lock escalation inside a rolling 24h window: 15 min, then
        # 1 hour, then 24 hours. Never permanent.
        window_start = _parse_ts(row.get("lock_window_start"))
        locks_in_24h = int(row.get("locks_in_24h") or 0)
        if window_start is None or window_start <= now - LOCK_WINDOW_SECONDS:
            locks_in_24h = 0
            patch["lock_window_start"] = _iso(now)
        locks_in_24h += 1
        level = min(locks_in_24h, len(LOCK_DURATIONS))
        lock_seconds = LOCK_DURATIONS[level - 1]
        patch["locks_in_24h"] = locks_in_24h
        patch["lock_level"] = level
        patch["locked_until"] = _iso(now + lock_seconds)
        patch["failures"] = 0  # fresh count starts after the lock
        patch["human_check_required"] = False
        locked = True
    updated = store.update_by_id("account_locks", int(row["id"]), patch)
    if locked:
        _send_lockout_email(email, lock_seconds)
    return updated or row


def record_successful_login(email: str, ip: str | None, device_id: str | None) -> None:
    """A correct password clears the progressive lock entirely
    (failures, human check, lock and the escalation count)."""
    email = (email or "").strip().lower()
    store.insert("login_attempts", {
        "email": email, "ip": (ip or "").strip().lower() or None,
        "device_id": (device_id or "").strip() or None,
        "success": True, "failure_reason": None,
        "human_check_required": False,
    })
    clear_account_lock(email)


def clear_account_lock(email: str) -> bool:
    """Delete the account's lock row (success, password reset, admin
    unlock). Returns True when a row existed."""
    email = (email or "").strip().lower()
    row = _lock_row(email)
    if not row:
        return False
    return store.delete_by_filter("account_locks", {"id": row["id"]})


def unlock_account(email: str, admin_email: str | None = None) -> bool:
    """Admin-only unlock: clears the lock and audits it."""
    cleared = clear_account_lock(email)
    audit("account_unlocked", "admin", email,
          "Account lock cleared by admin.", admin_email=admin_email)
    return cleared


def _send_lockout_email(email: str, lock_seconds: int) -> None:
    """Tell the owner their account was locked (rate limited: at most
    one lockout email per hour per address, so it cannot be used to
    spam an address). Skipped silently when SMTP is not configured.
    Never raises."""
    try:
        from . import email as email_mod
    except Exception:  # noqa: BLE001
        return
    if not email_mod.smtp_configured():
        return
    now = _now()
    cutoff = _iso(now - 3600)
    recent = store.select("security_audit_log", filters={
        "action": "lockout_email_sent", "target": email.strip().lower(),
        "created_at": ("gte", cutoff)}, limit=1)
    if recent:
        return
    minutes = max(1, lock_seconds // 60)
    try:
        email_mod.send_email(
            email,
            "ShortSage: too many sign-in attempts",
            f"There were too many wrong sign-in attempts for your ShortSage "
            f"account, so sign-in is locked for about {minutes} minute(s). "
            f"If this was you, wait a little or reset your password. If it "
            f"was not you, your password is still safe — no one got in.",
        )
        audit("lockout_email_sent", "auto", email.strip().lower(),
              f"Lockout email sent (lock {minutes} min).")
    except Exception as e:  # noqa: BLE001
        logger.warning("lockout email to %s failed: %s", email, e)


# --- suspensions --------------------------------------------------------------

def create_suspension(email: str, reason: str, evidence: str = "",
                      created_by: str = "auto") -> dict | None:
    """Serious signal -> 'suspended pending review'. Login is blocked,
    data is kept, the admin is alerted, and a decision is due within
    24 hours. Returns the row or None."""
    email = (email or "").strip().lower()
    now = _now()
    row = store.insert("suspensions", {
        "email": email, "reason": (reason or "").strip(),
        "evidence": str(evidence or "")[:1000],
        "status": "pending_review", "created_by": str(created_by or "auto")[:100],
        "review_due_at": _iso(now + 24 * 3600),
    })
    if row is not None:
        _alert_admin(
            "suspension_pending",
            f"Account suspended pending review: {email}",
            f"{email} was suspended pending review. Reason: {reason}. "
            f"A decision is due within 24 hours.",
            link="/handrika/anticheat",
        )
        audit("suspension_created", created_by, email, f"Reason: {reason}")
    return row


def get_active_suspension(email: str) -> dict | None:
    """The account's pending or confirmed suspension, or None. A
    lifted suspension no longer blocks anything."""
    rows = store.select("suspensions", filters={
        "email": (email or "").strip().lower()}, order="created_at.desc", limit=10)
    for row in rows:
        if (row.get("status") or "") in ("pending_review", "confirmed"):
            return row
    return None


def decide_suspension(suspension_id: int, decision: str, decided_by: str) -> dict | None:
    """Admin decision: "lift" (login works again) or "confirm" (the
    suspension stands; the admin then bans or lifts it)."""
    if decision not in ("lift", "confirm"):
        return None
    status = "lifted" if decision == "lift" else "confirmed"
    row = store.update_by_id("suspensions", int(suspension_id), {
        "status": status, "decided_at": _iso(_now()), "decided_by": decided_by,
    })
    if row is not None:
        audit("suspension_decided", decided_by, row.get("email"),
              f"Suspension {suspension_id} {status}.", admin_email=decided_by)
    return row


def check_suspension_reminders() -> list[dict]:
    """Pending suspensions past their 24-hour decision due time with
    no reminder sent yet: alert the admin again and mark the
    reminder sent. Returns the reminded rows."""
    now = _now()
    rows = store.select("suspensions", filters={"status": "pending_review"}, limit=100)
    reminded = []
    for row in rows:
        due = _parse_ts(row.get("review_due_at"))
        if due is None or due > now or row.get("reminder_sent_at"):
            continue
        _alert_admin(
            "suspension_overdue",
            f"Suspension decision overdue: {row.get('email')}",
            f"The suspension of {row.get('email')} is past its 24-hour "
            f"decision time. An admin must confirm or lift it.",
            link="/handrika/anticheat",
        )
        updated = store.update_by_id("suspensions", int(row["id"]),
                                     {"reminder_sent_at": _iso(now)})
        reminded.append(updated or row)
    return reminded


def _alert_admin(ntype: str, title: str, body: str, link: str | None = None) -> None:
    """Admin inbox notification + email when SMTP is configured.
    Never raises."""
    try:
        from . import notifications as notifications_mod
        notifications_mod.notify_admin(ntype, title, body, link=link)
    except Exception:  # noqa: BLE001
        logger.exception("admin notification failed: %s", title)
    try:
        from . import admin_auth as admin_auth_mod
        from . import email as email_mod
        admin_email = None
        try:
            creds = admin_auth_mod._load()  # noqa: SLF001 - same package, admin address only
            if isinstance(creds, dict):
                admin_email = (creds.get("email") or "").strip()
        except Exception:  # noqa: BLE001
            admin_email = None
        if admin_email and email_mod.smtp_configured():
            email_mod.send_email(admin_email, f"ShortSage admin: {title}", body)
    except Exception:  # noqa: BLE001
        logger.warning("admin alert email failed: %s", title)


_ALERT_LAST_SENT: dict[str, int] = {}


def alert_admin(subject: str, body: str, throttle_key: str | None = None,
                throttle_seconds: int = 3600) -> bool:
    """Public admin alert (notification + email). With a
    throttle_key, at most one alert per throttle_seconds for that
    key — an attacker must never be able to spam the admin's inbox
    by failing logins. The throttle is in-memory only: the worst
    case after a restart is one duplicate email, never a lost
    block or a wrong decision. Returns True when sent."""
    if throttle_key is not None:
        last = _ALERT_LAST_SENT.get(throttle_key)
        if last is not None and _now() - last < throttle_seconds:
            return False
        _ALERT_LAST_SENT[throttle_key] = _now()
    _alert_admin("security", subject, body, link="/handrika/anticheat")
    return True


# --- bans ---------------------------------------------------------------------

def ban_user(email: str, reason: str, banned_by: str) -> dict | None:
    """Admin-only ban (the endpoint enforces admin + a required
    reason). Writes the bans row + an audit row. Ban EFFECTS
    (subscription, keys, scheduled posts) are applied by the caller
    through ban_effects.apply_ban_effects. Never raises."""
    email = (email or "").strip().lower()
    reason = (reason or "").strip()
    if not email or not reason:
        return None
    existing = get_active_ban(email)
    if existing is not None:
        return existing
    row = store.insert("bans", {
        "email": email, "reason": reason, "banned_by": (banned_by or "admin")[:200],
        "status": "active",
    })
    if row is not None:
        audit("user_banned", banned_by, email, f"Reason: {reason}", admin_email=banned_by)
    return row


def get_active_ban(email: str) -> dict | None:
    rows = store.select("bans", filters={
        "email": (email or "").strip().lower(), "status": "active"}, limit=1)
    return rows[0] if rows else None


# --- bulk lookups (user list) ----------------------------------------------
# The user list shows one status per account. The per-user calls
# above cost one Supabase round trip EACH (~1-2 s through the
# egress proxy, ~0.1-0.4 s on a VPS), so a 19-user list did 57
# round trips and timed out. These three fetch each table ONCE
# (max 1000 rows) and the list joins in memory. Same rules as the
# single-user calls; the sensitive per-request paths still check
# the store directly, never these maps.


def get_active_bans_by_email() -> dict[str, dict]:
    """{email: ban row} for every active ban. Never raises."""
    try:
        rows = store.select("bans", filters={"status": "active"}, limit=1000)
    except Exception:  # noqa: BLE001 - store errors mean "no bans"
        logger.exception("get_active_bans_by_email failed")
        return {}
    out: dict[str, dict] = {}
    for row in rows or []:
        email = (row.get("email") or "").strip().lower()
        if email and email not in out:
            out[email] = row
    return out


def get_active_suspensions_by_email() -> dict[str, dict]:
    """{email: suspension row} for every pending/confirmed
    suspension. Never raises."""
    try:
        rows = store.select("suspensions", limit=1000)
    except Exception:  # noqa: BLE001
        logger.exception("get_active_suspensions_by_email failed")
        return {}
    out: dict[str, dict] = {}
    for row in rows or []:
        if (row.get("status") or "") not in ("pending_review", "confirmed"):
            continue
        email = (row.get("email") or "").strip().lower()
        if email and email not in out:
            out[email] = row
    return out


def get_lock_rows_by_email() -> dict[str, dict]:
    """{email: lock row} for every account lock row. Never raises."""
    try:
        rows = store.select("account_locks", limit=1000)
    except Exception:  # noqa: BLE001
        logger.exception("get_lock_rows_by_email failed")
        return {}
    out: dict[str, dict] = {}
    for row in rows or []:
        email = (row.get("email") or "").strip().lower()
        if email and email not in out:
            out[email] = row
    return out


def is_banned(email: str | None) -> bool:
    if not (email or "").strip():
        return False
    return get_active_ban(email) is not None


def get_ban(email: str | None) -> dict | None:
    """The active ban entry for one email, or None."""
    if not (email or "").strip():
        return None
    return get_active_ban(email)


def clear_account_security(email: str, admin_email: str | None = None) -> dict:
    """Clear every active block, counter and flag for one account, in
    one audited action: lifts bans + suspensions, deletes the login
    lock, resolves open flags naming the account, and removes active
    actor blocks on the account's own devices."""
    email = (email or "").strip().lower()
    counts = {"bans": 0, "suspensions": 0, "locks": 0, "flags": 0, "device_blocks": 0}
    rows = store.select("bans", filters={"email": email, "status": "active"}, limit=10)
    for row in rows:
        if store.update_by_id("bans", int(row["id"]), {
                "status": "lifted", "lifted_at": _iso(_now()),
                "lifted_by": (admin_email or "admin")[:200]}):
            counts["bans"] += 1
    rows = store.select("suspensions", filters={"email": email}, limit=10)
    for row in rows:
        if (row.get("status") or "") in ("pending_review", "confirmed"):
            if store.update_by_id("suspensions", int(row["id"]), {
                    "status": "lifted", "decided_at": _iso(_now()),
                    "decided_by": (admin_email or "admin")[:200]}):
                counts["suspensions"] += 1
    if clear_account_lock(email):
        counts["locks"] += 1
    rows = store.select("flags", filters={"account_email": email, "status": "open"}, limit=100)
    for row in rows:
        if store.update_by_id("flags", int(row["id"]), {
                "status": "resolved", "resolved_at": _iso(_now()),
                "resolved_by": (admin_email or "admin")[:200]}):
            counts["flags"] += 1
    try:
        from . import devices as devices_mod
        my = devices_mod.my_devices(email) or {}
        device_ids = [d.get("device_id") for d in (my.get("devices") or []) if d.get("device_id")]
    except Exception:  # noqa: BLE001
        device_ids = []
    for device_id in device_ids:
        rows = store.select("device_blocks", filters={"actor_device_id": device_id}, limit=50)
        for row in rows:
            until = _parse_ts(row.get("blocked_until"))
            if until is not None and until > _now():
                if store.delete_by_filter("device_blocks", {"id": row["id"]}):
                    counts["device_blocks"] += 1
    audit("security_cleared", admin_email or "admin", email,
          f"Cleared for {email}: {counts}.", admin_email=admin_email)
    return counts


def unban_user(email: str, admin_email: str | None = None) -> bool:
    """Admin-only unban: lifts the ban AND clears everything else
    for the account (one audited action). False when not banned."""
    if not is_banned(email):
        return False
    clear_account_security(email, admin_email=admin_email)
    audit("user_unbanned", admin_email or "admin", email,
          f"Unbanned {email}.", admin_email=admin_email)
    return True


# --- admin summary ------------------------------------------------------------

def admin_summary() -> dict:
    """Thresholds, totals, flagged actors, active blocks, pending
    suspensions, active bans, recent events + audit preview."""
    now = _now()
    thresholds = get_thresholds()
    cutoff = _iso(now - POINTS_WINDOW_SECONDS)
    events = store.select("points_events", filters={"created_at": ("gte", cutoff)}, limit=1000)
    today_start = _iso(now - (now % 86400))
    events_today = store.select("points_events", filters={"created_at": ("gte", today_start)}, limit=1000)
    # Aggregate actor scores in Python (admin page only, capped).
    scores: dict[str, dict] = {}
    for event in events:
        for kind, value in (("ip", event.get("actor_ip")), ("device", event.get("actor_device_id"))):
            if not value:
                continue
            key = f"{kind}:{value}"
            entry = scores.setdefault(key, {"identity": key, "score": 0, "rules": set()})
            entry["score"] += int(event.get("points") or 0)
            if event.get("rule"):
                entry["rules"].add(event["rule"])
    flagged = [
        {"identity": v["identity"], "score": v["score"], "flags": sorted(v["rules"])}
        for v in scores.values() if v["score"] >= thresholds["flag_points"]
    ]
    flagged.sort(key=lambda f: f["score"], reverse=True)
    blocks = store.select("device_blocks", limit=100)
    active_blocks = []
    for row in blocks:
        until = _parse_ts(row.get("blocked_until"))
        if until is not None and until > now:
            active_blocks.append({
                "identity": ("ip:" + str(row.get("actor_ip"))) if row.get("actor_ip")
                            else ("device:" + str(row.get("actor_device_id"))),
                "blocked_until": row.get("blocked_until"),
                "reason": row.get("reason") or "",
            })
    active_blocks.sort(key=lambda b: b["blocked_until"] or "")
    suspensions = store.select("suspensions", filters={"status": "pending_review"}, limit=100)
    bans = store.select("bans", filters={"status": "active"}, limit=100)
    open_flags = store.select("flags", filters={"status": "open"}, limit=100)
    return {
        "thresholds": thresholds,
        "min_ban_limit": MIN_BAN_LIMIT,
        "max_ban_limit": MAX_BAN_LIMIT,
        "totals": {
            "events_total": len(events),
            "events_today": len(events_today),
            "flagged": len(flagged),
            "active_blocks": len(active_blocks),
            "pending_suspensions": len(suspensions),
            "active_bans": len(bans),
            "open_flags": len(open_flags),
        },
        "flagged": flagged,
        "active_blocks": active_blocks,
        "suspensions": suspensions,
        "bans": bans,
        "open_flags": open_flags,
        "recent_events": store.select("points_events", limit=20),
        "recent_audit": list_audit(20),
    }


def list_flags(limit: int = 100) -> list[dict]:
    return store.select("flags", limit=limit)


def resolve_flag(flag_id: int, decided_by: str | None = None) -> dict | None:
    """Admin-only: mark an open flag resolved. Returns the updated
    row, or None when the flag does not exist or is already resolved."""
    rows = store.select("flags", limit=200)
    row = next((r for r in rows if r.get("id") == flag_id), None)
    if row is None or row.get("status") != "open":
        return None
    updated = store.update_by_id("flags", flag_id, {
        "status": "resolved",
        "resolved_at": _iso(_now()),
        "resolved_by": (decided_by or "")[:200] or None,
    })
    if updated is not None:
        audit("flag_resolved", decided_by, row.get("account_email"),
              f"Flag {flag_id} ({row.get('rule')}) resolved.", admin_email=decided_by)
    return updated


def list_suspensions(limit: int = 100) -> list[dict]:
    return store.select("suspensions", limit=limit)


def list_bans(limit: int = 100) -> list[dict]:
    return store.select("bans", limit=limit)
