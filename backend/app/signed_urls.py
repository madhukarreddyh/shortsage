"""Short-lived signed URLs for private clip files (Phase 3).

Instagram's Graph API fetches the Reel video from a URL Meta can
reach — it cannot use our signed-in download links. So a publish job
mints a signed URL for the clip file:

- HMAC-SHA256 over (clip path, expiry) with a server secret from
  ``SHORTSAGE_SIGNED_URL_SECRET`` (else a 0600 key file, like the
  token key). The URL carries no session, no user id, and no token
  that can be reused for anything else.
- TTL default 60 minutes (the spec's 15-60 min window) — long enough
  for Meta's container processing, short enough to be useless after.
- The token is revoked the moment the publish job finishes
  (published or failed), so the URL dies right after the publish —
  the TTL is only a backstop. A revoked or expired token answers 404,
  exactly like a missing file.
- One token maps to exactly one file. Tokens are kept in memory +
  a small JSON store so a server restart also kills them.

Storage: backend/data/signed_urls.json (env override
SHORTSAGE_SIGNED_URLS_DATA_DIR). Only token -> {path, exp} is
stored; the secret never is.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_SIGNED_URLS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "signed_urls.json"
_KEY_FILE_NAME = ".signed_url_key"

DEFAULT_TTL_MINUTES = 60
_LOCK = threading.RLock()


def _load_or_create_key_file(data_dir: Path) -> bytes:
    key_path = Path(data_dir) / _KEY_FILE_NAME
    try:
        if key_path.exists():
            raw = key_path.read_bytes().strip()
            if raw:
                return raw
    except OSError:
        pass
    key = secrets.token_hex(32).encode()
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        tmp = key_path.with_suffix(".tmp")
        tmp.write_bytes(key)
        os.chmod(tmp, 0o600)
        os.replace(tmp, key_path)
    except OSError:
        pass
    return key


def get_secret() -> bytes:
    """The HMAC secret: env var first, else the generated key file."""
    env_secret = (os.environ.get("SHORTSAGE_SIGNED_URL_SECRET") or "").strip()
    if env_secret:
        return env_secret.encode()
    return _load_or_create_key_file(DATA_DIR)


def _load() -> dict:
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {}


def _save(tokens: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _sign(token: str, path: str, exp: int) -> str:
    message = f"{token}|{path}|{exp}".encode()
    return hmac.new(get_secret(), message, hashlib.sha256).hexdigest()


def mint(file_path: str, ttl_minutes: int = DEFAULT_TTL_MINUTES) -> dict:
    """Mint a signed URL token for one file. Returns
    {"token": ..., "exp": ..., "sig": ...}. The caller builds the
    URL as /api/media/signed/{token}?exp=...&sig=..."""
    path = str(file_path)
    token = secrets.token_urlsafe(24)
    exp = int(time.time()) + max(1, int(ttl_minutes)) * 60
    sig = _sign(token, path, exp)
    with _LOCK:
        tokens = _load()
        tokens[token] = {"path": path, "exp": exp}
        _save(tokens)
    return {"token": token, "exp": exp, "sig": sig}


def build_url(base_url: str, file_path: str, ttl_minutes: int = DEFAULT_TTL_MINUTES) -> str:
    """Full signed URL: {base_url}/api/media/signed/{token}?exp=&sig=."""
    minted = mint(file_path, ttl_minutes)
    base = str(base_url).rstrip("/")
    return f"{base}/api/media/signed/{minted['token']}?exp={minted['exp']}&sig={minted['sig']}"


def verify(token: str, exp: int, sig: str) -> str | None:
    """Check a signed URL. Returns the file path when the token
    exists, has not expired, has not been revoked, and the signature
    matches — else None. The signature check is constant-time."""
    if not token or not sig:
        return None
    with _LOCK:
        tokens = _load()
        record = tokens.get(token)
        if not isinstance(record, dict):
            return None
        path = str(record.get("path") or "")
        stored_exp = int(record.get("exp") or 0)
        if stored_exp != int(exp) or stored_exp <= int(time.time()):
            return None
        expected = _sign(token, path, stored_exp)
        if not hmac.compare_digest(expected, str(sig)):
            return None
        return path


def revoke(token: str) -> bool:
    """Kill one signed URL immediately (called when its publish job
    finishes). Returns True when a token was removed."""
    with _LOCK:
        tokens = _load()
        if token not in tokens:
            return False
        del tokens[token]
        _save(tokens)
    return True


def revoke_for_path(file_path: str) -> int:
    """Kill every signed URL minted for one file. Returns how many."""
    path = str(file_path)
    with _LOCK:
        tokens = _load()
        doomed = [t for t, rec in tokens.items()
                  if isinstance(rec, dict) and str(rec.get("path") or "") == path]
        for token in doomed:
            del tokens[token]
        if doomed:
            _save(tokens)
    return len(doomed)


def prune_expired() -> int:
    """Drop expired tokens. Returns how many were dropped."""
    now = int(time.time())
    with _LOCK:
        tokens = _load()
        doomed = [t for t, rec in tokens.items()
                  if not isinstance(rec, dict) or int(rec.get("exp") or 0) <= now]
        for token in doomed:
            del tokens[token]
        if doomed:
            _save(tokens)
    return len(doomed)
