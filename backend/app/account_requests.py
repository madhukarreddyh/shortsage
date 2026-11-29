"""User data export / deletion requests (redesign 2026-11-27).

A banned or suspended user can still ask for their data exported or
their account deleted — those rights are never blocked by a ban.
Requests are stored locally (backend/data/account_requests.json)
and the admin is notified; the actual export/deletion is an admin
action (no automatic deletion — deleting an account is destructive).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_ACCOUNT_REQUESTS_DATA_DIR")
_DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = _DATA_DIR / "account_requests.json"


def _load() -> list:
    try:
        data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []


def _save(rows: list) -> None:
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    os.replace(tmp, STORE_PATH)


def request_export(email: str) -> dict:
    """Record a data-export request (idempotent while pending)."""
    return _record(email, "export")


def request_deletion(email: str) -> dict:
    """Record an account-deletion request (idempotent while pending)."""
    return _record(email, "deletion")


def _record(email: str, kind: str) -> dict:
    email = (email or "").strip().lower()
    rows = _load()
    pending = next((r for r in rows
                    if r.get("email") == email and r.get("kind") == kind
                    and r.get("status") == "pending"), None)
    if pending is not None:
        return pending
    row = {"id": f"ar-{int(time.time())}-{len(rows)}", "email": email, "kind": kind,
           "status": "pending", "created_at": int(time.time())}
    rows.append(row)
    _save(rows)
    try:
        from . import anticheat as anticheat_mod
        anticheat_mod.alert_admin(
            f"Data {kind} requested",
            f"{email} requested a data {kind}. Review it in the admin panel.",
            throttle_key=f"account-request:{kind}:{email}", throttle_seconds=3600)
    except Exception:  # noqa: BLE001 - a failed alert never blocks the request
        pass
    return row


def list_requests(limit: int = 100) -> list[dict]:
    """All requests, newest first (admin view)."""
    rows = _load()
    return sorted(rows, key=lambda r: r.get("created_at", 0), reverse=True)[:max(1, limit)]
