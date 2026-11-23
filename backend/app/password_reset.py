"""Forgot password via 6-digit email code (ShortSage).

Flow: forgot-password -> code emailed -> verify code -> reset password
with a new password that must pass the strong policy. The code:
- is 6 digits, expires in 10 minutes, single-use;
- is stored only as a SHA-256 hash (salted with the email-token secret),
  never as plain text, never logged, never returned in any API response;
- allows max 5 wrong attempts, then it is invalidated;
- is rate-limited to max 3 codes per hour per email.

Storage: backend/data/password_reset_codes.json (local dev; prod =
Postgres). Passwords are never stored here — reset only validates the
new password; the actual password change happens in Supabase (Phase 6).
"""
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from . import auth_password as auth_password_mod
from . import email as email_mod

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CODES_PATH = DATA_DIR / "password_reset_codes.json"

CODE_TTL_SECONDS = 10 * 60
MAX_ATTEMPTS = 5
MAX_CODES_PER_HOUR = 3

GENERIC_MESSAGE = "If an account exists for this email, a 6-digit reset code was sent. The code expires in 10 minutes."


def _secret() -> str:
    return os.getenv("EMAIL_TOKEN_SECRET") or os.getenv("JWT_SECRET") or "dev-only-email-secret-change-me"


def _hash_code(email: str, code: str) -> str:
    return hmac.new(_secret().encode(), f"{email}|{code}".encode(), hashlib.sha256).hexdigest()


def _load() -> dict:
    if CODES_PATH.exists():
        try:
            with open(CODES_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {"codes": {}, "requests": {}}
    return {"codes": {}, "requests": {}}


def _save(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CODES_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, CODES_PATH)


def _prune(data: dict, email: str) -> None:
    """Drop expired/used records for this email before any check."""
    now = int(time.time())
    rec = data["codes"].get(email)
    if rec and (rec.get("used") or now > int(rec["expires"])):
        del data["codes"][email]
    data["requests"][email] = [t for t in data["requests"].get(email, []) if now - int(t) < 3600]


class RateLimitedError(ValueError):
    pass


class SmtpNotConfiguredError(RuntimeError):
    pass


def request_code(email: str, send: bool = True) -> str:
    """Create a code and send it. Raises SmtpNotConfiguredError when
    SMTP is not set up (endpoint turns this into an honest 501) and
    RateLimitedError after 3 codes/hour. Returns the generic message.
    ``send=False`` skips emailing (direct function tests only)."""
    email = email.strip().lower()
    if not email_mod.smtp_configured() and send:
        raise SmtpNotConfiguredError("Email sending is not configured — set SMTP_HOST, SMTP_USER and SMTP_PASSWORD in the backend environment.")
    data = _load()
    _prune(data, email)
    if len(data["requests"].get(email, [])) >= MAX_CODES_PER_HOUR:
        raise RateLimitedError("Too many reset codes requested. Please try again in an hour.")
    code = f"{secrets.randbelow(900000) + 100000:06d}"  # 6 digits, never starts with 0
    now = int(time.time())
    data["codes"][email] = {
        "code_hash": _hash_code(email, code),
        "expires": now + CODE_TTL_SECONDS,
        "attempts": 0,
        "used": False,
        "verified": False,
        "created_at": now,
    }
    data["requests"].setdefault(email, []).append(now)
    _save(data)
    if send:
        email_mod.send_reset_code_email(email, code)
    return GENERIC_MESSAGE


def verify_code(email: str, code: str) -> tuple[bool, str]:
    """Check a code. Wrong codes count against the 5-attempt limit;
    the 5th wrong attempt invalidates the code. A correct code marks
    the record verified (reset-password then burns it)."""
    email = email.strip().lower()
    data = _load()
    rec = data["codes"].get(email)
    if rec is None:
        return False, "Invalid or expired code. Request a new one."
    now = int(time.time())
    if rec.get("used"):
        return False, "This code was already used. Request a new one."
    if now > int(rec["expires"]):
        del data["codes"][email]
        _save(data)
        return False, "This code has expired (10 minutes). Request a new one."
    if int(rec["attempts"]) >= MAX_ATTEMPTS:
        del data["codes"][email]
        _save(data)
        return False, "Too many wrong attempts. This code is invalid — request a new one."
    if not hmac.compare_digest(rec["code_hash"], _hash_code(email, code.strip())):
        rec["attempts"] = int(rec["attempts"]) + 1
        if rec["attempts"] >= MAX_ATTEMPTS:
            del data["codes"][email]
            _save(data)
            return False, "Too many wrong attempts. This code is invalid — request a new one."
        remaining = MAX_ATTEMPTS - int(rec["attempts"])
        _save(data)
        return False, f"Wrong code. {remaining} attempt(s) left."
    rec["verified"] = True
    _save(data)
    return True, "Code verified. You can now set a new password."


def reset_password(email: str, code: str, new_password: str) -> tuple[bool, str]:
    """Burn a verified code and accept a new password. The code must
    match, be unexpired and unused; the password must pass the strong
    policy. Returns (ok, message). The password itself is NOT stored
    here — Supabase owns it once auth is wired (Phase 6)."""
    email = email.strip().lower()
    data = _load()
    rec = data["codes"].get(email)
    if rec is None or rec.get("used"):
        return False, "Invalid or expired code. Request a new one."
    if int(time.time()) > int(rec["expires"]):
        del data["codes"][email]
        _save(data)
        return False, "This code has expired (10 minutes). Request a new one."
    if not hmac.compare_digest(rec["code_hash"], _hash_code(email, code.strip())):
        return False, "Invalid code. Request a new one."
    try:
        auth_password_mod.validate_password(new_password, identity=email)
    except ValueError as e:
        return False, str(e)
    rec["used"] = True
    rec["verified"] = False
    _save(data)
    return True, "Password reset. You can now log in with your new password."
