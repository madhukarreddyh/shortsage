"""Admin toggles for verification methods (ShortSage).

Two switches, both admin-configurable, both readable by the public
frontend so it can render the right flow:

- email_verification_enabled: when ON, registration/forgot-password
  use the 6-digit email code path (needs SMTP). When OFF, no email is
  sent or required — recovery runs on the 4-digit PIN alone.
- pin_enabled: when ON, registration requires a 4-digit PIN and
  forgot-password accepts the PIN. When OFF, the PIN is ignored
  everywhere (existing PINs stay stored but are never checked).
- google_login_enabled: when ON, the login/signup pages show the
  "Continue with Google" button and POST /api/auth/google is
  accepted. When OFF, the button is hidden and the endpoint answers
  422. Default ON (preserves the behaviour shipped in Phase 1) — but
  turning it on does NOT make Google sign-in work by itself: the
  Google provider still needs its OAuth client enabled in the
  Supabase dashboard, and until then Google sign-in fails honestly
  with "Provider is not enabled".

Stored in backend/data/admin_settings.json under "auth_methods".
Defaults: email ON (preserves the behaviour shipped in Phase 1),
PIN ON (the user asked for the PIN system).
"""
import json
import os
from pathlib import Path

# None-aware env form (never `Path(os.environ.get("X", "")) or fallback`
# — Path("") is truthy, so that form silently resolves DATA_DIR to CWD
# and the server reads/writes ./admin_settings.json instead of data/).
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_AUTH_METHODS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = DATA_DIR / "admin_settings.json"

DEFAULTS = {"email_verification_enabled": True, "pin_enabled": True, "google_login_enabled": True}


def _load_file() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_file(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp.replace(SETTINGS_PATH)


def load_methods() -> dict:
    """Current flags (defaults fill anything missing)."""
    stored = _load_file().get("auth_methods", {})
    return {
        "email_verification_enabled": bool(stored.get("email_verification_enabled", DEFAULTS["email_verification_enabled"])),
        "pin_enabled": bool(stored.get("pin_enabled", DEFAULTS["pin_enabled"])),
        "google_login_enabled": bool(stored.get("google_login_enabled", DEFAULTS["google_login_enabled"])),
    }


def update_methods(email_verification_enabled: bool | None = None, pin_enabled: bool | None = None, google_login_enabled: bool | None = None) -> dict:
    data = _load_file()
    methods = data.get("auth_methods", {})
    if email_verification_enabled is not None:
        methods["email_verification_enabled"] = bool(email_verification_enabled)
    if pin_enabled is not None:
        methods["pin_enabled"] = bool(pin_enabled)
    if google_login_enabled is not None:
        methods["google_login_enabled"] = bool(google_login_enabled)
    data["auth_methods"] = methods
    _save_file(data)
    return load_methods()


def email_enabled() -> bool:
    return load_methods()["email_verification_enabled"]


def any_verification_required() -> bool:
    """ONE rule for signup: True when phone verification OR email
    verification is enabled, False ONLY when BOTH are off. When it
    returns False the register endpoint guarantees an immediate
    session — no phone OTP, no "check your email" screen. (Phone flag
    lives in flags.py; the lazy import avoids a module cycle.)"""
    from . import flags as flags_mod

    try:
        phone_on = bool(flags_mod.is_enabled("phone_verification"))
    except Exception:
        phone_on = False
    return phone_on or email_enabled()


def pin_enabled() -> bool:
    return load_methods()["pin_enabled"]


def google_login_enabled() -> bool:
    return load_methods()["google_login_enabled"]
