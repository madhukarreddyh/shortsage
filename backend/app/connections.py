"""Per-user connected social accounts — each ShortSage user connects
THEIR OWN YouTube / Instagram / Facebook / TikTok account, and uploads
go from ShortSage to that account only, when the user presses Publish
(like OpusClip). Nothing is ever posted without that press, and a
connection is only ever used to upload the clips the user chose.

What works today:
- YouTube: real per-user OAuth (the app's Google OAuth client, desktop
  flow). The refresh token is stored per user, 0600, and is never
  returned by any API — only the account name and connection time are.
- Instagram / Facebook / TikTok: NOT connectable per user yet. A real
  per-user connection needs a Meta developer app (Facebook Login +
  instagram_content_publish, app review) for Instagram/Facebook, and a
  TikTok developer app for TikTok. Until those exist, the list endpoint
  says so honestly ("needs_setup") and the owner's accounts keep
  publishing through the admin path on the project page.
  TikTok is half-way there: the developer app exists ("ShortSage",
  client key awa6c5dfuk57uuqa) and the per-user token storage +
  exchange exist (save_tiktok / get_tiktok_tokens, used by
  tiktok_publish.exchange_code_for_user), but the admin has not saved
  the client secret yet and the Settings page has no TikTok connect
  button (only YouTube has one there).

Storage: one file per user, ``backend/data/connections/<sha256(email)>.json``
(0600, directory 0700), mapping provider -> record. The filename is a
hash so the email is not visible in the directory listing.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

DATA_DIR = Path(os.environ.get("SHORTSAGE_CONNECTIONS_DATA_DIR", "")) or Path(__file__).resolve().parent.parent / "data" / "connections"

PROVIDERS = ("youtube", "instagram", "facebook", "tiktok")

PROVIDER_LABELS = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "facebook": "Facebook",
    "tiktok": "TikTok",
}

# Honest reason a provider cannot be connected per user yet.
SETUP_NOTES = {
    "youtube": "",
    "instagram": "Per-user Instagram needs a Meta developer app (Facebook Login + instagram_content_publish, app review). Until then, the owner's Instagram accounts publish from the project page.",
    "facebook": "Per-user Facebook needs a Meta developer app (Facebook Login). Until then, the owner's Facebook profile and Pages publish from the project page.",
    "tiktok": "Per-user TikTok needs the admin to save the TikTok client key + secret first (admin panel → TikTok publishing).",
}


def _user_key(email: str) -> str:
    return hashlib.sha256((email or "").strip().lower().encode()).hexdigest()


def _path(email: str) -> Path:
    return DATA_DIR / f"{_user_key(email)}.json"


def _load(email: str) -> dict:
    try:
        data = json.loads(_path(email).read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(email: str, data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA_DIR, 0o700)
    path = _path(email)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _public_view(provider: str, record: dict | None) -> dict:
    """What the API returns for one provider — never any token."""
    if record:
        return {
            "provider": provider,
            "label": PROVIDER_LABELS[provider],
            "status": "connected",
            "account_name": str(record.get("account_name") or ""),
            "connected_at": record.get("connected_at"),
            "setup_note": "",
        }
    return {
        "provider": provider,
        "label": PROVIDER_LABELS[provider],
        "status": "needs_setup" if SETUP_NOTES.get(provider) else "not_connected",
        "account_name": "",
        "connected_at": None,
        "setup_note": SETUP_NOTES.get(provider, ""),
    }


def list_connections(email: str) -> list[dict]:
    """All four providers for this user, with tokens stripped."""
    stored = _load(email)
    return [_public_view(p, stored.get(p)) for p in PROVIDERS]


def get_connection(email: str, provider: str) -> dict | None:
    return _load(email).get(provider)


def save_youtube(email: str, tokens: dict, account_name: str = "") -> dict:
    """Store a user's YouTube tokens (refresh token included — this
    record is 0600 and is never returned by any API)."""
    stored = _load(email)
    stored["youtube"] = {
        "refresh_token": str(tokens.get("refresh_token") or ""),
        "access_token": str(tokens.get("access_token") or ""),
        "expires_at": int(tokens.get("expires_at") or 0),
        "scope": str(tokens.get("scope") or ""),
        "account_name": account_name,
        "connected_at": int(time.time()),
    }
    _save(email, stored)
    return stored["youtube"]


def get_youtube_tokens(email: str) -> dict | None:
    """The user's stored YouTube tokens, or None when not connected."""
    record = _load(email).get("youtube")
    if not record or not record.get("refresh_token"):
        return None
    return dict(record)


def update_youtube_tokens(email: str, tokens: dict) -> None:
    stored = _load(email)
    record = stored.get("youtube")
    if not record:
        return
    record.update(tokens)
    _save(email, stored)


def save_tiktok(email: str, tokens: dict, account_name: str = "") -> dict:
    """Store a user's TikTok tokens (refresh token included — this
    record is 0600 and is never returned by any API)."""
    stored = _load(email)
    stored["tiktok"] = {
        "refresh_token": str(tokens.get("refresh_token") or ""),
        "access_token": str(tokens.get("access_token") or ""),
        "expires_at": int(tokens.get("expires_at") or 0),
        "refresh_expires_at": int(tokens.get("refresh_expires_at") or 0),
        "scope": str(tokens.get("scope") or ""),
        "open_id": str(tokens.get("open_id") or ""),
        "account_name": account_name,
        "connected_at": int(time.time()),
    }
    _save(email, stored)
    return stored["tiktok"]


def get_tiktok_tokens(email: str) -> dict | None:
    """The user's stored TikTok tokens, or None when not connected."""
    record = _load(email).get("tiktok")
    if not record or not record.get("refresh_token"):
        return None
    return dict(record)


def update_tiktok_tokens(email: str, tokens: dict) -> None:
    stored = _load(email)
    record = stored.get("tiktok")
    if not record:
        return
    record.update(tokens)
    _save(email, stored)


def disconnect(email: str, provider: str) -> bool:
    """Delete one provider's connection (tokens included). The app can
    no longer upload to that account. Returns True when something was
    removed."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}.")
    stored = _load(email)
    if provider not in stored:
        return False
    del stored[provider]
    _save(email, stored)
    return True
