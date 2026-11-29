"""ShortSage — real Supabase Auth wiring.

Calls the Supabase Auth REST API (GoTrue) with httpx. No Supabase SDK
dependency: the REST surface used here is small and stable.

  POST {SUPABASE_URL}/auth/v1/signup            (anon key)
  POST {SUPABASE_URL}/auth/v1/token?grant_type=password   (anon key)
  POST {SUPABASE_URL}/auth/v1/token?grant_type=id_token   (anon key, Google)
  GET  {SUPABASE_URL}/auth/v1/user              (user's Bearer token)
  DELETE {SUPABASE_URL}/auth/v1/admin/users/{id} (service key, tests only)

Rules:
- Tokens and keys are NEVER logged and NEVER appear in any error message
  returned to the client. Errors are reduced to a status + a short,
  Supabase-supplied message (with any embedded secret stripped).
- JWTs are verified by asking Supabase itself: GET /auth/v1/user with the
  user's Bearer token. We do not verify signatures locally.
- The service key is used ONLY for admin operations (test cleanup).
  It never leaves the server and is never sent to the browser.
- Google sign-in needs the Google provider ENABLED in the Supabase
  dashboard with OAuth credentials. It is DISABLED on this project, so
  the Google call honestly returns Supabase's "provider is not enabled"
  error until that is fixed in the dashboard — it is never faked.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("shortsage.supabase_auth")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "")
SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")

_TIMEOUT = httpx.Timeout(15.0)

def _proxy() -> str | None:
    """Egress proxy from the environment (credentials stay in the env,
    never in code or logs). Direct egress does not work from this VM."""
    return os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None


def _client() -> httpx.Client:
    # trust_env=False: httpx crashes parsing this VM's NO_PROXY list
    # (bracketed IPv6 entries like [::1]) when it builds its proxy
    # patterns. The proxy is passed explicitly instead.
    # verify: httpx ignores the SSL_CERT_FILE env var and uses certifi's
    # bundle, but the egress proxy MITMs TLS with its own CA, whose
    # bundle is at SSL_CERT_FILE. Pass it explicitly — verification
    # stays ON, it just trusts the egress CA as well. Never verify=False.
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=_TIMEOUT, trust_env=False, proxy=_proxy(), verify=verify)




class SupabaseAuthError(Exception):
    """An error from Supabase Auth. `status` is the HTTP status to
    return to the client; `detail` is safe to show (no secrets).
    `error_code` is GoTrue's machine-readable code when present
    (e.g. "user_banned") — callers use it to tell a banned user
    apart from a wrong password, since BOTH come back as HTTP 400
    on the password-grant endpoint."""

    def __init__(self, status: int, detail: str, error_code: str | None = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.error_code = error_code


def configured() -> bool:
    return bool(SUPABASE_URL and ANON_KEY)


def service_configured() -> bool:
    return bool(configured() and SERVICE_KEY)


def _anon_headers() -> dict[str, str]:
    return {"apikey": ANON_KEY, "Authorization": f"Bearer {ANON_KEY}",
            "Content-Type": "application/json"}


def _service_headers() -> dict[str, str]:
    return {"apikey": SERVICE_KEY, "Authorization": f"Bearer {SERVICE_KEY}",
            "Content-Type": "application/json"}


def _error_detail(resp: httpx.Response) -> str:
    """Extract a safe, short message from a Supabase error body.
    Supabase returns {"msg": ...} or {"error": ..., "error_description": ...}.
    Anything unrecognised becomes a generic message — never the raw body,
    which could contain request echoes."""
    try:
        body = resp.json()
    except Exception:
        return f"Supabase Auth request failed ({resp.status_code})."
    if isinstance(body, dict):
        for key in ("error_description", "msg", "message"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:300]
        error = body.get("error")
        if isinstance(error, str) and error.strip():
            return error.strip()[:300]
        code = body.get("error_code") or body.get("code")
        if isinstance(code, str) and code.strip():
            return code.strip()[:300]
    return f"Supabase Auth request failed ({resp.status_code})."


def _map_status(resp: httpx.Response) -> int:
    """Supabase Auth mostly returns 400 for bad credentials / bad input.
    Keep its status when it is a normal client error; anything else
    becomes a 502 (upstream failure), never a leak of internals."""
    if resp.status_code in (400, 401, 403, 404, 409, 422, 429):
        return resp.status_code
    return 502


def _public_user(user: dict | None) -> dict | None:
    """The only user fields the API ever returns: id, email, name,
    email_confirmed_at. No metadata, no tokens, no hashes."""
    if not isinstance(user, dict):
        return None
    meta = user.get("user_metadata") or {}
    return {
        "id": user.get("id"),
        "email": user.get("email"),
        "name": meta.get("name") or meta.get("full_name"),
        "email_confirmed_at": user.get("email_confirmed_at"),
    }


def _public_session(resp_json: dict) -> dict:
    """Session shape returned to the frontend: detail + user + tokens.
    The frontend stores the tokens and sends them as Bearer on later
    calls (see GET /api/user/me).
    Shape note: when a session IS issued, GoTrue returns
    {"access_token", ..., "user": {...}}. When email confirmation is
    required and NO session is issued, it returns the user object
    itself at the top level ({"id", "email", ...}) — handle both."""
    user_data = resp_json.get("user")
    if not isinstance(user_data, dict):
        user_data = resp_json if (resp_json.get("id") and resp_json.get("email")) else None
    user = _public_user(user_data)
    session = {
        "detail": "Signed in.",
        "user": user,
        "access_token": resp_json.get("access_token"),
        "refresh_token": resp_json.get("refresh_token"),
        "token_type": resp_json.get("token_type", "bearer"),
        "expires_in": resp_json.get("expires_in"),
    }
    if not session["access_token"]:
        # Email confirmation is on: Supabase created the user but issued
        # no session yet. Say so plainly — do not fake a login.
        session["detail"] = (
            "Account created. Check your email to confirm it, then sign in."
        )
    return session


def _post(path: str, payload: dict, headers: dict[str, str]) -> dict:
    if not configured():
        raise SupabaseAuthError(
            501, "Auth is not configured — set SUPABASE_URL and SUPABASE_ANON_KEY.")
    url = f"{SUPABASE_URL}{path}"
    try:
        with _client() as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.RequestError as exc:
        logger.warning("Supabase Auth request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    if resp.status_code >= 400:
        try:
            _code = (resp.json() or {}).get("error_code") or ""
        except Exception:  # noqa: BLE001 - unreadable body means no code
            _code = ""
        raise SupabaseAuthError(_map_status(resp), _error_detail(resp),
                                error_code=_code or None)
    try:
        return resp.json()
    except Exception as exc:
        raise SupabaseAuthError(502, "Auth service returned an unreadable response.") from exc


def sign_up(email: str, password: str, name: str | None = None, auto_confirm: bool = False) -> dict:
    """Create a Supabase Auth user. Returns the public session shape;
    when email confirmation is enabled there is no access token yet.
    auto_confirm=True sends "email_confirm": True in the signup
    payload — GoTrue accepts it on the public endpoint and creates a
    confirmed user (verified live 2026-11-24: token issued at once,
    email_confirmed_at set). Used when the app's email verification
    is OFF, so the app setting — not Supabase's project "Confirm
    email" setting — decides whether a session is issued."""
    payload: dict = {"email": email, "password": password}
    if name:
        payload["data"] = {"name": name}
    if auto_confirm:
        payload["email_confirm"] = True
    data = _post("/auth/v1/signup", payload, _anon_headers())
    session = _public_session(data)
    if session["user"]:
        session["detail"] = (
            "Account created. Check your email to confirm it, then sign in."
            if not session["access_token"]
            else "Account created. Welcome to ShortSage."
        )
    return session


def sign_up_auto_confirmed(email: str, password: str, name: str | None = None) -> dict:
    """Signup with the email auto-confirmed, whatever the Supabase
    project's own "Confirm email" setting says — the app's
    email_verification_enabled=OFF is authoritative, so the caller
    always gets an immediate session.

    Approach A: "email_confirm": True in the signup payload (GoTrue
    accepts it on the public endpoint — verified live 2026-11-24).
    Approach B (fallback): if GoTrue still issues no access token,
    confirm the user with the service key and sign in with the
    password to mint the session (verified live 2026-11-24: an
    unconfirmed user is refused 400 "Email not confirmed", and after
    confirm_user_email the same password signs in with a token).
    Raises SupabaseAuthError when no session can be issued — the
    caller must fail loudly, never show a "check your email" screen
    for an account that needs no verification."""
    session = sign_up(email, password, name=name, auto_confirm=True)
    if session.get("access_token"):
        return session
    user_id = (session.get("user") or {}).get("id")
    if not user_id:
        raise SupabaseAuthError(502, "Signup did not return a user.")
    if not service_configured():
        raise SupabaseAuthError(
            502, "Email verification is off but the auth service did not issue a session "
            "and the service key is not configured to confirm the account.")
    logger.warning(
        "Signup issued no session with email verification off; confirming via admin API")
    confirm_user_email(user_id)
    session = sign_in(email, password)
    if not session.get("access_token"):
        raise SupabaseAuthError(502, "Signup could not issue a session. Try signing in.")
    return session


def sign_in(email: str, password: str) -> dict:
    """Email + password login. Wrong password / unconfirmed email come
    back as Supabase's own 400 with its message."""
    data = _post(
        "/auth/v1/token?grant_type=password",
        {"email": email, "password": password},
        _anon_headers(),
    )
    return _public_session(data)


def refresh_session(refresh_token: str) -> dict:
    """Exchange a refresh token for a fresh session (new access +
    refresh tokens). Used by the frontend when an access token
    expires — the refresh token is the only credential that can mint
    a new access token, and it never leaves the user's browser except
    to Supabase, via this backend endpoint."""
    if not refresh_token:
        raise SupabaseAuthError(401, "Missing refresh token. Sign in again.")
    data = _post(
        "/auth/v1/token?grant_type=refresh_token",
        {"refresh_token": refresh_token},
        _anon_headers(),
    )
    session = _public_session(data)
    if not session["access_token"]:
        raise SupabaseAuthError(401, "Session expired. Sign in again.")
    return session


def sign_in_with_google_id_token(id_token: str) -> dict:
    """Google sign-in from a Google ID token (the browser obtains it via
    Google Sign-In). GoTrue exchanges it for a Supabase session.
    Requires the Google provider ENABLED in the Supabase dashboard —
    it is DISABLED on this project, so until then Supabase answers
    400 'Provider is not enabled' and we pass that on honestly."""
    data = _post(
        "/auth/v1/token?grant_type=id_token",
        {"provider": "google", "id_token": id_token},
        _anon_headers(),
    )
    return _public_session(data)


def get_user(access_token: str) -> dict:
    """Verify a user's Bearer token with Supabase and return the public
    user shape. Raises 401 when the token is missing, expired or fake."""
    if not configured():
        raise SupabaseAuthError(
            501, "Auth is not configured — set SUPABASE_URL and SUPABASE_ANON_KEY.")
    if not access_token:
        raise SupabaseAuthError(401, "Missing or invalid Authorization header.")
    headers = {"apikey": ANON_KEY, "Authorization": f"Bearer {access_token}"}
    try:
        with _client() as client:
            resp = client.get(f"{SUPABASE_URL}/auth/v1/user", headers=headers)
    except httpx.RequestError as exc:
        logger.warning("Supabase Auth request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    if resp.status_code == 403:
        # GoTrue 403 has TWO meanings: "user_banned" (the token is
        # authentic but the user is banned — the GoTrue-level ban
        # revoke_sessions sets) and "bad_jwt" (malformed/forged
        # token). Only user_banned preserves the 403 — _resolve_identity
        # turns it into the app's ban gate (403 + ban message) instead
        # of a misleading 401, and the allow-banned endpoints can still
        # resolve the identity from the JWT payload. A bad_jwt is a
        # 401 like any other invalid token (and must NEVER reach the
        # JWT-payload fallback — its payload is attacker-controlled).
        try:
            error_code = (resp.json() or {}).get("error_code") or ""
        except Exception:  # noqa: BLE001 - unreadable body means "not banned"
            error_code = ""
        if error_code == "user_banned":
            raise SupabaseAuthError(403, "This account is banned.")
        raise SupabaseAuthError(401, "Invalid or expired session. Sign in again.")
    if resp.status_code >= 400:
        raise SupabaseAuthError(401, "Invalid or expired session. Sign in again.")
    try:
        user = _public_user(resp.json())
    except Exception as exc:
        raise SupabaseAuthError(502, "Auth service returned an unreadable response.") from exc
    if not user or not user.get("id"):
        raise SupabaseAuthError(401, "Invalid or expired session. Sign in again.")
    return user


# --- Verified-token cache -------------------------------------------------
# A verified Bearer <redacted> is expensive: every get_user() call is a
# synchronous HTTP round-trip to Supabase (GET /auth/v1/user), typically
# 0.9–1.5 s from this VM. A page load fires a dozen authenticated API
# calls, so without a cache the user pays that cost on every request.
#
# SECURITY TRADEOFF (user-approved 2026-11-27): a SUCCESSFUL
# verification is cached for 60 s, keyed by SHA-256 of the token. A
# token revoked at Supabase inside that window is still accepted
# until its entry expires (at most 60 s). That is the tradeoff for
# making login fast. Only successful verifications are cached — a
# 401/502 is never cached, so a bad token fails again immediately on
# the next request. The cache holds token -> PUBLIC USER only (id,
# email, name); it never decides bans — _enforce_not_banned runs on
# every request regardless of the cache, so a ban issued mid-TTL
# takes effect at once.
#
# Raw tokens are NEVER stored or logged — only their SHA-256 hash is
# the key. Bounded (2000 entries); when full the whole cache is
# cleared (simple, safe: the next requests just re-verify). All
# access is under one lock. This is the single source of truth for
# the verification TTL: the rate-limits middleware uses this cache
# too, instead of keeping its own.
_TOKEN_CACHE_TTL_SECONDS = 60.0
_TOKEN_CACHE_MAX = 2000
_token_cache: dict[str, tuple[dict, float]] = {}
_token_cache_lock = threading.Lock()


def get_cached_user(access_token: str) -> dict | None:
    """The cached public user for this token, or None on a miss or an
    expired entry. Pure lookup: never touches the network, never
    raises. Returns a copy so callers cannot mutate the cached entry."""
    if not access_token:
        return None
    key = hashlib.sha256(access_token.encode("utf-8")).hexdigest()
    now = time.time()
    with _token_cache_lock:
        hit = _token_cache.get(key)
        if hit is None:
            return None
        if hit[1] <= now:
            del _token_cache[key]
            return None
        return dict(hit[0])


def get_user_cached(access_token: str) -> dict:
    """Like get_user(), but a successful verification is cached for
    _TOKEN_CACHE_TTL_SECONDS. Failures are NOT cached and raise
    exactly as get_user() does. Every identity resolver calls this,
    so one page load costs one Supabase round-trip per TTL window,
    not one per request."""
    cached = get_cached_user(access_token)
    if cached is not None:
        return cached
    user = get_user(access_token)  # raises on failure; never cached
    key = hashlib.sha256(access_token.encode("utf-8")).hexdigest()
    with _token_cache_lock:
        if len(_token_cache) >= _TOKEN_CACHE_MAX:
            _token_cache.clear()
        _token_cache[key] = (dict(user), time.time() + _TOKEN_CACHE_TTL_SECONDS)
    return user


def clear_token_cache() -> None:
    """Drop every cached verification. Used by tests (and by nothing
    in production code)."""
    with _token_cache_lock:
        _token_cache.clear()


def update_user_password(user_id: str, new_password: str) -> bool:
    """Admin password set (service key). Used by change-password after
    the old password has been verified by a sign-in, and by nothing
    else — the service key never leaves the server."""
    if not service_configured():
        raise SupabaseAuthError(501, "Service key is not configured.")
    try:
        with _client() as client:
            resp = client.put(
                f"{SUPABASE_URL}/auth/v1/admin/users/{user_id}",
                json={"password": new_password},
                headers=_service_headers(),
            )
    except httpx.RequestError as exc:
        logger.warning("Supabase Admin request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    if resp.status_code >= 400:
        raise SupabaseAuthError(_map_status(resp), _error_detail(resp))
    return True


def admin_create_user(email: str, password: str, name: str | None = None) -> dict:
    """Admin create (service key): creates a CONFIRMED user without
    sending any email — so it never trips Supabase's email rate limit.
    Used ONLY by tests. Returns the public user shape."""
    if not service_configured():
        raise SupabaseAuthError(501, "Service key is not configured.")
    payload: dict = {"email": email, "password": password, "email_confirm": True}
    if name:
        payload["user_metadata"] = {"name": name}
    try:
        with _client() as client:
            resp = client.post(
                f"{SUPABASE_URL}/auth/v1/admin/users",
                json=payload,
                headers=_service_headers(),
            )
    except httpx.RequestError as exc:
        logger.warning("Supabase Admin request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    if resp.status_code >= 400:
        raise SupabaseAuthError(_map_status(resp), _error_detail(resp))
    try:
        user = _public_user(resp.json())
    except Exception as exc:
        raise SupabaseAuthError(502, "Auth service returned an unreadable response.") from exc
    if not user or not user.get("id"):
        raise SupabaseAuthError(502, "Auth service returned an unreadable response.")
    return user


def admin_list_users(per_page: int = 100) -> list[dict]:
    """Admin list (service key). Test cleanup only: finds leftover
    test accounts so they can be deleted."""
    if not service_configured():
        raise SupabaseAuthError(501, "Service key is not configured.")
    try:
        with _client() as client:
            resp = client.get(
                f"{SUPABASE_URL}/auth/v1/admin/users",
                params={"page": 1, "per_page": per_page},
                headers=_service_headers(),
            )
    except httpx.RequestError as exc:
        logger.warning("Supabase Admin request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    if resp.status_code >= 400:
        raise SupabaseAuthError(_map_status(resp), _error_detail(resp))
    try:
        return resp.json().get("users", [])
    except Exception as exc:
        raise SupabaseAuthError(502, "Auth service returned an unreadable response.") from exc


def admin_list_all_users(per_page: int = 100, max_pages: int = 100) -> list[dict]:
    """Admin list, ALL pages (service key). Used by the admin users
    dashboard and by test cleanup. GoTrue returns no total/next_page
    here, so paging stops on the first short page (or an empty one).
    Returns the raw user dicts (id, email, created_at, ...)."""
    if not service_configured():
        raise SupabaseAuthError(501, "Service key is not configured.")
    per_page = max(1, min(int(per_page), 1000))
    out: list[dict] = []
    try:
        with _client() as client:
            for page in range(1, max_pages + 1):
                resp = client.get(
                    f"{SUPABASE_URL}/auth/v1/admin/users",
                    params={"page": page, "per_page": per_page},
                    headers=_service_headers(),
                )
                if resp.status_code >= 400:
                    raise SupabaseAuthError(_map_status(resp), _error_detail(resp))
                try:
                    users = resp.json().get("users", [])
                except Exception as exc:
                    raise SupabaseAuthError(502, "Auth service returned an unreadable response.") from exc
                if not isinstance(users, list):
                    break
                out.extend(users)
                if len(users) < per_page:
                    break
    except httpx.RequestError as exc:
        logger.warning("Supabase Admin request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    return out


def delete_user(user_id: str) -> bool:
    """Admin delete (service key). Used ONLY by tests to clean up test
    accounts. Returns True when the user is gone."""
    if not service_configured():
        raise SupabaseAuthError(501, "Service key is not configured.")
    headers = _service_headers()
    try:
        with _client() as client:
            resp = client.delete(
                f"{SUPABASE_URL}/auth/v1/admin/users/{user_id}", headers=headers)
    except httpx.RequestError as exc:
        logger.warning("Supabase Admin request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    if resp.status_code in (200, 204, 404):
        return True
    raise SupabaseAuthError(_map_status(resp), _error_detail(resp))


def confirm_user_email(user_id: str) -> bool:
    """Admin confirm (service key): marks the user's email confirmed.
    Used by sign_up_auto_confirmed (email verification OFF) and by
    tests — real users confirm via the email link."""
    if not service_configured():
        raise SupabaseAuthError(501, "Service key is not configured.")
    try:
        with _client() as client:
            resp = client.put(
                f"{SUPABASE_URL}/auth/v1/admin/users/{user_id}",
                json={"email_confirm": True},
                headers=_service_headers(),
            )
    except httpx.RequestError as exc:
        logger.warning("Supabase Admin request failed: %s", type(exc).__name__)
        raise SupabaseAuthError(502, "Could not reach the auth service. Try again.") from exc
    if resp.status_code >= 400:
        raise SupabaseAuthError(_map_status(resp), _error_detail(resp))
    return True
