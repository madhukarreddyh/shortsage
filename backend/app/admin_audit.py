"""Central admin-action audit log (Phase 7A audit completeness).

Every admin mutation writes one line here (or to its own domain log —
see below) so that who did what, and when, is always reconstructable:

- ``backend/data/admin_audit.log`` — this module: every admin settings /
  config / content change that had no domain log of its own (plan edits,
  flags, pages, maintenance, emergency settings, AI keys, beta features,
  ...). JSON lines, same shape as the payments audit log:
  ``{"ts", "at", "event", "email", "detail"}``. The ``email`` is the
  admin session email when the admin signed in via /handrika/login, else
  ``"admin"`` (raw ADMIN_TOKEN carries no identity). Secrets are NEVER
  written here — key/client/secret saves log only that keys were saved
  and which fields, never any value.
- ``payments_audit.log`` — payments.py (orders, webhooks, activations,
  refunds, gateway priority, gateway key saves).
- ``credits_audit.log`` — credits.py (grants/adjusts) and
  subscriptions.py (plan set / plan cancelled).
- ``country_audit.log`` — country.py (admin country overrides).
- ``device_audit.log`` — devices.py (admin unbinds).
- ``security_events.json`` — emergency.py (lockdown engaged/released,
  intrusion triggers) and anticheat events.

``GET /api/admin/audit`` reads all of them combined, newest first
(see :func:`list_combined`); the /handrika/audit page lists them
read-only. Audit writes never raise — a logging failure must never
break the admin action itself.

Test override ``SHORTSAGE_ADMIN_AUDIT_DATA_DIR`` points every log above
at a temp dir (the same override the sibling modules use), so the audit
suite never touches the live backend/data/ files.
"""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_ADMIN_AUDIT_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
AUDIT_PATH = DATA_DIR / "admin_audit.log"
PAYMENTS_AUDIT_PATH = DATA_DIR / "payments_audit.log"
CREDITS_AUDIT_PATH = DATA_DIR / "credits_audit.log"
COUNTRY_AUDIT_PATH = DATA_DIR / "country_audit.log"
DEVICE_AUDIT_PATH = DATA_DIR / "device_audit.log"
SECURITY_EVENTS_PATH = DATA_DIR / "security_events.json"

SOURCES = ("admin", "payments", "credits", "country", "devices", "security")
MAX_LIMIT = 200


def _now_iso(ts: int | float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc).isoformat()


def log_admin_event(event: str, detail: str, admin_email: str | None = "admin") -> None:
    """Append one admin action to admin_audit.log. Never raises and
    never records a secret — callers pass field names / on-off state
    only, never a key, secret or password value."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps({
            "ts": int(time.time()),
            "at": _now_iso(),
            "event": event,
            "email": admin_email or "admin",
            "detail": (detail or "")[:500],
        })
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _read_jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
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
        if isinstance(row, dict):
            out.append(row)
    return out


def _normalise(source: str, row: dict) -> dict:
    """One audit row from any log, in the shape the admin page shows."""
    if source == "security":
        # security_events.json rows: {id, type, ip, detail, auto_locked, at (float seconds)}
        at = row.get("at") or 0
        try:
            ts = int(at)
        except (TypeError, ValueError):
            ts = 0
        return {
            "ts": ts,
            "at": _now_iso(ts) if ts else "",
            "event": str(row.get("type") or ""),
            "source": source,
            "email": None,
            "detail": str(row.get("detail") or ""),
            "order_id": None,
            "device_id": None,
            "ip": str(row.get("ip") or ""),
        }
    ts = row.get("ts")
    at = row.get("at")
    if ts is None and at is not None:
        try:
            ts = int(at)
        except (TypeError, ValueError):
            ts = 0
    ts = int(ts or 0)
    return {
        "ts": ts,
        "at": str(at) if at else (_now_iso(ts) if ts else ""),
        "event": str(row.get("event") or ""),
        "source": source,
        "email": row.get("email"),
        "detail": str(row.get("detail") or ""),
        "order_id": row.get("order_id"),
        "device_id": row.get("device_id"),
    }


def list_audit(limit: int = 100) -> list[dict]:
    """Newest admin_audit.log entries first (admin only)."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    rows = _read_jsonl(AUDIT_PATH)
    return [_normalise("admin", r) for r in reversed(rows[-limit:])]


def list_combined(limit: int = 100, source: str | None = None) -> list[dict]:
    """Newest audit entries across ALL logs first, capped at 200.
    ``source`` filters to one log (admin/payments/credits/country/
    devices/security); unknown source -> empty list, never an error."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    wanted = (source,) if source in SOURCES else SOURCES
    entries: list[dict] = []
    if "admin" in wanted:
        entries.extend(_normalise("admin", r) for r in _read_jsonl(AUDIT_PATH))
    if "payments" in wanted:
        entries.extend(_normalise("payments", r) for r in _read_jsonl(PAYMENTS_AUDIT_PATH))
    if "credits" in wanted:
        entries.extend(_normalise("credits", r) for r in _read_jsonl(CREDITS_AUDIT_PATH))
    if "country" in wanted:
        entries.extend(_normalise("country", r) for r in _read_jsonl(COUNTRY_AUDIT_PATH))
    if "devices" in wanted:
        entries.extend(_normalise("devices", r) for r in _read_jsonl(DEVICE_AUDIT_PATH))
    if "security" in wanted:
        try:
            data = json.loads(SECURITY_EVENTS_PATH.read_text(encoding="utf-8"))
            events = data.get("events", []) if isinstance(data, dict) else []
        except (OSError, ValueError, AttributeError):
            events = []
        entries.extend(_normalise("security", e) for e in events if isinstance(e, dict))
    entries.sort(key=lambda e: e["ts"], reverse=True)
    return entries[:limit]
