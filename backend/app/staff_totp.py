"""TOTP second factor for staff login (ShortSage staff system).

Standard TOTP (RFC 6238): base32 secret, HMAC-SHA1, 30-second step,
6 digits, plus/minus one step of clock tolerance. Standard library
only — no new dependency. Pure helpers: secrets live in the staff
member record (staff.py), never in this module.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time

STEP_SECONDS = 30
DIGITS = 6
WINDOW_STEPS = 1


def generate_secret() -> str:
    """A fresh random base32 secret (160 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def otpauth_url(secret: str, account: str) -> str:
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


def current_code(secret: str, now: int | None = None) -> str:
    """The valid code right now (utility for tests and for the
    setup check — it needs the secret, so it proves nothing on its
    own)."""
    now = int(time.time()) if now is None else int(now)
    return _code_for(secret, now // STEP_SECONDS)


def verify_code(secret: str, code: str, now: int | None = None) -> bool:
    """Constant-time comparison across the tolerance window."""
    code = (code or "").strip()
    if not secret or len(code) != DIGITS or not code.isdigit():
        return False
    now = int(time.time()) if now is None else int(now)
    counter = now // STEP_SECONDS
    for step in range(-WINDOW_STEPS, WINDOW_STEPS + 1):
        expected = _code_for(secret, counter + step)
        if hmac.compare_digest(expected, code):
            return True
    return False
