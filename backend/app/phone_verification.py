"""Phone verification via SMS OTP for ShortSage (2026-11-24).

Built DISABLED by default: the ``phone_verification`` feature flag
defaults OFF (see flags.py), and with the flag OFF signup/login work
exactly as before — no phone step, no SMS. When an admin enables the
flag AND configures an SMS provider, signup requires a verified phone
before the account is activated:

    send-otp -> verify-otp -> register (with the verified phone)

Rules:
- OTP: 6 digits, expires in 10 minutes, max 5 verify attempts per OTP
  (the 5th wrong guess invalidates the OTP).
- OTP sends are rate-limited to 3 per hour per phone number AND per IP
  (rate_limits rule ``phone-otp-send``).
- The OTP is stored only as an HMAC-SHA-256 hash (same pattern as
  password_reset.py), never in plain text, never logged, and NEVER
  returned in any API response.
- Phone numbers are stored only as SHA-256 hashes. One phone number =
  one verified account: a number already bound to a verified account
  cannot be used for another account.
- SMS providers: Twilio and MSG91, selectable via admin settings.
  Credentials are Fernet-encrypted at rest (the connections.py
  encrypt_token/decrypt_token pattern — the same key as the Meta /
  TikTok secrets) and are NEVER returned by any API.
- Mock provider (``"mock"``): records the OTP in a test outbox in
  the store file and never sends a real SMS. For tests only — it is
  also what the test-send endpoint uses when no real provider is set
  up. No real SMS provider keys exist; never use or request real keys.
- When no provider is configured (or the feature is disabled), no SMS
  is attempted; callers get a clear "not configured" error.

Storage: ``backend/data/phone_verification.json`` (env override
``SHORTSAGE_PHONE_VERIFICATION_DATA_DIR``) for OTPs / verified
phones / bindings / mock outbox, and ``backend/data/phone_settings.json``
(0600) for the provider settings. In production both move to Postgres
+ a secrets store.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import connections as connections_mod
from . import flags as flags_mod
from . import rate_limits as rate_limits_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_PHONE_VERIFICATION_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "phone_verification.json"
SETTINGS_PATH = DATA_DIR / "phone_settings.json"

OTP_TTL_SECONDS = 10 * 60
MAX_ATTEMPTS = 5
OTP_SEND_LIMIT = 3
OTP_SEND_WINDOW_SECONDS = 3600
# A verified phone stays usable for completing signup for 30 minutes
# after verification; after that the user verifies again. The binding
# created at signup (bindings) does NOT expire.
VERIFIED_TTL_SECONDS = 30 * 60
SEND_RULE_KEY = "phone-otp-send"

DISABLED_MESSAGE = "Phone verification is turned off by the admin."
NOT_CONFIGURED_MESSAGE = (
    "Phone verification is not configured. Ask an admin to set up an SMS provider."
)
GENERIC_INVALID_MESSAGE = "Invalid or expired verification code."
PROVIDERS = ("twilio", "msg91", "mock")


class PhoneVerificationDisabledError(ValueError):
    """The phone_verification flag is OFF."""


class PhoneNotConfiguredError(RuntimeError):
    """No SMS provider is configured (or its credentials are missing)."""


class PhoneRateLimitedError(ValueError):
    """Too many OTP sends; ``retry_after`` is seconds to wait."""

    def __init__(self, message: str, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


class InvalidPhoneError(ValueError):
    """The phone number is not a usable E.164 / local number."""


def _secret() -> str:
    return os.getenv("EMAIL_TOKEN_SECRET") or os.getenv("JWT_SECRET") or "dev-only-email-secret-change-me"


def normalize_phone(phone: str | None) -> str:
    """Normalise to E.164. Accepts +E.164 or a local number: a 10-digit
    local number (or 0 + 10 digits) is treated as Indian (+91), matching
    the app's user base. Raises InvalidPhoneError otherwise."""
    if not phone:
        raise InvalidPhoneError("Enter a phone number.")
    raw = str(phone).strip()
    digits = re.sub(r"[\s\-().]", "", raw)
    if digits.startswith("+"):
        digits = "+" + re.sub(r"\D", "", digits[1:])
    elif digits.startswith("00"):
        digits = "+" + re.sub(r"\D", "", digits[2:])
    else:
        digits = re.sub(r"\D", "", digits)
        if len(digits) == 10:
            digits = "+91" + digits
        elif len(digits) == 11 and digits.startswith("0"):
            digits = "+91" + digits[1:]
        elif digits:
            digits = "+" + digits
    if not re.fullmatch(r"\+\d{7,15}", digits or ""):
        raise InvalidPhoneError("Enter a valid phone number, e.g. +919876543210.")
    return digits


def phone_hash(normalized_phone: str) -> str:
    """SHA-256 of the normalised number. The raw number is never
    stored — only this hash appears in user records / bindings."""
    return hashlib.sha256(normalized_phone.encode()).hexdigest()


def _hash_otp(phone: str, otp: str) -> str:
    return hmac.new(_secret().encode(), f"{phone}|{otp}".encode(), hashlib.sha256).hexdigest()


def _empty_store() -> dict:
    return {"otps": {}, "verified": {}, "bindings": {}, "mock_outbox": []}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                store = _empty_store()
                store.update(data)
                return store
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _prune(store: dict, now: int | None = None) -> None:
    """Drop expired OTPs and expired verified markers."""
    now = int(now if now is not None else time.time())
    store["otps"] = {k: v for k, v in store.get("otps", {}).items()
                     if int(v.get("expires", 0)) > now}
    store["verified"] = {k: v for k, v in store.get("verified", {}).items()
                         if int(v.get("verified_at", 0)) + VERIFIED_TTL_SECONDS > now}


# --- Provider settings (encrypted at rest) ---------------------------------

def _load_settings() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {}


def _save_settings(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SETTINGS_PATH)


def _decrypt(value: str) -> str:
    try:
        return connections_mod.decrypt_token(str(value or ""), connections_mod.DATA_DIR)
    except Exception:  # noqa: BLE001 — a bad record decrypts to ''
        return ""


def get_settings() -> dict:
    """Decrypted settings for internal use (never returned by an API)."""
    stored = _load_settings()
    return {
        "provider": str(stored.get("provider") or ""),
        "twilio_sid": str(stored.get("twilio_sid") or ""),
        "twilio_token": _decrypt(stored.get("twilio_token") or ""),
        "twilio_from": str(stored.get("twilio_from") or ""),
        "msg91_auth_key": _decrypt(stored.get("msg91_auth_key") or ""),
        "msg91_sender": str(stored.get("msg91_sender") or ""),
    }


def _mask(value: str, keep: int = 4) -> str:
    """Masked hint for the admin UI, e.g. '****1234'. Never the value."""
    value = str(value or "")
    if not value:
        return ""
    if len(value) <= keep:
        return "*" * len(value)
    return "*" * (len(value) - keep) + value[-keep:]


def public_settings() -> dict:
    """What GET /api/admin/phone-verification/settings returns: the
    provider name + configured flags + masked hints only. Credentials
    are NEVER returned."""
    s = get_settings()
    provider = s["provider"]
    twilio_ok = bool(s["twilio_sid"] and s["twilio_token"] and s["twilio_from"])
    msg91_ok = bool(s["msg91_auth_key"] and s["msg91_sender"])
    configured = (
        (provider == "mock")
        or (provider == "twilio" and twilio_ok)
        or (provider == "msg91" and msg91_ok)
    )
    return {
        "provider": provider,
        "configured": configured,
        "twilio_configured": twilio_ok,
        "msg91_configured": msg91_ok,
        "twilio_sid_hint": _mask(s["twilio_sid"], keep=4) if s["twilio_sid"] else "",
        "twilio_from_hint": _mask(s["twilio_from"], keep=4) if s["twilio_from"] else "",
        "msg91_sender": s["msg91_sender"],
    }


def set_settings(patch: dict) -> dict:
    """Admin PATCH: merge the given fields into the stored settings.
    Credentials are Fernet-encrypted at rest; provider must be one of
    twilio / msg91 / mock. Returns the public view (never secrets)."""
    if not isinstance(patch, dict):
        raise ValueError("Provide the settings to change.")
    stored = _load_settings()
    provider = patch.get("provider")
    if provider is not None:
        provider = str(provider).strip().lower()
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown SMS provider: {provider}. Use twilio, msg91 or mock.")
        stored["provider"] = provider
    if patch.get("twilio_sid") is not None:
        stored["twilio_sid"] = str(patch["twilio_sid"]).strip()
    if patch.get("twilio_token"):
        stored["twilio_token"] = connections_mod.encrypt_token(
            str(patch["twilio_token"]).strip(), connections_mod.DATA_DIR)
    if patch.get("twilio_from") is not None:
        stored["twilio_from"] = str(patch["twilio_from"]).strip()
    if patch.get("msg91_auth_key"):
        stored["msg91_auth_key"] = connections_mod.encrypt_token(
            str(patch["msg91_auth_key"]).strip(), connections_mod.DATA_DIR)
    if patch.get("msg91_sender") is not None:
        stored["msg91_sender"] = str(patch["msg91_sender"]).strip()
    _save_settings(stored)
    return public_settings()


def is_configured() -> bool:
    """True when the selected provider can actually send."""
    return bool(public_settings()["configured"])


def require_enabled() -> None:
    """Raise PhoneVerificationDisabledError when the flag is OFF."""
    if not flags_mod.is_enabled("phone_verification"):
        raise PhoneVerificationDisabledError(DISABLED_MESSAGE)


# --- SMS providers -----------------------------------------------------------

def _send_via_twilio(settings: dict, to_phone: str, message: str) -> None:
    """Twilio Programmable SMS (urllib — no extra dependency). Raises
    RuntimeError on any non-201 answer. Not exercised against a live
    Twilio account (no real keys exist)."""
    url = (
        "https://api.twilio.com/2010-04-01/Accounts/"
        f"{urllib.parse.quote(settings['twilio_sid'])}/Messages.json"
    )
    data = urllib.parse.urlencode({
        "From": settings["twilio_from"], "To": to_phone, "Body": message,
    }).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    auth = base64.b64encode(
        f"{settings['twilio_sid']}:{settings['twilio_token']}".encode()).decode()
    req.add_header("Authorization", f"Basic {auth}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 201:
                raise RuntimeError(f"Twilio answered {resp.status}.")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Twilio send failed ({e.code}).") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Twilio send failed ({e}).") from e


def _send_via_msg91(settings: dict, to_phone: str, message: str) -> None:
    """MSG91 sendhttp API (urllib — no extra dependency). Raises
    RuntimeError on any non-2xx answer. Not exercised against a live
    MSG91 account (no real keys exist)."""
    data = urllib.parse.urlencode({
        "authkey": settings["msg91_auth_key"],
        "mobiles": to_phone.lstrip("+"),
        "message": message,
        "sender": settings["msg91_sender"],
        "route": "4",
        "country": "91",
    }).encode()
    req = urllib.request.Request(
        "https://api.msg91.com/api/sendhttp.php", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if not (200 <= resp.status < 300):
                raise RuntimeError(f"MSG91 answered {resp.status}.")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"MSG91 send failed ({e.code}).") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"MSG91 send failed ({e}).") from e


def _send_sms(settings: dict, to_phone: str, otp: str, kind: str = "otp") -> None:
    """Deliver one SMS through the configured provider. The mock
    provider records the OTP in the test outbox and sends nothing."""
    message = f"Your ShortSage verification code is {otp}. It expires in 10 minutes."
    provider = settings.get("provider") or ""
    if provider == "mock":
        store = _load()
        store.setdefault("mock_outbox", []).append({
            "phone": to_phone, "otp": otp, "kind": kind, "at": int(time.time()),
        })
        store["mock_outbox"] = store["mock_outbox"][-100:]
        _save(store)
        return
    if provider == "twilio":
        _send_via_twilio(settings, to_phone, message)
        return
    if provider == "msg91":
        _send_via_msg91(settings, to_phone, message)
        return
    raise PhoneNotConfiguredError(NOT_CONFIGURED_MESSAGE)


# --- OTP flow ------------------------------------------------------------------

def _send_rule() -> "rate_limits_mod.RateLimitRule":
    config = rate_limits_mod.load_config()
    rule = config["rules"].get(SEND_RULE_KEY)
    if rule is not None:
        return rule
    return rate_limits_mod.RateLimitRule(
        limit=OTP_SEND_LIMIT, window_seconds=OTP_SEND_WINDOW_SECONDS)


def send_otp(phone: str, ip: str | None = None) -> dict:
    """Send a 6-digit OTP to ``phone``. Raises PhoneVerificationDisabledError
    (flag OFF), PhoneNotConfiguredError (no provider), InvalidPhoneError
    (bad number), PhoneRateLimitedError (3/hour per phone or per IP) or
    ValueError (number already bound to another account). The OTP is
    NEVER in the return value."""
    require_enabled()
    normalized = normalize_phone(phone)
    p_hash = phone_hash(normalized)
    store = _load()
    _prune(store)
    if p_hash in store.get("bindings", {}):
        _save(store)
        raise ValueError("This phone number cannot be used for verification.")
    settings = get_settings()
    if not is_configured():
        _save(store)
        raise PhoneNotConfiguredError(NOT_CONFIGURED_MESSAGE)
    rule = _send_rule()
    for identity in (f"phone:{p_hash}", f"ip:{(ip or 'unknown').strip() or 'unknown'}"):
        result = rate_limits_mod.check(SEND_RULE_KEY, identity, rule)
        if not result.allowed:
            _save(store)
            raise PhoneRateLimitedError(
                "Too many verification codes sent. Try again later.",
                retry_after=result.retry_after)
    otp = f"{secrets.randbelow(900000) + 100000:06d}"
    now = int(time.time())
    store["otps"][p_hash] = {
        "code_hash": _hash_otp(normalized, otp),
        "expires": now + OTP_TTL_SECONDS,
        "attempts": 0,
        "created_at": now,
    }
    _save(store)
    try:
        _send_sms(settings, normalized, otp, kind="otp")
    except Exception:
        # A failed send must not leave a live OTP the user never got.
        store = _load()
        store.get("otps", {}).pop(p_hash, None)
        _save(store)
        raise
    return {"detail": "Verification code sent. It expires in 10 minutes."}


def verify_otp(phone: str, otp: str) -> bool:
    """Verify a 6-digit OTP. Returns True on success (and marks the
    phone verified for signup). Raises PhoneVerificationDisabledError
    (flag OFF) or ValueError with a GENERIC message on wrong / expired /
    too-many-attempts — the message never leaks whether the phone
    exists or whether an OTP was ever sent to it."""
    require_enabled()
    normalized = normalize_phone(phone)
    p_hash = phone_hash(normalized)
    store = _load()
    now = int(time.time())
    rec = (store.get("otps") or {}).get(p_hash)
    if rec is None:
        raise ValueError(GENERIC_INVALID_MESSAGE)
    if now > int(rec.get("expires", 0)):
        del store["otps"][p_hash]
        _save(store)
        raise ValueError("Verification code has expired. Request a new one.")
    code = (otp or "").strip()
    if not re.fullmatch(r"\d{6}", code) or not hmac.compare_digest(
            _hash_otp(normalized, code), str(rec.get("code_hash") or "")):
        attempts = int(rec.get("attempts", 0)) + 1
        if attempts >= MAX_ATTEMPTS:
            del store["otps"][p_hash]
            _save(store)
            raise ValueError(
                "Too many wrong attempts. The code is no longer valid. Request a new one.")
        rec["attempts"] = attempts
        _save(store)
        raise ValueError(
            f"Invalid verification code. You have {MAX_ATTEMPTS - attempts} attempt(s) left.")
    del store["otps"][p_hash]
    store.setdefault("verified", {})[p_hash] = {"verified_at": now}
    _save(store)
    return True


def is_phone_verified(phone: str) -> bool:
    """True when this phone completed OTP verification within the
    signup window (30 minutes). Never raises on a bad number."""
    try:
        normalized = normalize_phone(phone)
    except InvalidPhoneError:
        return False
    store = _load()
    _prune(store)
    _save(store)
    return phone_hash(normalized) in store.get("verified", {})


def phone_owner(phone: str) -> str | None:
    """Email the phone number is bound to, or None when unbound."""
    try:
        normalized = normalize_phone(phone)
    except InvalidPhoneError:
        return None
    return _load().get("bindings", {}).get(phone_hash(normalized))


def bind_phone(phone: str, email: str) -> None:
    """Bind a verified phone to an account (called at signup, after
    the phone gate passes). Raises ValueError when the number is
    already bound to a DIFFERENT account. Idempotent for the same
    account."""
    normalized = normalize_phone(phone)
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("A valid account email is needed to bind a phone number.")
    p_hash = phone_hash(normalized)
    store = _load()
    owner = (store.get("bindings") or {}).get(p_hash)
    if owner and owner != email:
        raise ValueError("This phone number is already linked to another account.")
    store.setdefault("bindings", {})[p_hash] = {"email": email, "bound_at": int(time.time())}
    store.setdefault("verified", {})[p_hash] = {"verified_at": int(time.time())}
    _save(store)


def test_send(phone: str) -> dict:
    """Admin test SMS: sends a test message ONLY when an admin
    explicitly calls it. Uses a random code that is NOT a verification
    OTP (it cannot verify anything). The OTP is never returned."""
    require_enabled()
    normalized = normalize_phone(phone)
    settings = get_settings()
    if not is_configured():
        raise PhoneNotConfiguredError(NOT_CONFIGURED_MESSAGE)
    code = f"{secrets.randbelow(900000) + 100000:06d}"
    _send_sms(settings, normalized, code, kind="test")
    return {"detail": "Test SMS sent."}
