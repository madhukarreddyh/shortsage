"""Country lock for ShortSage.

Rules (user decision 2026-11-21):
- A user's country is set ONCE at signup — from the IP country
  (Cloudflare ``CF-IPCountry`` header) or from the country the user
  picks on the signup form (default suggestion comes from the IP).
- Once saved, the user CANNOT change it. ``PATCH /api/user/country``
  always returns 403: "Country is locked after signup. Contact support
  to change it." This stops price switching (India = INR, others = USD).
- ONLY an admin can change it: ``POST /api/admin/users/{id}/country``
  (X-Admin-Token). Every admin change is audit-logged.

Currency: ``IN`` -> INR, every other country -> USD.

Local-dev storage: ``backend/data/user_countries.json`` (gitignored user
data) + ``backend/data/country_audit.log`` (JSON lines). In production
this is ``profiles.country`` / ``profiles.currency`` in Postgres, and
the admin change writes to ``audit_logs``.
"""
import json
import os
import re
import time
from pathlib import Path

DATA_DIR = Path(os.environ.get("SHORTSAGE_COUNTRY_DATA_DIR", "")) or Path(__file__).resolve().parent.parent / "data"
COUNTRIES_PATH = DATA_DIR / "user_countries.json"
AUDIT_PATH = DATA_DIR / "country_audit.log"

LOCKED_MESSAGE = "Country is locked after signup. Contact support to change it."

_CODE_RE = re.compile(r"^[A-Z]{2}$")
# ISO 3166-1 user-assigned / reserved codes are not real countries
# (AA, QM-QZ, XA-XZ, XK, XX, ZZ). Reject them so a nonsense code like
# "XX" cannot be saved as a country.
_RESERVED_PREFIXES = ("QM", "QN", "QO", "QP", "QQ", "QR", "QS", "QT", "QU", "QV", "QW", "QX", "QY", "QZ",
                      "XA", "XB", "XC", "XD", "XE", "XF", "XG", "XH", "XI", "XJ", "XK", "XL", "XM", "XN",
                      "XO", "XP", "XQ", "XR", "XS", "XT", "XU", "XV", "XW", "XX", "XY", "XZ")
_RESERVED_EXACT = {"AA", "ZZ"}


def currency_for_country(country: str) -> str:
    """India pays in INR; every other country pays in USD."""
    return "INR" if country.strip().upper() == "IN" else "USD"


def valid_country(raw: str) -> bool:
    if not raw or not _CODE_RE.match(raw.strip().upper()):
        return False
    code = raw.strip().upper()
    return code not in _RESERVED_EXACT and code not in _RESERVED_PREFIXES


def detect_country(cf_ipcountry: str | None, x_country: str | None) -> dict:
    """IP country detection. Cloudflare sends CF-IPCountry; without it
    we cannot know the country, so we say so honestly and suggest IN
    (the largest market) as the signup-form default."""
    if cf_ipcountry and valid_country(cf_ipcountry):
        return {"country": cf_ipcountry.strip().upper(), "source": "cloudflare-ip"}
    if x_country and valid_country(x_country):
        return {"country": x_country.strip().upper(), "source": "header"}
    return {"country": None, "source": "unknown", "default_suggestion": "IN"}


def _load() -> dict:
    if COUNTRIES_PATH.exists():
        try:
            with open(COUNTRIES_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {"users": {}}
    return {"users": {}}


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = COUNTRIES_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, COUNTRIES_PATH)


def _audit(event: str, email: str, detail: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    line = {"event": event, "email": email, "detail": detail, "at": int(time.time())}
    with open(AUDIT_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def get_country(email: str) -> dict | None:
    """Return the saved country record, or None when not set yet."""
    record = _load()["users"].get(email.strip().lower())
    if not record:
        return None
    return dict(record)


def set_country_once(email: str, country: str, source: str = "signup") -> dict:
    """Set the country the first (and only) time. Raises ValueError with
    the lock message when it is already saved."""
    email = email.strip().lower()
    country = country.strip().upper()
    if not valid_country(country):
        raise ValueError("Invalid country. Use a 2-letter country code, e.g. IN, US, GB.")
    store = _load()
    if email in store["users"]:
        raise ValueError(LOCKED_MESSAGE)
    record = {
        "country": country,
        "currency": currency_for_country(country),
        "set_at": int(time.time()),
        "source": source,
    }
    store["users"][email] = record
    _save(store)
    _audit("country_set", email, f"{country} ({record['currency']}) via {source}")
    return dict(record)


def admin_set_country(user_id: str, country: str) -> dict:
    """Admin override — the ONLY way to change a saved country.
    Audit-logged with the old and new values."""
    email = user_id.strip().lower()
    country = country.strip().upper()
    if not valid_country(country):
        raise ValueError("Invalid country. Use a 2-letter country code, e.g. IN, US, GB.")
    store = _load()
    old = store["users"].get(email, {}).get("country")
    record = {
        "country": country,
        "currency": currency_for_country(country),
        "set_at": int(time.time()),
        "source": "admin",
    }
    store["users"][email] = record
    _save(store)
    _audit("country_changed_by_admin", email, f"{old or 'unset'} -> {country} ({record['currency']})")
    return dict(record)


def audit_tail(limit: int = 20) -> list[dict]:
    if not AUDIT_PATH.exists():
        return []
    lines = AUDIT_PATH.read_text(encoding="utf-8").strip().splitlines()
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out
