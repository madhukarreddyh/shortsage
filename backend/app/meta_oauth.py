"""The Meta developer app credentials (Phase 3) — admin-saved, never
shown in the UI.

The ShortSage Meta app (developers.facebook.com) holds the app ID +
app secret used for Facebook Login (Instagram-via-Facebook and
Facebook Page Reels) and Instagram Login. The admin saves them once
in the admin panel; env vars META_APP_ID / META_APP_SECRET win when
set. The secret is stored 0600 and is never returned by any API —
only "configured: true/false" is ever exposed.

Storage: backend/data/meta_oauth.json (0600, env override
SHORTSAGE_META_OAUTH_DATA_DIR). The secret is Fernet-encrypted at
rest (same key as the per-user connection tokens) and is never
returned by any API — only "configured: true/false" is ever exposed.
"""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from app.connections import DATA_DIR as _CONNECTIONS_DATA_DIR
from app.connections import decrypt_token, encrypt_token

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_META_OAUTH_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "meta_oauth.json"


def _load() -> dict:
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {}


def _save(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STORE_PATH)


def get_client() -> dict:
    """{"app_id": ..., "app_secret": ..., "configured": bool}.
    Env vars win over the stored record."""
    app_id = (os.environ.get("META_APP_ID") or "").strip()
    app_secret = (os.environ.get("META_APP_SECRET") or "").strip()
    if app_id or app_secret:
        return {"app_id": app_id, "app_secret": app_secret,
                "configured": bool(app_id and app_secret)}
    stored = _load()
    app_id = str(stored.get("app_id") or "")
    stored_secret = str(stored.get("app_secret") or "")
    try:
        app_secret = decrypt_token(stored_secret, _CONNECTIONS_DATA_DIR)
    except Exception:  # noqa: BLE001 — a bad record decrypts to '' (re-save)
        app_secret = ""
    return {"app_id": app_id, "app_secret": app_secret,
            "configured": bool(app_id and app_secret)}


def set_client(app_id: str, app_secret: str) -> dict:
    """Save the Meta app credentials (admin only). Returns the public
    view: configured flag only, never the secret."""
    app_id = (app_id or "").strip()
    app_secret = (app_secret or "").strip()
    if not app_id or not app_secret:
        raise ValueError("Both the Meta app ID and app secret are needed.")
    _save({"app_id": app_id,
           "app_secret": encrypt_token(app_secret, _CONNECTIONS_DATA_DIR)})
    return {"configured": True}


def public_status() -> dict:
    """What the UI may show: configured or not, never the secret."""
    return {"configured": bool(get_client().get("configured"))}


def new_state() -> str:
    """One-time OAuth state token (CSRF protection on the callback)."""
    return secrets.token_urlsafe(24)


# One-time OAuth states, keyed by user email: {email: (state, expires_at)}.
# In-memory only — a state lives 10 minutes and is consumed on first
# use, so a server restart just means the user starts the connect
# flow again. Without this check, an attacker could complete the
# Meta exchange for a victim with the attacker's own code and bind
# the attacker's Meta account to the victim's ShortSage account.
_STATE_TTL_SEC = 600
_STATES: dict = {}


def issue_state(user_email: str) -> str:
    import time as _time

    state = new_state()
    _STATES[user_email.lower()] = (state, _time.time() + _STATE_TTL_SEC)
    return state


def issue_state_for_workspace(user_email: str, workspace_id: str) -> str:
    """One-time OAuth state for a WORKSPACE connect (§11.5): the
    state binds the (member, workspace) pair, so the Meta code
    exchange can only ever bind the account to that workspace — an
    attacker cannot replay a state issued for one workspace to
    connect an account to another workspace (or to the member's
    personal account). Same 10-minute, single-use rules as the
    per-user state."""
    import time as _time

    state = new_state()
    key = f"{user_email.lower()}|ws:{workspace_id}"
    _STATES[key] = (state, _time.time() + _STATE_TTL_SEC)
    return state


def consume_state_for_workspace(user_email: str, workspace_id: str, state: str) -> bool:
    """True only when the state matches the one issued to this
    member for this workspace and has not expired; consumes it
    either way."""
    import time as _time

    key = f"{user_email.lower()}|ws:{workspace_id}"
    issued = _STATES.pop(key, None)
    if not issued:
        return False
    expected, expires_at = issued
    if _time.time() > expires_at:
        return False
    return bool(state) and secrets.compare_digest(str(state), str(expected))


def consume_state(user_email: str, state: str) -> bool:
    """True only when the state matches the one issued to this user
    and has not expired; consumes it either way."""
    import time as _time

    key = user_email.lower()
    issued = _STATES.pop(key, None)
    if not issued:
        return False
    expected, expires_at = issued
    if _time.time() > expires_at:
        return False
    return bool(state) and secrets.compare_digest(str(state), str(expected))
