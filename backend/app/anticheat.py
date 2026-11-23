"""Anti-cheat: heuristics that detect abuse and temporarily block it.

Heuristics, NOT verdicts: a score is a signal for a human admin to
review, never proof of guilt. Score >= 50 flags an identity for
review; score >= 100 auto-blocks that identity for 1 hour (temporary,
logged, reversible from the admin panel). Auto-block applies ONLY to
``email:`` and ``device:`` identities — IP signals only ever add
flags, never a block, because many users (and all local test traffic)
share one IP.

Auto-ban (Part 6): after a configurable number of temporary blocks
(default 3, admin-configurable from the anti-cheat admin page and
stored server-side in anticheat_settings.json), an ``email:``
identity is auto-banned — the ban lands in the user_bans store with
reason "Repeated violations of the rules (auto-ban after N temporary
blocks)". The first blocks still behave exactly as before (1-hour
temp block each); nothing changes until the threshold is reached.
Device blocks never auto-ban (a device is not an account). There is
no automatic account deletion or credit removal here; unban (admin)
restores the account fully.

Scoring: each rule carries points; an identity's score is the sum of
its events' points inside the last 24 hours, so old signals decay on
their own. A single normal action never scores anything — every rule
below needs repetition before it reaches the flag threshold.

Events are append-only JSONL (trimmed to the newest 5000 lines);
per-identity state lives in anticheat_state.json (atomic writes).
Neither file holds secrets — identities are emails, device ids and
IPs only.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from pydantic import BaseModel

# NOTE: Path("") is truthy, so `Path(os.environ.get("X", "")) or <fallback>`
# would silently resolve to the process CWD. Read the var as None-aware.
_ac_dir = os.environ.get("SHORTSAGE_ANTICHEAT_DATA_DIR")
DATA_DIR = Path(_ac_dir) if _ac_dir else Path(__file__).resolve().parent.parent / "data"
EVENTS_FILE = DATA_DIR / "anticheat_events.jsonl"
STATE_FILE = DATA_DIR / "anticheat_state.json"
SETTINGS_FILE = DATA_DIR / "anticheat_settings.json"

# Auto-ban: how many temporary blocks an email identity gets before
# it auto-bans (Part 6). Admin-configurable, stored server-side.
DEFAULT_AUTO_BAN_AFTER_BLOCKS = 3
MIN_AUTO_BAN_AFTER_BLOCKS = 1
MAX_AUTO_BAN_AFTER_BLOCKS = 10

MAX_EVENT_LINES = 5000
WINDOW_SECONDS = 24 * 3600
FLAG_THRESHOLD = 50
BLOCK_THRESHOLD = 100
BLOCK_SECONDS = 3600

# Points per event. Chosen so a lone mistake never flags anyone:
# 5 failed logins (10 each) = 50 -> flag; 10 = 100 -> 1h block.
# 4 registrations from one device in 24h (15 each) = 60 -> flag;
# 7 = 105 -> 1h block. 2 referral-abuse tries (25 each) = 50 -> flag.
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
}

BLOCKED_MESSAGE = (
    "This account is temporarily blocked for review. "
    "Contact support if you think this is a mistake."
)


class UnblockRequest(BaseModel):
    identity: str

_LOCK = threading.Lock()


def get_auto_ban_threshold() -> int:
    """Temporary blocks before an email identity auto-bans. Default
    3; a missing, malformed or out-of-range stored value falls back
    to the default, never a crash."""
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        value = int((data or {}).get("auto_ban_after_blocks", DEFAULT_AUTO_BAN_AFTER_BLOCKS))
    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError, ValueError):
        return DEFAULT_AUTO_BAN_AFTER_BLOCKS
    if MIN_AUTO_BAN_AFTER_BLOCKS <= value <= MAX_AUTO_BAN_AFTER_BLOCKS:
        return value
    return DEFAULT_AUTO_BAN_AFTER_BLOCKS


def set_auto_ban_threshold(value: int) -> int:
    """Admin-only: persist a new auto-ban threshold (1–10).
    Raises ValueError for anything outside that range."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"auto_ban_after_blocks must be a whole number between "
            f"{MIN_AUTO_BAN_AFTER_BLOCKS} and {MAX_AUTO_BAN_AFTER_BLOCKS}."
        ) from None
    if not MIN_AUTO_BAN_AFTER_BLOCKS <= value <= MAX_AUTO_BAN_AFTER_BLOCKS:
        raise ValueError(
            f"auto_ban_after_blocks must be between "
            f"{MIN_AUTO_BAN_AFTER_BLOCKS} and {MAX_AUTO_BAN_AFTER_BLOCKS}."
        )
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"auto_ban_after_blocks": value}, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_FILE)
    return value


def _now() -> int:
    return int(time.time())


def _append_event(event: dict) -> None:
    EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(EVENTS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")
    try:
        lines = EVENTS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) > MAX_EVENT_LINES:
        tmp = EVENTS_FILE.with_suffix(".tmp")
        tmp.write_text("\n".join(lines[-MAX_EVENT_LINES:]) + "\n", encoding="utf-8")
        os.replace(tmp, EVENTS_FILE)


def _read_events() -> list[dict]:
    try:
        out = []
        for line in EVENTS_FILE.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                out.append(row)
        return out
    except (FileNotFoundError, OSError):
        return []


def _load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {"identities": {}}
    if not isinstance(data, dict) or not isinstance(data.get("identities"), dict):
        return {"identities": {}}
    return data


def _save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def _is_blocked(entry: dict, now: int) -> bool:
    until = entry.get("blocked_until")
    return bool(until) and int(until) > now


def _score_for(identity_key: str, now: int) -> tuple[int, list[str]]:
    """(score, sorted rule ids) for one identity over the last 24h."""
    cutoff = now - WINDOW_SECONDS
    score = 0
    rules: set[str] = set()
    for event in _read_events():
        if event.get("identity") != identity_key:
            continue
        if int(event.get("ts") or 0) < cutoff:
            continue
        rule = event.get("rule")
        points = RULE_POINTS.get(rule)
        if points is None:
            continue
        score += points
        rules.add(rule)
    return score, sorted(rules)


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


def record_event(rule: str, identity_key: str | None, detail: str = "") -> dict | None:
    """Record one abuse signal and rescore that identity. Returns the
    identity's new state (or None for an unknown rule / bad identity).
    Never raises — anti-cheat must never break a request path."""
    if rule not in RULE_POINTS:
        return None
    key = (identity_key or "").strip().lower()
    if not key or ":" not in key:
        return None
    kind = key.split(":", 1)[0]
    if kind not in ("email", "device", "ip"):
        return None
    now = _now()
    event = {"ts": now, "rule": rule, "identity": key, "detail": str(detail or "")[:500]}
    with _LOCK:
        try:
            _append_event(event)
            state = _load_state()
            entry = state["identities"].setdefault(
                key, {"score": 0, "flags": [], "blocked_until": None, "reasons": []}
            )
            score, rules = _score_for(key, now)
            entry["score"] = score
            entry["flags"] = rules
            entry["reasons"] = rules
            # Auto-block only email/device identities, only when not
            # already blocked (a fresh block starts a fresh hour).
            auto_banned = False
            if kind in ("email", "device") and score >= BLOCK_THRESHOLD and not _is_blocked(entry, now):
                entry["blocked_until"] = now + BLOCK_SECONDS
                # Part 6 auto-ban: count this fresh temp block. An
                # email identity that reaches the threshold is banned
                # in the user_bans store (device blocks never ban —
                # a device is not an account). The ban write is
                # best-effort: it must never break the scoring path.
                entry["temp_blocks"] = int(entry.get("temp_blocks") or 0) + 1
                if kind == "email":
                    threshold = get_auto_ban_threshold()
                    if entry["temp_blocks"] >= threshold:
                        try:
                            from . import user_bans as user_bans_mod
                            email = key.split(":", 1)[1]
                            if not user_bans_mod.is_banned(email):
                                user_bans_mod.ban_user(
                                    email,
                                    f"Repeated violations of the rules (auto-ban after {threshold} temporary blocks)",
                                    banned_by="anticheat:auto-ban",
                                )
                                auto_banned = True
                        except Exception:
                            auto_banned = False
            if auto_banned:
                entry["auto_banned"] = True
            _save_state(state)
            result = dict(entry)
            if auto_banned:
                result["auto_banned"] = True
            return result
        except Exception:
            return None


def is_blocked(identity_key: str | None) -> bool:
    if not identity_key:
        return False
    state = _load_state()
    entry = state["identities"].get(identity_key.strip().lower())
    return bool(entry) and _is_blocked(entry, _now())


def check_blocked(identity_keys: list[str | None]) -> str | None:
    """First blocked identity key, or None. Callers raise the 403.
    IP identities are never returned: IP signals only ever flag, so
    even a tampered state file cannot block a whole IP."""
    now = _now()
    state = _load_state()
    for key in identity_keys:
        if not key:
            continue
        key = key.strip().lower()
        if key.startswith("ip:"):
            continue
        entry = state["identities"].get(key)
        if entry and _is_blocked(entry, now):
            return key
    return None


def unblock(identity_key: str) -> bool:
    """Admin-only: lift a temporary block. Score and flags are kept
    as history — only the block itself is cleared. Returns False
    when the identity has no record at all."""
    key = (identity_key or "").strip().lower()
    if not key:
        return False
    with _LOCK:
        state = _load_state()
        entry = state["identities"].get(key)
        if entry is None:
            return False
        entry["blocked_until"] = None
        _save_state(state)
    return True


def list_events(limit: int = 50) -> list[dict]:
    """Newest first, capped at 200."""
    limit = max(1, min(int(limit), 200))
    events = _read_events()
    events.sort(key=lambda e: int(e.get("ts") or 0), reverse=True)
    return events[:limit]


def admin_summary() -> dict:
    """Totals + flagged identities + active blocks + recent events.
    Expired blocks are cleared on read (housekeeping, not a verdict)."""
    now = _now()
    events = _read_events()
    today_start = now - (now % 86400)
    state = _load_state()
    changed = False
    flagged = []
    blocks = []
    for key, entry in state["identities"].items():
        if entry.get("blocked_until") and int(entry["blocked_until"]) <= now:
            entry["blocked_until"] = None
            changed = True
        score = int(entry.get("score") or 0)
        if score >= FLAG_THRESHOLD:
            flagged.append({
                "identity": key,
                "score": score,
                "flags": list(entry.get("flags") or []),
                "blocked_until": entry.get("blocked_until"),
                "temp_blocks": int(entry.get("temp_blocks") or 0),
                "auto_banned": bool(entry.get("auto_banned")),
            })
        if entry.get("blocked_until") and int(entry["blocked_until"]) > now:
            blocks.append({
                "identity": key,
                "score": score,
                "blocked_until": entry["blocked_until"],
                "temp_blocks": int(entry.get("temp_blocks") or 0),
                "blocked_until_iso": time.strftime(
                    "%Y-%m-%d %H:%M:%S UTC", time.gmtime(int(entry["blocked_until"]))
                ),
            })
    if changed:
        with _LOCK:
            _save_state(state)
    flagged.sort(key=lambda f: f["score"], reverse=True)
    blocks.sort(key=lambda b: b["blocked_until"])
    return {
        "auto_ban_after_blocks": get_auto_ban_threshold(),
        "totals": {
            "events_total": len(events),
            "events_today": sum(1 for e in events if int(e.get("ts") or 0) >= today_start),
            "flagged": len(flagged),
            "active_blocks": len(blocks),
        },
        "flagged": flagged,
        "active_blocks": blocks,
        "recent_events": list_events(20),
    }
