"""Country lock for ShortSage.

Rules (user decision 2026-11-21):
- A user's country is set ONCE at signup — from the IP country
  (Cloudflare ``CF-IPCountry`` header) or from the country the user
  picks on the signup form (default suggestion comes from the IP).
- Once saved, the user CANNOT change it. ``PATCH /api/user/country``
  always returns 403: "Country is locked after signup. Contact support
  to change it." This stops price switching (India = INR, others = USD).
- ONLY an admin can change it: ``POST /api/admin/users/{id}/country``
  (signed-in admin session cookie). Every admin change is audit-logged.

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

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_COUNTRY_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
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


# --- Server-side IP geolocation (visitor currency) -------------------------
# The known geo gap: /api/geo/country returned "unknown" whenever the
# request did not carry a Cloudflare CF-IPCountry header, so every
# signed-out foreign visitor saw INR by default — which the strict
# currency rule forbids (never show Indian prices to foreign users).
# Fix: look the client IP up with a public geolocation service and
# cache the result for 24h (one lookup per IP per day). Primary is
# ipwho.is (free, no key, HTTPS); fallback is ip-api.com (free tier,
# HTTP only). Private / loopback IPs (local dev, tests) are never
# looked up — they return None and the caller falls back to INR.
# Limits, stated honestly: a VPN / proxy IP resolves to the VPN's
# country, not the user's; a lookup failure (no network, provider
# down, timeout) returns None and the caller falls back to INR
# with the "Change region" link. The lookup never decides the
# BILLING currency — that is always the country locked at signup
# (currency_for_user in payments.py); it only decides what a
# signed-out visitor SEES.
GEO_CACHE_PATH = DATA_DIR / "geo_cache.json"
GEO_CACHE_TTL_SECONDS = 24 * 60 * 60
_GEO_TIMEOUT_SECONDS = 3.0


def _is_private_ip(ip: str) -> bool:
    ip = (ip or "").strip()
    if not ip or ip in ("127.0.0.1", "::1", "localhost"):
        return True
    if ip.startswith(("10.", "192.168.", "172.16.", "172.17.", "172.18.", "172.19.",
                      "172.20.", "172.21.", "172.22.", "172.23.", "172.24.", "172.25.",
                      "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31.")):
        return True
    if ip.startswith(("fe80:", "fc00:", "fd00:")):
        return True
    return False


def _geo_cache_load() -> dict:
    try:
        if GEO_CACHE_PATH.exists():
            with open(GEO_CACHE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def _geo_cache_save(cache: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = GEO_CACHE_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, GEO_CACHE_PATH)
    except OSError:
        pass


def detect_country_from_ip(ip: str | None) -> dict:
    """Country for a client IP via server-side geolocation, cached
    24h. Returns {"country": "IN"|..., "source": "ipwho.is"|"ip-api.com"}
    or {"country": None, "source": "unknown"} on any failure. Never
    raises — a lookup failure is a fallback, not an error."""
    ip = (ip or "").strip()
    if not ip or _is_private_ip(ip):
        return {"country": None, "source": "unknown"}
    cache = _geo_cache_load()
    entry = cache.get(ip)
    if isinstance(entry, dict) and entry.get("country") and valid_country(entry["country"]):
        if int(time.time()) - int(entry.get("at") or 0) < GEO_CACHE_TTL_SECONDS:
            return {"country": entry["country"], "source": entry.get("source") or "ip-cache"}
    country: str | None = None
    source: str | None = None
    # urllib (stdlib) — NOT httpx: this VM's proxy env vars include
    # bracketed IPv6 entries in NO_PROXY that httpx 0.28.1 mis-parses
    # (ValueError on the port), while urllib handles the same proxy
    # fine. Verified 2026-11-23: urllib reaches ipwho.is via the
    # egress proxy; httpx does not.
    import json as _json
    import urllib.request as _urlopen_mod

    def _get_json(url: str) -> dict | None:
        try:
            req = _urlopen_mod.Request(url, headers={"User-Agent": "ShortSage/1.0"})
            with _urlopen_mod.urlopen(req, timeout=_GEO_TIMEOUT_SECONDS) as resp:
                return _json.load(resp)
        except Exception:
            return None

    data = _get_json(f"https://ipwho.is/{ip}")
    if data and data.get("success") is not False and valid_country(str(data.get("country_code") or "")):
        country, source = str(data["country_code"]).upper(), "ipwho.is"
    if country is None:
        data = _get_json(f"http://ip-api.com/json/{ip}?fields=status,countryCode")
        if data and data.get("status") == "success" and valid_country(str(data.get("countryCode") or "")):
            country, source = str(data["countryCode"]).upper(), "ip-api.com"
    if country is None:
        return {"country": None, "source": "unknown"}
    cache[ip] = {"country": country, "source": source, "at": int(time.time())}
    # Prune stale entries so the cache file does not grow forever.
    now = int(time.time())
    cache = {k: v for k, v in cache.items()
             if isinstance(v, dict) and now - int(v.get("at") or 0) < GEO_CACHE_TTL_SECONDS}
    cache[ip] = {"country": country, "source": source, "at": now}
    _geo_cache_save(cache)
    return {"country": country, "source": source}


def detect_country(cf_ipcountry: str | None, x_country: str | None, client_ip: str | None = None) -> dict:
    """IP country detection. Precedence: Cloudflare CF-IPCountry >
    X-Country header > server-side IP geolocation > unknown (the
    caller falls back to INR and shows the "Change region" link)."""
    if cf_ipcountry and valid_country(cf_ipcountry):
        return {"country": cf_ipcountry.strip().upper(), "source": "cloudflare-ip"}
    if x_country and valid_country(x_country):
        return {"country": x_country.strip().upper(), "source": "header"}
    if client_ip:
        geo = detect_country_from_ip(client_ip)
        if geo.get("country"):
            return geo
    return {"country": None, "source": "unknown", "default_suggestion": "IN"}


def resolve_currency(email: str | None = None, country_param: str | None = None,
                     cf_ipcountry: str | None = None, x_country: str | None = None,
                     client_ip: str | None = None) -> dict:
    """The currency a caller SEES. Precedence: the country locked at
    signup for a signed-in user > an explicit `country` choice (the
    visitor's "Change region" link) > IP geolocation (Cloudflare,
    header, then server-side lookup) > INR default. Returns
    {"currency": "INR"|"USD", "country": "IN"|..., "source": ...}.
    This is a DISPLAY decision only — the billing currency at
    checkout is resolved separately from the locked country."""
    if email:
        record = get_country(email)
        if record and record.get("country"):
            country = str(record["country"]).upper()
            return {"currency": currency_for_country(country), "country": country, "source": "locked-country"}
    if country_param and valid_country(country_param):
        country = country_param.strip().upper()
        return {"currency": currency_for_country(country), "country": country, "source": "region-choice"}
    geo = detect_country(cf_ipcountry, x_country, client_ip)
    if geo.get("country"):
        country = str(geo["country"]).upper()
        return {"currency": currency_for_country(country), "country": country, "source": geo.get("source") or "geo"}
    return {"currency": "INR", "country": "IN", "source": "default-inr"}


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
