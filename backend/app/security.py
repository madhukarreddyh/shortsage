"""Security hardening for ShortSage.

What lives here, and the rules behind it:

1. DDoS / burst protection — see ``rate_limits.py`` (``GLOBAL_BURST_LIMIT``):
   a fixed safety net of 300 requests/minute per IP across the whole API,
   on top of the per-endpoint rules. Over it -> 429 + Retry-After.
   The production edge layer is Cloudflare WAF + Turnstile (keys in
   ``.env.example`` as CLOUDFLARE_TURNSTILE_*). Turnstile is NOT faked
   anywhere in this codebase: until the keys are set and the verify
   call is wired (Phase 7), there is no bot check — the docs say so.

2. SQL injection — the hard rule, enforced in code and in tests:
   * All data access uses PARAMETERIZED queries only. User input is
     NEVER concatenated, formatted or f-stringed into SQL. When
     Postgres is wired (Phase 2), every query goes through a driver
     that binds parameters (``psycopg`` / SQLAlchemy ``text()`` with
     bound params) — a query string and its values travel separately.
   * Identifiers that travel in URLs or JSON (plan slugs, language
     codes, ratio ids, country codes, clip/project ids) are validated
     against strict allowlists (``validate_code`` family) BEFORE any
     lookup, so a payload like ``' OR '1'='1`` is rejected as invalid
     input (400/422/404) and can never reach a query.
   * Free-text fields (video titles, clip titles, messages) are NOT
     scanned for SQL keywords — "select" is a normal English word and
     blocking it would break legitimate titles. Free text is safe
     because it only ever travels as a bound parameter, never as SQL.
   * ``looks_like_sql_injection()`` exists for logging / tests: it
     flags classic payload shapes so an operator can see an attack
     attempt in the logs. It is a detector, not a filter.
   * Today the local stores are JSON files, not SQL — there is no
     SQL to inject into. The rule above is written now so that when
     Postgres lands, no call site has to be re-audited: the test
     ``backend/tests/test_security.py`` proves payloads are treated
     as plain invalid input on the live API.

3. Security headers — ``SecurityHeadersMiddleware`` adds them to
   EVERY response (including 429 / 503 / 500): nosniff, DENY framing,
   a basic CSP, Referrer-Policy. Strict-Transport-Security is added
   ONLY when the request actually arrived over HTTPS (behind
   Cloudflare ``X-Forwarded-Proto: https`` or a direct https URL) —
   sending HSTS over plain http would be wrong and could brick local
   dev. XSS: React escapes all rendered text by default; the backend
   never returns raw HTML. CSRF: auth is a Supabase JWT sent in the
   ``Authorization`` header, not a cookie, so there is no ambient
   credential for a cross-site form to ride on — no CSRF token is
   needed for the API; any future cookie-based session MUST add one.

4. Request size — JSON bodies over 10 MB are rejected with 413
   before routing. File uploads are multipart and go through
   ``validate_upload_file()`` instead (extension + MIME allowlist,
   per-plan size cap, never executed, no path traversal).

5. File uploads — ``validate_upload_file()``: only mp4 / mov / webm
   (video/mp4, video/quicktime, video/webm), rejects double
   extensions (``clip.mp4.exe``), null bytes and ``../`` in the name,
   and enforces the plan's max file size. Uploaded files are stored
   by generated key, never by user-supplied name, and never served
   with an executable content type.
"""
import re

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

# --- Request size -----------------------------------------------------------
MAX_JSON_BODY_BYTES = 10 * 1024 * 1024  # 10 MB for JSON bodies (uploads are multipart, see below)

# --- Identifier allowlists --------------------------------------------------
# Plan slugs, referral codes, device ids: lowercase letters, digits, - and _.
CODE_PATTERN = re.compile(r"^[a-z0-9_-]{1,64}$")
# Caption language codes: en, te, fr-CA, zh-Hans (2-3 letters, optional -variant).
LANGUAGE_CODE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
# Video ratio ids: 9:16, 16:9, 1:1, 4:5.
RATIO_PATTERN = re.compile(r"^[0-9]{1,2}:[0-9]{1,2}$")
# ISO country codes: IN, US, GB.
COUNTRY_PATTERN = re.compile(r"^[A-Z]{2}$")
# UUIDs / generated ids (projects, clips, jobs): hex + dashes.
UUID_PATTERN = re.compile(r"^[a-fA-F0-9-]{8,64}$")


def validate_code(value: str, field: str = "id") -> str:
    """Strict allowlist for identifiers (plan slugs, referral codes, ...).
    Raises ValueError on anything outside the pattern — SQLi payloads,
    path traversal and quotes all fail here, before any lookup."""
    if not isinstance(value, str) or not CODE_PATTERN.match(value):
        raise ValueError(
            f"Invalid {field}: use only lowercase letters, digits, '-' and '_' (max 64 chars)."
        )
    return value


def validate_language_code(value: str) -> str:
    if not isinstance(value, str) or not LANGUAGE_CODE_PATTERN.match(value):
        raise ValueError("Invalid language code. Use e.g. 'en', 'te', 'fr-CA'.")
    return value


def validate_ratio_id(value: str) -> str:
    if not isinstance(value, str) or not RATIO_PATTERN.match(value):
        raise ValueError("Invalid video ratio. Use e.g. '9:16', '16:9', '1:1'.")
    return value


def validate_country_code(value: str) -> str:
    if not isinstance(value, str) or not COUNTRY_PATTERN.match(value):
        raise ValueError("Invalid country. Use a 2-letter country code, e.g. IN, US, GB.")
    return value


# --- SQL-injection detector (logging / tests only — NOT a filter) ------------
_SQLI_PATTERNS = [
    re.compile(r"'\s*or\s+'?\d+'?\s*=\s*'?\d+", re.IGNORECASE),   # ' OR '1'='1
    re.compile(r"'\s*or\s+1\s*=\s*1", re.IGNORECASE),            # ' OR 1=1
    re.compile(r"\bunion\b\s+(all\s+)?\bselect\b", re.IGNORECASE),
    re.compile(r"\bdrop\s+table\b", re.IGNORECASE),
    re.compile(r"\bdelete\s+from\b", re.IGNORECASE),
    re.compile(r"\binsert\s+into\b", re.IGNORECASE),
    re.compile(r"\bupdate\b\s+\w+\s+\bset\b", re.IGNORECASE),
    re.compile(r"--\s*$", re.IGNORECASE),                        # trailing SQL comment
    re.compile(r"/\*.*\*/", re.IGNORECASE | re.DOTALL),          # /* comment */
    re.compile(r"\bxp_cmdshell\b", re.IGNORECASE),
    re.compile(r";\s*(drop|delete|update|insert|select)\b", re.IGNORECASE),
]


def looks_like_sql_injection(text: str) -> bool:
    """True when the text matches a classic SQL-injection shape.
    Used by tests and (in future) by logging — NEVER as a content
    filter on free text, where words like 'select' are legitimate."""
    if not isinstance(text, str):
        return False
    return any(p.search(text) for p in _SQLI_PATTERNS)


# --- Parameterized-query rule (the contract for Phase 2 Postgres) ----------
def parameterized_query(sql: str, params: dict | tuple) -> tuple[str, dict | tuple]:
    """The ONLY way SQL is built in this codebase.

    ``sql`` must contain placeholders (``%s`` / ``:name``) and NO
    user-supplied value may appear in it; values travel in ``params``
    and are bound by the driver. This helper is the enforcement point:
    it refuses a statement that looks interpolated — a literal quote
    pair around a value (``'...'``) in the SQL text is a bug, because
    real values are never written into the statement.

    Local dev stores are JSON files, so nothing calls this yet — it
    exists so the Phase 2 Postgres code has one obvious, tested place
    to go through, and so the rule is checkable in review.
    """
    if not isinstance(params, (dict, tuple, list)):
        raise ValueError("SQL parameters must be a dict or tuple — never a formatted string.")
    if re.search(r"'[^']*'", sql) and "%s" not in sql and ":" not in sql:
        raise ValueError(
            "Refused: SQL text contains a quoted literal and no placeholders. "
            "Use bound parameters — never format user input into SQL."
        )
    return sql, params


# --- File-upload validation -------------------------------------------------
ALLOWED_VIDEO_EXTENSIONS = {"mp4", "mov", "webm"}
ALLOWED_VIDEO_MIME_TYPES = {"video/mp4", "video/quicktime", "video/webm"}
# Extension/MIME pairs that must agree (a .mp4 claiming to be image/png is rejected).
EXTENSION_MIME = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"}


def validate_upload_file(filename: str, content_type: str, size_bytes: int, max_size_mb: int) -> dict:
    """Validate an upload BEFORE it is stored. Returns a safe record
    (generated storage name, extension). Raises ValueError otherwise.
    The file is stored under a generated key, never the user-supplied
    name, and never served as executable content."""
    if not isinstance(filename, str) or not filename or "\x00" in filename:
        raise ValueError("Invalid file name.")
    if "/" in filename or "\\" in filename or ".." in filename:
        # Paths and traversal are rejected outright — a client sending a
        # path is either confused or attacking. Files are stored under a
        # generated key anyway; the supplied name is never trusted.
        raise ValueError("Invalid file name: paths and '..' are not allowed in upload names.")
    name = filename
    if name in (".", ".."):
        raise ValueError("Invalid file name.")
    if "." not in name:
        raise ValueError("Uploads need a file extension (mp4, mov or webm).")
    ext = name.rsplit(".", 1)[-1].lower()
    if name.count(".") > 1:
        # Double extension: clip.mp4.exe / clip.mp4.php — always a smuggling attempt.
        raise ValueError(f"Double extensions are not allowed: {filename!r}.")
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        raise ValueError(f"Only mp4, mov and webm videos are allowed (got .{ext}).")
    mime = (content_type or "").strip().lower().split(";")[0]
    if mime not in ALLOWED_VIDEO_MIME_TYPES:
        raise ValueError(f"Unsupported upload type: {content_type or 'unknown'}.")
    if EXTENSION_MIME.get(ext) != mime:
        raise ValueError(f"File extension .{ext} does not match its type ({mime}).")
    if size_bytes is None or size_bytes < 0:
        raise ValueError("Unknown upload size.")
    max_bytes = max_size_mb * 1024 * 1024
    if size_bytes > max_bytes:
        raise ValueError(f"File is too big: {size_bytes // (1024 * 1024)} MB (max {max_size_mb} MB on this plan).")
    if size_bytes == 0:
        raise ValueError("Empty files cannot be uploaded.")
    return {"extension": ext, "content_type": mime, "size_bytes": size_bytes}


# --- Security headers + request-size middleware -----------------------------
def security_headers(request: Request) -> dict[str, str]:
    """Headers attached to every response. HSTS only on real HTTPS."""
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Content-Security-Policy": (
            # Phase 6: the payment hosts below are the ONLY external
            # origins ever allowlisted. They are needed so the upgrade
            # page can open each gateway's own checkout (Razorpay /
            # Stripe / Cashfree JS, Paytm / PayU form posts). No other
            # third-party script, frame or form target is allowed.
            # connect-src already allows https: so the SDKs can reach
            # their own APIs; frame-ancestors stays 'none'.
            "default-src 'self'; "
            "script-src 'self' https://checkout.razorpay.com https://js.stripe.com https://sdk.cashfree.com; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https:; font-src 'self'; connect-src 'self' https:; "
            "form-action 'self' https://securegw-stage.paytm.in https://securegw.paytm.in https://test.payu.in https://secure.payu.in; "
            "frame-src https://checkout.razorpay.com https://js.stripe.com https://sdk.cashfree.com; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        ),
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        # X-XSS-Protection is legacy; CSP is the real protection. "0" disables
        # the old filter so it cannot be abused to block legitimate content.
        "X-XSS-Protection": "0",
    }
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if proto == "https" or request.url.scheme == "https":
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return headers


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds security headers to every response and rejects oversized
    JSON bodies (413) before routing. Uploads are multipart and are
    size-checked by validate_upload_file() instead, so /api/upload*
    is exempt from the JSON body cap."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit():
            size = int(content_length)
            is_upload = request.url.path.startswith("/api/upload")
            if not is_upload and size > MAX_JSON_BODY_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={"detail": f"Request body too large: {size // (1024 * 1024)} MB (max 10 MB)."},
                    headers=security_headers(request),
                )
        response = await call_next(request)
        for key, value in security_headers(request).items():
            response.headers[key] = value
        return response
