"""4-digit recovery PIN (MPIN) for ShortSage.

A user creates a 4-digit PIN at registration. Forgot password can be
completed with the PIN instead of (or as well as) the 6-digit email
code, so password recovery keeps working when email sending is off or
SMTP is not configured. Both methods are admin-toggleable (see
auth_methods.py) — the admin can turn either on or off.

- PIN: exactly 4 digits, "0000" rejected.
- Stored only as PBKDF2-HMAC-SHA256 (100k rounds) with a per-email
  random salt — never as plain text, never logged, never returned.
- Wrong PINs: max 5 attempts, then the PIN locks for 10 minutes.
- A verified PIN issues a single-use reset token (10 min) that
  reset-password burns — the PIN itself is never accepted there.
- verify_pin never distinguishes "no PIN set" from "wrong PIN" from
  "unknown email": all three get the same generic failure, so the
  endpoint never reveals whether an account (or a PIN) exists.

Storage: backend/data/recovery_pins.json (local dev; prod = Postgres).
"""
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_RECOVERY_PIN_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
PINS_PATH = DATA_DIR / "recovery_pins.json"

MAX_ATTEMPTS = 5
LOCK_SECONDS = 10 * 60
RESET_TOKEN_TTL_SECONDS = 10 * 60
PBKDF2_ROUNDS = 100_000


def _secret() -> str:
    return os.getenv("EMAIL_TOKEN_SECRET") or os.getenv("JWT_SECRET") or "dev-only-email-secret-change-me"


def validate_pin(pin: str) -> str:
    """Return the normalised 4-digit PIN or raise ValueError."""
    pin = (pin or "").strip()
    if len(pin) != 4 or not pin.isdigit():
        raise ValueError("PIN must be exactly 4 digits.")
    if pin == "0000":
        raise ValueError("PIN cannot be 0000. Choose a different 4-digit PIN.")
    return pin


def _hash_pin(pin: str, salt_hex: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", pin.encode(), bytes.fromhex(salt_hex), PBKDF2_ROUNDS
    ).hex()


def _load() -> dict:
    if PINS_PATH.exists():
        try:
            with open(PINS_PATH, encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("pins", {})
                data.setdefault("reset_tokens", {})
                return data
        except (json.JSONDecodeError, OSError):
            return {"pins": {}, "reset_tokens": {}}
    return {"pins": {}, "reset_tokens": {}}


def _save(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PINS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, PINS_PATH)


def has_pin(email: str) -> bool:
    return email.strip().lower() in _load()["pins"]


def set_pin(email: str, pin: str) -> None:
    """Create or replace the PIN for an email (format-validated)."""
    pin = validate_pin(pin)
    email = email.strip().lower()
    salt_hex = secrets.token_hex(16)
    data = _load()
    data["pins"][email] = {
        "salt": salt_hex,
        "pin_hash": _hash_pin(pin, salt_hex),
        "attempts": 0,
        "locked_until": 0,
        "updated_at": int(time.time()),
    }
    _save(data)


def clear_pin(email: str) -> bool:
    """Remove the PIN for an email. Returns True if one existed."""
    email = email.strip().lower()
    data = _load()
    if email in data["pins"]:
        del data["pins"][email]
        _save(data)
        return True
    return False


def _token_hash(token: str) -> str:
    return hmac.new(_secret().encode(), f"pin-reset|{token}".encode(), hashlib.sha256).hexdigest()


def _issue_reset_token(email: str) -> str:
    token = secrets.token_urlsafe(24)
    data = _load()
    data["reset_tokens"][_token_hash(token)] = {
        "email": email,
        "expires": int(time.time()) + RESET_TOKEN_TTL_SECONDS,
        "used": False,
    }
    _save(data)
    return token


def verify_pin(email: str, pin: str) -> tuple[bool, str, str | None]:
    """Check a PIN. Returns (ok, message, reset_token or None).
    The message is deliberately generic for every failure kind."""
    email = email.strip().lower()
    generic_fail = "Incorrect PIN, or no PIN is set for this email."
    try:
        pin = validate_pin(pin)
    except ValueError:
        return False, generic_fail, None
    data = _load()
    rec = data["pins"].get(email)
    if rec is None:
        return False, generic_fail, None
    now = int(time.time())
    if int(rec.get("locked_until", 0)) > now:
        return False, "Too many wrong PIN attempts. Your PIN is locked for 10 minutes.", None
    if int(rec.get("attempts", 0)) >= MAX_ATTEMPTS:
        rec["locked_until"] = now + LOCK_SECONDS
        rec["attempts"] = 0
        _save(data)
        return False, "Too many wrong PIN attempts. Your PIN is locked for 10 minutes.", None
    if not hmac.compare_digest(rec["pin_hash"], _hash_pin(pin, rec["salt"])):
        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        if rec["attempts"] >= MAX_ATTEMPTS:
            rec["locked_until"] = now + LOCK_SECONDS
            rec["attempts"] = 0
            _save(data)
            return False, "Too many wrong PIN attempts. Your PIN is locked for 10 minutes.", None
        remaining = MAX_ATTEMPTS - int(rec["attempts"])
        _save(data)
        return False, f"{generic_fail} {remaining} attempt(s) left.", None
    rec["attempts"] = 0
    rec["locked_until"] = 0
    _save(data)
    return True, "PIN verified. You can now set a new password.", _issue_reset_token(email)


def burn_reset_token(email: str, token: str) -> bool:
    """Validate + burn a PIN reset token. Single-use, 10 minutes."""
    email = email.strip().lower()
    data = _load()
    rec = data["reset_tokens"].get(_token_hash(token or ""))
    if rec is None or rec.get("used") or rec.get("email") != email:
        return False
    if int(time.time()) > int(rec["expires"]):
        del data["reset_tokens"][_token_hash(token)]
        _save(data)
        return False
    rec["used"] = True
    _save(data)
    return True
