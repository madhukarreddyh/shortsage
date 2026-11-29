"""Optional TOTP second factor for admin login (redesign 2026-11-27).

Standard TOTP (RFC 6238): base32 secret, HMAC-SHA1, 30-second step,
6 digits, plus/minus one step of clock tolerance. Standard library
only — no new dependency.

Default OFF. The admin enables it from the admin security page: the
server generates a secret, the admin scans the otpauth:// URL into
an authenticator app, and enabling requires one correct code. While
enabled, POST /api/admin/login answers with totp_required instead of
a session, and POST /api/admin/login/totp finishes the login.

The secret lives in backend/data/admin_settings.json under
"admin_totp" (server-side only, never returned to any client except
once, inside the setup response, so the admin can scan it).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from pathlib import Path

_SETTINGS_DIR_ENV = os.environ.get("SHORTSAGE_ANTICHEAT_DATA_DIR")
_SETTINGS_DIR = Path(_SETTINGS_DIR_ENV) if _SETTINGS_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = _SETTINGS_DIR / "admin_settings.json"

STEP_SECONDS = 30
DIGITS = 6
WINDOW_STEPS = 1


def _load_settings() -> dict:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _save_settings(settings: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)


def _totp_state() -> dict:
    return _load_settings().get("admin_totp") or {}


def is_enabled() -> bool:
    """True only when 2FA was enabled with a stored secret."""
    state = _totp_state()
    return bool(state.get("enabled")) and bool(state.get("secret"))


def generate_secret() -> str:
    """A fresh random base32 secret (160 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def otpauth_url(secret: str, account: str = "ShortSage admin") -> str:
    return (
        f"otpauth://totp/ShortSage:{account}"
        f"?secret={secret}&issuer=ShortSage&algorithm=SHA1&digits=6&period=30"
    )


def _code_for(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{value % (10 ** DIGITS):0{DIGITS}d}"


def verify_code(secret: str, code: str, now: int | None = None) -> bool:
    """Constant-time comparison across the tolerance window."""
    code = (code or "").strip()
    if len(code) != DIGITS or not code.isdigit():
        return False
    now = int(time.time()) if now is None else int(now)
    counter = now // STEP_SECONDS
    for step in range(-WINDOW_STEPS, WINDOW_STEPS + 1):
        expected = _code_for(secret, counter + step)
        if hmac.compare_digest(expected, code):
            return True
    return False


def setup() -> dict:
    """Generate a fresh secret and return it with the otpauth URL.
    The secret is stored (disabled) so the admin can scan it; it
    only takes effect after enable() verifies one code."""
    secret = generate_secret()
    settings = _load_settings()
    settings["admin_totp"] = {"enabled": False, "secret": secret}
    _save_settings(settings)
    return {"secret": secret, "otpauth_url": otpauth_url(secret)}


def enable(code: str) -> bool:
    """Enable 2FA after one correct code for the stored secret."""
    state = _totp_state()
    secret = state.get("secret") or ""
    if not secret or not verify_code(secret, code):
        return False
    settings = _load_settings()
    settings["admin_totp"] = {"enabled": True, "secret": secret}
    _save_settings(settings)
    return True


def disable() -> None:
    """Turn 2FA off and forget the secret."""
    settings = _load_settings()
    settings["admin_totp"] = {"enabled": False, "secret": ""}
    _save_settings(settings)


def verify(code: str) -> bool:
    """Verify a code against the stored secret (login second step)."""
    state = _totp_state()
    secret = state.get("secret") or ""
    if not secret:
        return False
    return verify_code(secret, code)
