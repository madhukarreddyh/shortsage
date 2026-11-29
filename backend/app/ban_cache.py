"""Ban cache + session revoke (Durable System build, worker W6,
2026-11-27).

A small TTL cache in front of the ban store, plus the Supabase
session revoke that runs when a ban is created.

READ MODEL
----------
Primary read: the Supabase ``bans`` + ``suspensions`` tables in the
TEST project, over PostgREST (REST over HTTPS only — direct Postgres
port 5432 is blocked from this VM). Active ban = a ``bans`` row with
``status='active'`` for the email; active suspension = a
``suspensions`` row with ``status='pending_review'`` for the email.

Legacy mirror read: the staging copy's admin ban endpoint still
writes ``backend/data/user_bans.json`` (the Part 6 store owned by
``user_bans.py`` — the anti-cheat redesign owns migrating that write
path, this module does NOT redesign it). The local file is therefore
also consulted on every read, so a ban written through either path
is enforced. It is a second source, not just a fallback.

FAIL-OPEN vs FAIL-CLOSED (deliberate, different per path):
- Normal (cached) reads FAIL OPEN, exactly like the old JSON store
  did: when Supabase is unreachable the local file is the only
  source, and a Supabase-only ban cannot be seen until the store is
  reachable again. A store outage must never 500 every page load.
  The outage is logged loudly on every failed read.
- Sensitive actions (render start, publish create/schedule/retry,
  payment order creation, checkout verify, API key creation) FAIL
  CLOSED when the store is configured but unreachable: the direct
  check raises a 502 with a clear "ban status could not be verified"
  message instead of silently letting the action through. When the
  store is NOT configured at all (no Supabase keys — local dev), the
  local file is the only store and sensitive checks use it; that is
  the honest local-dev mode, not an outage.

CACHE
-----
In-memory only (process-local dict, thread-locked): one entry per
email, ``(ban_or_None, expires_at_monotonic)``. TTL 15-30 seconds,
admin-configurable via the ``ban_cache_ttl_seconds`` setting stored
in ``admin_settings.json`` under ``"anticheat"`` (default 30;
out-of-range / malformed / missing values fall back to 30, never a
crash). ``clear(email)`` drops one entry, ``clear()`` drops all; it
is called on EVERY ban and unban path (see ``user_bans.ban_user`` /
``unban_user`` and the admin endpoints in ``main.py``) so an unban
restores access immediately instead of after the TTL.

SESSION REVOKE
--------------
On ban, ``revoke_sessions(email)`` looks the user up by email via
the Supabase Admin API (``GET /auth/v1/admin/users``, service_role
key — the same list-and-match pattern ``supabase_auth`` already
uses) and sets a GoTrue-level ban on the account (``PUT
/auth/v1/admin/users/{id}`` ``{"ban_duration": "720h"}``, service_role
key). That is the session revoke that actually works with the
service key alone, verified live against the TEST project
2026-11-27: after the PUT, the user's refresh token is rejected
(``400 user_banned``) AND the old access token is rejected by
``GET /auth/v1/user`` (403) — GoTrue checks the ban on every call,
so the sessions are dead immediately, not just at expiry. The two
obvious alternatives were probed the same day and do NOT work here:
``DELETE /auth/v1/admin/users/{id}/sessions`` answers 404 (the
route does not exist on this GoTrue), and ``POST /auth/v1/logout``
with scope global needs the USER's own access token, which the
server does not hold at ban time (it works — 204, then refresh
400 + GET /user 403 — but only with that token in hand).

Horizon note: the GoTrue ban lasts 720h (30 days, the documented
example value); the app-level ban is indefinite and remains the
enforcement — every authenticated app call re-runs the ban gate
per request, so a lapsed GoTrue ban never re-opens the app. On
unban, ``clear_go_true_ban`` lifts it (``{"ban_duration": "none"}``)
so a restored account can sign in again. If the revoke call fails,
it is logged and an audit row is written, but the ban still
applies — ban enforcement never depends on the revoke succeeding.

Keys are read from the environment at runtime only and are never
logged. The httpx client pattern (``trust_env=False`` + explicit
proxy) is copied from ``security_store.py``: bare ``httpx.Client()``
crashes on this VM's NO_PROXY list.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

from fastapi import HTTPException

logger = logging.getLogger(__name__)

# --- TTL setting -----------------------------------------------------------
# Stored in admin_settings.json under "anticheat" (same shared file /
# env override the other settings modules use). Read per call so an
# admin change takes effect without a restart.
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_DATA_DIR")
_DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else _DATA_DIR / "admin_settings.json"
)
SETTINGS_SECTION = "anticheat"
SETTING_KEY = "ban_cache_ttl_seconds"
DEFAULT_TTL_SECONDS = 30
MIN_TTL_SECONDS = 15
MAX_TTL_SECONDS = 30

# GoTrue-level ban set on the Supabase user when an app ban is
# created (the session revoke — see revoke_sessions). 720h = 30
# days, the documented example value; the app-level ban is
# indefinite and remains the enforcement.
GOTRUE_BAN_DURATION = "720h"

# --- cache -----------------------------------------------------------------
_CACHE: dict[str, tuple[dict | None, float]] = {}
_CACHE_LOCK = threading.Lock()

# Last Supabase read outcome, for the sensitive fail-closed rule and
# for tests/diagnostics: True = reachable on the last direct read,
# False = configured but unreachable, None = never attempted / not
# configured. Never a secret, safe to expose in diagnostics.
_last_store_ok: bool | None = None
_last_store_error: str | None = None


def _normalise_email(email: str | None) -> str:
    return (email or "").strip().lower()


# --- TTL setting -----------------------------------------------------------

def get_ban_cache_ttl() -> int:
    """The cache TTL in seconds (15-30, default 30). A missing,
    malformed or out-of-range stored value falls back to 30, never
    a crash — the setting is advisory, enforcement must not depend
    on it being well-formed."""
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        value = int((data or {}).get(SETTINGS_SECTION, {}).get(SETTING_KEY, DEFAULT_TTL_SECONDS))
    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError, ValueError, AttributeError):
        return DEFAULT_TTL_SECONDS
    if MIN_TTL_SECONDS <= value <= MAX_TTL_SECONDS:
        return value
    return DEFAULT_TTL_SECONDS


def set_ban_cache_ttl(value: int) -> int:
    """Admin-only: persist a new TTL (15-30). Raises ValueError for
    anything outside that range — the endpoint turns it into a 422."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"{SETTING_KEY} must be a whole number between "
            f"{MIN_TTL_SECONDS} and {MAX_TTL_SECONDS}."
        ) from None
    if not MIN_TTL_SECONDS <= value <= MAX_TTL_SECONDS:
        raise ValueError(
            f"{SETTING_KEY} must be between "
            f"{MIN_TTL_SECONDS} and {MAX_TTL_SECONDS}."
        )
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    section = data.get(SETTINGS_SECTION)
    if not isinstance(section, dict):
        section = {}
    section[SETTING_KEY] = value
    data[SETTINGS_SECTION] = section
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)
    return value


# --- Supabase store reader -------------------------------------------------

def _supabase_url() -> str | None:
    return (os.environ.get("SHORTSAGE_BAN_CACHE_SUPABASE_URL")
            or os.environ.get("SUPABASE_URL") or "").strip() or None


def _service_key() -> str | None:
    return (os.environ.get("SHORTSAGE_BAN_CACHE_SUPABASE_SERVICE_KEY")
            or os.environ.get("SUPABASE_SERVICE_KEY") or "").strip() or None


def store_configured() -> bool:
    """True when a Supabase URL + service key are present."""
    return bool(_supabase_url() and _service_key())


def last_store_status() -> dict:
    """Diagnostics for the last direct store read: whether Supabase
    was reachable and the last error (short, no secrets)."""
    return {"configured": store_configured(), "reachable": _last_store_ok,
            "error": _last_store_error}


class BanStoreUnavailable(Exception):
    """The Supabase ban store is configured but could not be reached
    (or answered non-200). Callers decide fail-open vs fail-closed."""


def _proxy() -> str | None:
    return os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None


def _rest_client():
    """httpx client for PostgREST — same proxy-safe pattern as
    security_store.py / supabase_auth._client (trust_env=False:
    httpx crashes parsing this VM's NO_PROXY list)."""
    import httpx

    url = _supabase_url()
    key = _service_key()
    if not url or not key:
        raise BanStoreUnavailable("ban store is not configured (no Supabase URL/key)")
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(
        base_url=url.rstrip("/") + "/rest/v1",
        headers={
            "apikey": key,
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        timeout=15.0,
        trust_env=False,
        proxy=_proxy(),
        verify=verify,
    )


def _rest_select(table: str, params: dict) -> list[dict]:
    """One PostgREST select. Returns rows, or raises
    BanStoreUnavailable on any transport / non-200 failure."""
    try:
        with _rest_client() as client:
            resp = client.get("/" + table, params=params)
    except BanStoreUnavailable:
        raise
    except Exception as e:  # noqa: BLE001 - any transport failure is "unreachable"
        raise BanStoreUnavailable(f"{table} read failed: {type(e).__name__}") from e
    if resp.status_code != 200:
        raise BanStoreUnavailable(
            f"{table} read -> HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        rows = resp.json()
    except Exception as e:  # noqa: BLE001
        raise BanStoreUnavailable(f"{table} read returned unreadable JSON") from e
    return rows if isinstance(rows, list) else []


def _rest_insert(table: str, row: dict) -> dict | None:
    """One PostgREST insert. Returns the inserted row or None on any
    failure (logged, never raised — mirror writes are best-effort)."""
    try:
        with _rest_client() as client:
            resp = client.post("/" + table, json=row)
    except Exception as e:  # noqa: BLE001
        logger.warning("ban cache: insert %s failed: %s", table, type(e).__name__)
        return None
    if resp.status_code not in (200, 201):
        logger.warning("ban cache: insert %s -> %s: %s", table, resp.status_code, resp.text[:200])
        return None
    try:
        rows = resp.json()
    except Exception:  # noqa: BLE001
        return None
    return rows[0] if isinstance(rows, list) and rows else None


def _rest_update(table: str, params: dict, patch: dict) -> bool:
    """One PostgREST update by filter. True on HTTP success."""
    try:
        with _rest_client() as client:
            resp = client.patch("/" + table, params=params, json=patch)
    except Exception as e:  # noqa: BLE001
        logger.warning("ban cache: update %s failed: %s", table, type(e).__name__)
        return False
    if resp.status_code not in (200, 204):
        logger.warning("ban cache: update %s -> %s: %s", table, resp.status_code, resp.text[:200])
        return False
    return True


def _audit(action: str, actor: str, target: str | None, detail: str) -> None:
    """One row in security_audit_log (best-effort, never raises).
    Never logs keys or tokens — only emails, actions and short
    details."""
    if not store_configured():
        return
    _rest_insert("security_audit_log", {
        "actor": (actor or "")[:200] or None,
        "action": str(action)[:100],
        "target": (target or "")[:200] or None,
        "detail": str(detail or "")[:1000],
        "admin_email": (actor or "")[:200] or None,
    })


# --- direct (uncached) read ------------------------------------------------

def read_ban_direct(email: str | None) -> tuple[dict | None, bool]:
    """The ban/suspension status for one email, straight from the
    stores — no cache. Returns ``(ban_or_None, supabase_ok)`` where
    ``ban_or_None`` is ``{"kind": "ban"|"suspension", "reason": str}``
    or None, and ``supabase_ok`` is False when the store is
    configured but unreachable (the local file was then the only
    source — the fail-open read). When the store is not configured
    at all, ``supabase_ok`` is True: the local file IS the store in
    that mode, so there is nothing unreachable to report.

    Order: Supabase bans, then Supabase suspensions, then the local
    user_bans.json mirror. A ban beats a suspension when both exist.
    Never raises for a bad email (None = not banned)."""
    global _last_store_ok, _last_store_error
    email = _normalise_email(email)
    if not email:
        return None, True
    supabase_ok = True
    if store_configured():
        try:
            bans = _rest_select("bans", {
                "select": "id,email,reason,status",
                "email": f"eq.{email}", "status": "eq.active", "limit": "1"})
            if bans:
                _last_store_ok, _last_store_error = True, None
                return {"kind": "ban",
                        "reason": str((bans[0] or {}).get("reason") or "")}, True
            susp = _rest_select("suspensions", {
                "select": "id,email,reason,status",
                "email": f"eq.{email}", "status": "eq.pending_review", "limit": "1"})
            if susp:
                _last_store_ok, _last_store_error = True, None
                return {"kind": "suspension",
                        "reason": str((susp[0] or {}).get("reason") or "")}, True
            _last_store_ok, _last_store_error = True, None
        except BanStoreUnavailable as e:
            supabase_ok = False
            _last_store_ok, _last_store_error = False, str(e)[:200]
            logger.warning("ban cache: Supabase ban store unreachable for %s — "
                           "falling back to the local ban file (fail-open read)", email)
    # Legacy mirror: the staging admin ban still writes user_bans.json.
    try:
        from . import user_bans as user_bans_mod
        entry = user_bans_mod.get_ban(email)
    except Exception:  # noqa: BLE001 - a broken local file is "no ban", never a 500
        entry = None
    if entry is not None:
        return {"kind": "ban", "reason": str(entry.get("reason") or "")}, supabase_ok
    return None, supabase_ok


# --- cached read -----------------------------------------------------------

def get_ban(email: str | None) -> dict | None:
    """The cached ban/suspension status (normal paths). Fail-open:
    a store outage leaves the last cached value in place until its
    TTL, then the local file decides — never a 500."""
    email = _normalise_email(email)
    if not email:
        return None
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _CACHE.get(email)
        if entry is not None and entry[1] > now:
            return entry[0]
    ban, _ok = read_ban_direct(email)
    with _CACHE_LOCK:
        _CACHE[email] = (ban, time.monotonic() + get_ban_cache_ttl())
    return ban


def clear(email: str | None = None) -> None:
    """Drop cache entries — call immediately on EVERY ban and unban
    so the change takes effect at once instead of after the TTL.
    ``clear(email)`` drops one account; ``clear()`` drops all."""
    with _CACHE_LOCK:
        if email is None:
            _CACHE.clear()
        else:
            _CACHE.pop(_normalise_email(email), None)


def cache_snapshot() -> dict:
    """Diagnostics only: cached emails (no reasons) + TTL."""
    now = time.monotonic()
    with _CACHE_LOCK:
        return {"ttl_seconds": get_ban_cache_ttl(),
                "entries": {e: {"banned": v[0] is not None,
                                "expires_in_s": round(v[1] - now, 1)}
                            for e, v in _CACHE.items()}}


# --- enforcement helpers ---------------------------------------------------

def _message_for(ban: dict) -> str:
    """The exact user-facing wording for a ban/suspension. The
    banned wording is the one user_bans.banned_message() already
    returns (unchanged); the suspended wording mirrors the
    anti-cheat redesign's suspended message — the staging copy had
    no suspended message of its own."""
    from . import user_bans as user_bans_mod
    if (ban or {}).get("kind") == "suspension":
        return user_bans_mod.suspended_message()
    return user_bans_mod.banned_message(str((ban or {}).get("reason") or ""))


def enforce_not_banned(email: str | None) -> None:
    """Cached ban gate (normal paths): 403 with the fixed message
    when the cached status says banned/suspended."""
    ban = get_ban(email)
    if ban is not None:
        raise HTTPException(status_code=403, detail=_message_for(ban))


def enforce_not_banned_direct(email: str | None) -> None:
    """Direct ban gate (SENSITIVE actions only): always reads the
    stores, never the cache. 403 when banned/suspended. When the
    Supabase store is configured but unreachable the action is
    REFUSED with a clear 502 (fail-closed) — a sensitive action must
    never silently proceed on an unverified ban status. When the
    store is not configured, the local file is the store and the
    check proceeds on it."""
    ban, supabase_ok = read_ban_direct(email)
    if ban is not None:
        raise HTTPException(status_code=403, detail=_message_for(ban))
    if not supabase_ok:
        raise HTTPException(
            status_code=502,
            detail="Ban status could not be verified — the ban store is "
                   "unreachable. Try again in a moment; the action was not performed.",
        )


# --- Supabase mirror writes (best-effort) ----------------------------------
# The staging admin ban still writes user_bans.json; mirroring the
# same ban into the Supabase bans table keeps the primary store in
# sync until the anti-cheat redesign migrates the write path. A
# mirror failure never fails the ban itself.

def record_ban_supabase(email: str, reason: str, banned_by: str) -> dict | None:
    """Insert/refresh an active bans row for the email. Returns the
    row or None (not configured / unreachable / insert failed)."""
    email = _normalise_email(email)
    if not email or not store_configured():
        return None
    try:
        existing = _rest_select("bans", {
            "select": "id,email,reason,status",
            "email": f"eq.{email}", "status": "eq.active", "limit": "1"})
    except BanStoreUnavailable:
        return None
    if existing:
        return existing[0]
    return _rest_insert("bans", {
        "email": email, "reason": (reason or "").strip(),
        "banned_by": (banned_by or "admin")[:200], "status": "active"})


def lift_ban_supabase(email: str, lifted_by: str) -> int:
    """Mark every active bans row + pending suspension for the email
    lifted. Returns how many bans were lifted (0 when none / the
    store is not configured or unreachable)."""
    from datetime import datetime, timezone
    email = _normalise_email(email)
    if not email or not store_configured():
        return 0
    lifted = 0
    try:
        rows = _rest_select("bans", {
            "select": "id", "email": f"eq.{email}",
            "status": "eq.active", "limit": "10"})
    except BanStoreUnavailable:
        return 0
    now = datetime.now(timezone.utc).isoformat()
    for row in rows:
        if _rest_update("bans", {"id": f"eq.{int(row['id'])}"},
                        {"status": "lifted", "lifted_at": now,
                         "lifted_by": (lifted_by or "admin")[:200]}):
            lifted += 1
    try:
        susp = _rest_select("suspensions", {
            "select": "id", "email": f"eq.{email}", "limit": "10"})
    except BanStoreUnavailable:
        return lifted
    for row in susp:
        _rest_update("suspensions", {"id": f"eq.{int(row['id'])}"},
                     {"status": "lifted", "decided_at": now,
                      "decided_by": (lifted_by or "admin")[:200]})
    return lifted


# --- session revoke ----------------------------------------------------------

def _find_user_id(email: str) -> str | None:
    """The Supabase auth user id for an email, via the Admin API
    list-and-match pattern supabase_auth already uses. None when the
    user does not exist or the Admin API cannot answer (never raises
    the key; the service key is never logged)."""
    try:
        from . import supabase_auth as supabase_auth_mod
        users = supabase_auth_mod.admin_list_all_users()
    except Exception:  # noqa: BLE001 - lookup failure is "no user found"
        logger.warning("ban cache: user lookup failed for ban revoke (email redacted to domain)")
        return None
    email = _normalise_email(email)
    for user in users or []:
        if isinstance(user, dict) and (user.get("email") or "").strip().lower() == email:
            return user.get("id")
    return None


def revoke_sessions(email: str, admin_email: str | None = None) -> dict:
    """Revoke ALL Supabase sessions for a banned user by setting a
    GoTrue-level ban: ``PUT /auth/v1/admin/users/{id}``
    ``{"ban_duration": "720h"}`` (service_role key). Verified live
    against the TEST project (2026-11-27): after the PUT, the old
    refresh token is rejected (400 user_banned) and the old access
    token is rejected by GET /auth/v1/user (403) — the sessions are
    dead immediately. Returns ``{"revoked": bool, "user_id":
    str|None, "error": str|None, "method": "gotrue_ban_duration"}``.
    On failure the error is logged + an audit row is written, but
    the caller must still apply the ban — revocation never gates
    enforcement. Never raises.

    Why not the other two candidates: ``DELETE
    /auth/v1/admin/users/{id}/sessions`` answers 404 on this GoTrue
    (route does not exist), and ``POST /auth/v1/logout`` scope
    global needs the user's own access token, which the server does
    not hold at ban time."""
    import httpx

    email = _normalise_email(email)
    actor = (admin_email or "admin").strip() or "admin"
    if not store_configured():
        detail = "session revoke skipped: Supabase auth is not configured"
        logger.warning("ban cache: %s", detail)
        _audit("session_revoke_skipped", actor, email, detail)
        return {"revoked": False, "user_id": None, "error": detail,
                "method": "gotrue_ban_duration"}
    user_id = _find_user_id(email)
    if not user_id:
        detail = "session revoke skipped: no Supabase user found for the banned email"
        logger.warning("ban cache: %s", detail)
        _audit("session_revoke_skipped", actor, email, detail)
        return {"revoked": False, "user_id": None, "error": detail,
                "method": "gotrue_ban_duration"}
    url = _supabase_url()
    key = _service_key()
    verify = os.getenv("SSL_CERT_FILE") or True
    error: str | None = None
    try:
        with httpx.Client(timeout=15.0, trust_env=False, proxy=_proxy(), verify=verify) as client:
            resp = client.put(
                f"{url.rstrip()}/auth/v1/admin/users/{user_id}",
                json={"ban_duration": GOTRUE_BAN_DURATION},
                headers={"apikey": key, "Authorization": "Bearer " + key,
                         "Content-Type": "application/json"},
            )
    except Exception as e:  # noqa: BLE001 - transport failure is a revoke failure, not a crash
        error = f"session revoke request failed: {type(e).__name__}"
    else:
        if resp.status_code not in (200, 204):
            error = (f"session revoke -> HTTP {resp.status_code}: "
                     f"{resp.text[:200]}")
    if error:
        logger.warning("ban cache: %s (user %s)", error, user_id)
        _audit("session_revoke_failed", actor, email,
               f"{error}. Ban still applies; sessions were NOT revoked.")
        return {"revoked": False, "user_id": user_id, "error": error,
                "method": "gotrue_ban_duration"}
    logger.info("ban cache: sessions revoked for banned user %s (GoTrue ban_duration=%s)",
                user_id, GOTRUE_BAN_DURATION)
    _audit("sessions_revoked", actor, email,
           f"All Supabase sessions revoked on ban (GoTrue ban_duration={GOTRUE_BAN_DURATION}).")
    return {"revoked": True, "user_id": user_id, "error": None,
            "method": "gotrue_ban_duration"}


def clear_go_true_ban(email: str, admin_email: str | None = None) -> dict:
    """Lift the GoTrue-level ban set by revoke_sessions (``PUT
    /auth/v1/admin/users/{id}`` ``{"ban_duration": "none"}``) so a
    restored account can sign in again. Best-effort, never raises;
    call it from the unban path. Returns ``{"cleared": bool,
    "user_id": str|None, "error": str|None}``."""
    import httpx

    email = _normalise_email(email)
    actor = (admin_email or "admin").strip() or "admin"
    if not store_configured():
        return {"cleared": False, "user_id": None,
                "error": "Supabase auth is not configured"}
    user_id = _find_user_id(email)
    if not user_id:
        return {"cleared": False, "user_id": None,
                "error": "no Supabase user found for the email"}
    url = _supabase_url()
    key = _service_key()
    verify = os.getenv("SSL_CERT_FILE") or True
    try:
        with httpx.Client(timeout=15.0, trust_env=False, proxy=_proxy(), verify=verify) as client:
            resp = client.put(
                f"{url.rstrip()}/auth/v1/admin/users/{user_id}",
                json={"ban_duration": "none"},
                headers={"apikey": key, "Authorization": "Bearer " + key,
                         "Content-Type": "application/json"},
            )
    except Exception as e:  # noqa: BLE001
        error = f"clear GoTrue ban request failed: {type(e).__name__}"
        logger.warning("ban cache: %s (user %s)", error, user_id)
        return {"cleared": False, "user_id": user_id, "error": error}
    if resp.status_code not in (200, 204):
        error = f"clear GoTrue ban -> HTTP {resp.status_code}: {resp.text[:200]}"
        logger.warning("ban cache: %s (user %s)", error, user_id)
        _audit("session_revoke_clear_failed", actor, email, error)
        return {"cleared": False, "user_id": user_id, "error": error}
    logger.info("ban cache: GoTrue ban cleared for unbanned user %s", user_id)
    _audit("gotrue_ban_cleared", actor, email,
           "GoTrue ban_duration cleared on unban; account can sign in again.")
    return {"cleared": True, "user_id": user_id, "error": None}
