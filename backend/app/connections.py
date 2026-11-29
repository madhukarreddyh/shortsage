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

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_CONNECTIONS_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data" / "connections"

# --- Token encryption ------------------------------------------------------
# Access + refresh tokens are encrypted at rest (Fernet, AES-128-CBC +
# HMAC). The key comes from the SHORTSAGE_TOKEN_ENCRYPTION_KEY env var
# (a Fernet key: base64 urlsafe 32 bytes, e.g. Fernet.generate_key()).
# When the env var is missing (local dev), a key file is generated
# once under the data dir (0600) and reused — production must set the
# env var. Values are stored as "enc:v1:<token>"; a value without the
# prefix is a legacy plaintext record and is read as-is, then
# re-saved encrypted on the next write.
_KEY_FILE_NAME = ".token_key"


def _load_or_create_key_file(data_dir: Path) -> bytes:
    key_path = Path(data_dir) / _KEY_FILE_NAME
    try:
        if key_path.exists():
            raw = key_path.read_bytes().strip()
            if raw:
                return raw
    except OSError:
        pass
    from cryptography.fernet import Fernet

    key = Fernet.generate_key()
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        tmp = key_path.with_suffix(".tmp")
        tmp.write_bytes(key)
        os.chmod(tmp, 0o600)
        os.replace(tmp, key_path)
    except OSError:
        pass
    return key


def get_encryption_key(data_dir: Path) -> bytes:
    """The Fernet key for this data dir: env var first, else the
    generated key file. Raises ValueError when the env key is set but
    is not a valid Fernet key."""
    env_key = (os.environ.get("SHORTSAGE_TOKEN_ENCRYPTION_KEY") or "").strip()
    if env_key:
        from cryptography.fernet import Fernet

        try:
            Fernet(env_key.encode())
        except Exception as e:
            raise ValueError("SHORTSAGE_TOKEN_ENCRYPTION_KEY is not a valid Fernet key.") from e
        return env_key.encode()
    return _load_or_create_key_file(Path(data_dir))


def encrypt_token(plaintext: str, data_dir: Path) -> str:
    """Encrypt one token for storage. '' stays ''."""
    if not plaintext:
        return ""
    from cryptography.fernet import Fernet

    token = Fernet(get_encryption_key(data_dir)).encrypt(str(plaintext).encode()).decode()
    return "enc:v1:" + token


def decrypt_token(stored: str, data_dir: Path) -> str:
    """Decrypt a stored token. A value without the enc:v1: prefix is
    a legacy plaintext record — returned as-is (and re-saved
    encrypted on the next write)."""
    if not stored:
        return ""
    if not str(stored).startswith("enc:v1:"):
        return str(stored)
    from cryptography.fernet import Fernet

    return Fernet(get_encryption_key(data_dir)).decrypt(str(stored)[7:].encode()).decode()


def _encrypt_record(record: dict) -> dict:
    """Encrypt the token fields of one stored connection record."""
    out = dict(record)
    for field in ("refresh_token", "access_token", "page_token"):
        if out.get(field):
            out[field] = encrypt_token(str(out[field]), DATA_DIR)
    return out


def _decrypt_record(record: dict) -> dict:
    """Decrypt the token fields of one loaded connection record
    (in-memory only — the file stays encrypted)."""
    out = dict(record)
    for field in ("refresh_token", "access_token", "page_token"):
        if out.get(field):
            try:
                out[field] = decrypt_token(str(out[field]), DATA_DIR)
            except Exception:  # noqa: BLE001 — a bad token decrypts to '' (re-connect)
                out[field] = ""
    return out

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
    "instagram": "Per-user Instagram needs the admin to save the Meta app ID + secret first (admin panel → Connected accounts → Meta app).",
    "facebook": "Per-user Facebook needs the admin to save the Meta app ID + secret first (admin panel → Connected accounts → Meta app).",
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
    if not isinstance(data, dict):
        return {}
    # Tokens are decrypted in memory only — the file stays encrypted.
    return {provider: _decrypt_record(record) if isinstance(record, dict) else record
            for provider, record in data.items()}


def _save(email: str, data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA_DIR, 0o700)
    path = _path(email)
    tmp = path.with_suffix(".tmp")
    # Tokens are encrypted before they touch the disk.
    encrypted = {provider: _encrypt_record(record) if isinstance(record, dict) else record
                 for provider, record in data.items()}
    tmp.write_text(json.dumps(encrypted, indent=2))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _public_view(provider: str, record: dict | None) -> dict:
    """What the API returns for one provider — never any token."""
    if record:
        return {
            "provider": provider,
            "label": PROVIDER_LABELS[provider],
            "status": "connected",
            "account_id": str(record.get("account_id") or ""),
            "account_name": str(record.get("account_name") or ""),
            "connected_at": record.get("connected_at"),
            "setup_note": "",
        }
    return {
        "provider": provider,
        "label": PROVIDER_LABELS[provider],
        "status": "needs_setup" if SETUP_NOTES.get(provider) else "not_connected",
        "account_id": "",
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


def save_youtube(email: str, tokens: dict, account_name: str = "", account_id: str = "") -> dict:
    """Store a user's YouTube tokens (refresh token included — the
    record is 0600 and the tokens are encrypted at rest; this record
    is never returned by any API)."""
    stored = _load(email)
    stored["youtube"] = {
        "refresh_token": str(tokens.get("refresh_token") or ""),
        "access_token": str(tokens.get("access_token") or ""),
        "expires_at": int(tokens.get("expires_at") or 0),
        "scope": str(tokens.get("scope") or ""),
        "account_id": str(account_id or (stored.get("youtube") or {}).get("account_id") or ""),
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


def save_instagram(email: str, tokens: dict, account_id: str = "",
                   account_name: str = "", page_id: str = "") -> dict:
    """Store a user's Instagram tokens (long-lived user token +
    the IG user id). The record is 0600 and the tokens are encrypted
    at rest; this record is never returned by any API."""
    stored = _load(email)
    stored["instagram"] = {
        "access_token": str(tokens.get("access_token") or ""),
        "expires_at": int(tokens.get("expires_at") or 0),
        "scope": str(tokens.get("scope") or ""),
        "account_id": str(account_id or (stored.get("instagram") or {}).get("account_id") or ""),
        "ig_user_id": str(account_id or ""),
        "account_name": account_name,
        "page_id": str(page_id or ""),
        "connected_at": int(time.time()),
    }
    _save(email, stored)
    return stored["instagram"]


def get_instagram_tokens(email: str) -> dict | None:
    """The user's stored Instagram tokens, or None when not connected."""
    record = _load(email).get("instagram")
    if not record or not record.get("access_token"):
        return None
    return dict(record)


def update_instagram_tokens(email: str, tokens: dict) -> None:
    stored = _load(email)
    record = stored.get("instagram")
    if not record:
        return
    record.update(tokens)
    _save(email, stored)


def save_facebook(email: str, tokens: dict, page_id: str = "",
                  page_name: str = "", account_name: str = "") -> dict:
    """Store a user's Facebook tokens: the long-lived user token AND
    the Page token for the Page they picked (the Page token is what
    publishes a Reel). Both are encrypted at rest; this record is
    never returned by any API."""
    stored = _load(email)
    stored["facebook"] = {
        "access_token": str(tokens.get("access_token") or ""),
        "page_token": str(tokens.get("page_token") or ""),
        "expires_at": int(tokens.get("expires_at") or 0),
        "scope": str(tokens.get("scope") or ""),
        "account_id": str(page_id or (stored.get("facebook") or {}).get("account_id") or ""),
        "page_id": str(page_id or ""),
        "page_name": page_name,
        "account_name": account_name,
        "connected_at": int(time.time()),
    }
    _save(email, stored)
    return stored["facebook"]


def get_facebook_tokens(email: str) -> dict | None:
    """The user's stored Facebook tokens, or None when not connected.
    A record with only a user token (Page not picked yet) still
    counts — the publish path refuses it with plain words until a
    Page is chosen."""
    record = _load(email).get("facebook")
    if not record or not (record.get("access_token") or record.get("page_token")):
        return None
    return dict(record)


def update_facebook_tokens(email: str, tokens: dict) -> None:
    stored = _load(email)
    record = stored.get("facebook")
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


# --- Workspace connections (Phase 7 team workspaces, §1.7 / §5.6) ------
# A workspace has its own connections, shared by all members, in
# connections/ws_<sha256(workspace_id)>.json — same provider-record
# shape plus shared_by (email that connected it) and connected_at,
# same Fernet encryption (same get_encryption_key()). The OAuth
# callback wiring is OPEN (§11.5): the callback today binds a token
# to the signed-in user's email, so these helpers cover storage +
# permissions only — connecting a workspace account goes through
# them once the callback can bind to a workspace.

def _ws_path(workspace_id: str) -> Path:
    return DATA_DIR / f"ws_{hashlib.sha256(str(workspace_id).encode()).hexdigest()}.json"


def _ws_load(workspace_id: str) -> dict:
    try:
        data = json.loads(_ws_path(workspace_id).read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {provider: _decrypt_record(record) if isinstance(record, dict) else record
            for provider, record in data.items()}


def _ws_save(workspace_id: str, data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA_DIR, 0o700)
    path = _ws_path(workspace_id)
    tmp = path.with_suffix(".tmp")
    encrypted = {provider: _encrypt_record(record) if isinstance(record, dict) else record
                 for provider, record in data.items()}
    tmp.write_text(json.dumps(encrypted, indent=2))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def list_workspace_connections(workspace_id: str) -> list[dict]:
    """All four providers for a workspace, with tokens stripped."""
    stored = _ws_load(workspace_id)
    out = []
    for provider in PROVIDERS:
        view = _public_view(provider, stored.get(provider))
        rec = stored.get(provider)
        if rec:
            view["shared_by"] = rec.get("shared_by")
        out.append(view)
    return out


def get_workspace_connection(workspace_id: str, provider: str) -> dict | None:
    """One workspace connection record (tokens decrypted in memory
    only), or None when not connected."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}.")
    return _ws_load(workspace_id).get(provider)


def save_workspace_connection(workspace_id: str, provider: str, tokens: dict,
                              account_name: str = "", account_id: str = "",
                              shared_by: str = "") -> dict:
    """Store a workspace connection (Owner/Admin only — enforced by
    the caller). Tokens are encrypted at rest, exactly like the
    per-user files."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}.")
    from datetime import datetime as _dt, timezone as _tz

    stored = _ws_load(workspace_id)
    record = {
        "provider": provider,
        "account_name": account_name or "",
        "account_id": account_id or "",
        "shared_by": (shared_by or "").strip().lower(),
        "connected_at": _dt.now(_tz.utc).isoformat(),
    }
    # Mirror the per-user record shapes: an Instagram record
    # carries ig_user_id (not just account_id), so the publisher
    # can resolve the account without a second lookup.
    if provider == "instagram" and account_id:
        record["ig_user_id"] = account_id
    for field in ("access_token", "refresh_token", "page_token",
                  "ig_user_id", "page_id", "expires_at", "token_type"):
        if tokens.get(field) is not None:
            record[field] = tokens[field]
    stored[provider] = record
    _ws_save(workspace_id, stored)
    return json.loads(json.dumps(record))


def update_workspace_connection(workspace_id: str, provider: str, tokens: dict) -> dict | None:
    """Merge fields into a stored workspace connection (token refresh
    paths). Only the given fields change — shared_by, connected_at,
    account name/id and the provider record shape are preserved.
    Returns the updated record, or None when nothing is stored for
    that provider yet."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}.")
    stored = _ws_load(workspace_id)
    record = stored.get(provider)
    if not isinstance(record, dict):
        return None
    for field in ("access_token", "refresh_token", "page_token",
                  "ig_user_id", "page_id", "page_name", "account_name",
                  "account_id", "expires_at", "refresh_expires_at",
                  "token_type", "scope", "open_id"):
        if tokens.get(field) is not None:
            record[field] = tokens[field]
    stored[provider] = record
    _ws_save(workspace_id, stored)
    return json.loads(json.dumps(record))


def disconnect_workspace(workspace_id: str, provider: str) -> bool:
    """Delete one provider's workspace connection. Returns True when
    something was removed."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}.")
    stored = _ws_load(workspace_id)
    if provider not in stored:
        return False
    del stored[provider]
    _ws_save(workspace_id, stored)
    return True


def delete_workspace_connections(workspace_id: str) -> bool:
    """Remove the whole workspace connection file (workspace
    deletion). Returns True when a file was removed."""
    try:
        _ws_path(workspace_id).unlink()
        return True
    except OSError:
        return False


def count_connections() -> dict:
    """Admin counts: how many users have each provider connected.
    Reads only the per-user files' provider keys — never tokens, and
    never the email (the filename is a hash). A missing data dir
    means zero connections."""
    counts = {"total_users": 0, **{p: 0 for p in PROVIDERS}}
    if not DATA_DIR.is_dir():
        return counts
    for path in DATA_DIR.glob("*.json"):
        # Workspace connection files (ws_<hash>.json) are team
        # accounts, not users — they never count here.
        if path.name.startswith("ws_"):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                stored = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(stored, dict):
            continue
        # Only a real connection record counts (a file with at least
        # one provider key) — a data dir shared with other stores
        # must not inflate the user count with unrelated files.
        if not any(stored.get(provider) for provider in PROVIDERS):
            continue
        counts["total_users"] += 1
        for provider in PROVIDERS:
            if stored.get(provider):
                counts[provider] += 1
    return counts
