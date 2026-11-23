"""Emergency lockdown + intrusion alarm for ShortSage.

User requirement: if a foreign intruder enters our servers, an alarm +
lockdown must trigger — the app still OPENS, but NOTHING works, everything
PAUSES, nothing is lost, just paused — plus an emergency alarm sound.

How it works:
* INTRUSION DETECTION (this module, in the middleware): suspicious signals
  are counted per IP in sliding windows. Crossing a threshold logs a
  security event and — when that trigger type has auto-lockdown ON —
  engages lockdown automatically:
    - admin_login_burst: 10 failed admin-token attempts in 60 s
      (a request to /api/admin/* carrying NEITHER the raw
      X-Admin-Token NOR a valid admin session token — the admin
      panel sends its session token from POST /api/admin/login in
      this header, so a signed-in admin is never a failed attempt).
    - sqli_burst: 3 requests carrying a classic SQL-injection shape
      in 60 s from one IP (detector from security.py — logging /
      detection only, never a content filter on free text).
    - auth_failures: 50 HTTP 401/403 responses in 60 s from one IP.
    - mass_delete: 5 DELETE requests in 60 s from one IP.
    - new_admin_ip: a VALID admin token used from an IP never seen
      before (only once at least one admin IP is known; the first
      admin IP bootstraps the known list).
* LOCKDOWN: state lives in ``backend/data/emergency.json``. While ON:
    - The app still opens and pages still load. Read-only GETs
      (/api/plans, /api/health, project lists, job progress) keep
      working, so users can see their data is safe.
    - EVERY mutating API call (POST/PATCH/PUT/DELETE) on /api/* —
      register, login, upload, render, payments, admin edits, delete —
      answers 503: "ShortSage is in emergency lockdown — everything
      is paused, nothing is lost."
    - ALL in-flight jobs are PAUSED (progress.py): status "paused",
      percent frozen where it honestly stopped. Unlock RESUMES them
      exactly where they stopped — never deleted, never failed.
    - /api/admin/* routes are exempt from the 503 (an admin must
      always reach the unlock switch), as are /api/health,
      /api/version and the public /api/emergency/status endpoint.
* ALARM: the siren file is ``frontend/public/emergency-alarm.mp3``
  (generated, two-tone, loopable — see docs/ARCHITECTURE.md). The
  admin emergency page plays it on loop after the admin clicks
  "Sound the alarm" — browsers block autoplay, so audio only ever
  starts after a user click. The user-facing banner shows a speaker
  icon + "Alarm active" text; it does not autoplay sound for users.

What is NOT here yet (Phase 7, stated honestly in the docs): real
SIEM integration and phone/email paging — the in-app alarm + the
security event log are real now, and out-of-band WEBHOOK paging is
built (Phase 7A, alerts.py: lockdown + payment failures POST to the
admin-configured webhook URL; see docs/ARCHITECTURE.md).
"""
import json
import os
import threading
import time
from pathlib import Path

from pydantic import BaseModel, Field

DATA_DIR = Path(os.environ.get("SHORTSAGE_EMERGENCY_DATA_DIR", "")) or Path(__file__).resolve().parent.parent / "data"
EMERGENCY_PATH = DATA_DIR / "emergency.json"
EVENTS_PATH = DATA_DIR / "security_events.json"

LOCKDOWN_DETAIL = "ShortSage is in emergency lockdown — everything is paused, nothing is lost."

# trigger type -> (limit, window seconds, human description)
TRIGGERS: dict[str, tuple[int, int, str]] = {
    "admin_login_burst": (10, 60, "10 failed admin-token attempts in 1 minute"),
    "sqli_burst": (3, 60, "3 SQL-injection-shaped requests in 1 minute"),
    "auth_failures": (50, 60, "50 HTTP 401/403 responses in 1 minute"),
    "mass_delete": (5, 60, "5 DELETE requests in 1 minute"),
    "new_admin_ip": (1, 0, "valid admin token used from an IP never seen before"),
}

TRIGGER_LABELS = {
    "admin_login_burst": "Admin-login burst",
    "sqli_burst": "SQL-injection burst",
    "auth_failures": "Mass auth failures",
    "mass_delete": "Mass delete attempts",
    "new_admin_ip": "Admin token from a new IP",
}

MAX_EVENTS = 500  # the event log keeps the newest 500 entries


class EmergencySettings(BaseModel):
    lockdown: bool = False
    reason: str | None = None
    triggered_by: str | None = None
    triggered_at: float | None = None
    auto_lockdown: dict[str, bool] = Field(default_factory=lambda: {k: True for k in TRIGGERS})
    known_admin_ips: list[str] = Field(default_factory=list)


class EmergencyUpdate(BaseModel):
    """Fields an admin may PATCH. All optional."""
    auto_lockdown: dict[str, bool] | None = None
    reason: str | None = None


class LockdownRequest(BaseModel):
    """Body for POST /api/admin/emergency/lockdown."""
    reason: str | None = None


def _seed() -> dict:
    return {
        "lockdown": False,
        "reason": None,
        "triggered_by": None,
        "triggered_at": None,
        "auto_lockdown": {k: True for k in TRIGGERS},
        "known_admin_ips": [],
    }


def load_state() -> EmergencySettings:
    raw: dict = {}
    if EMERGENCY_PATH.exists():
        try:
            with open(EMERGENCY_PATH, encoding="utf-8") as f:
                raw = json.load(f)
        except (json.JSONDecodeError, OSError):
            raw = {}
    merged = {**_seed(), **raw}
    merged["auto_lockdown"] = {**_seed()["auto_lockdown"], **(raw.get("auto_lockdown") or {})}
    return EmergencySettings(**merged)


def save_state(state: EmergencySettings) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = EMERGENCY_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state.model_dump(), f, indent=2, sort_keys=True)
    os.replace(tmp, EMERGENCY_PATH)


def is_locked() -> bool:
    return load_state().lockdown


# --- Security event log -----------------------------------------------------
def log_event(event_type: str, ip: str, detail: str, auto_locked: bool = False) -> dict:
    """Append one event to backend/data/security_events.json (newest 500 kept)."""
    events: list[dict] = []
    if EVENTS_PATH.exists():
        try:
            with open(EVENTS_PATH, encoding="utf-8") as f:
                events = json.load(f).get("events", [])
        except (json.JSONDecodeError, OSError, AttributeError):
            events = []
    event = {
        "id": f"evt-{int(time.time() * 1000)}-{len(events)}",
        "type": event_type,
        "ip": ip,
        "detail": detail,
        "auto_locked": auto_locked,
        "at": time.time(),
    }
    events.append(event)
    events = events[-MAX_EVENTS:]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = EVENTS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"events": events}, f, indent=2)
    os.replace(tmp, EVENTS_PATH)
    return event


def list_events(limit: int = 100) -> list[dict]:
    if not EVENTS_PATH.exists():
        return []
    try:
        with open(EVENTS_PATH, encoding="utf-8") as f:
            events = json.load(f).get("events", [])
    except (json.JSONDecodeError, OSError, AttributeError):
        return []
    return list(reversed(events))[: max(1, min(limit, MAX_EVENTS))]


# --- Lock / unlock ----------------------------------------------------------
def engage_lockdown(reason: str, triggered_by: str) -> EmergencySettings:
    """Turn lockdown ON and PAUSE every in-flight job. Jobs keep their
    exact stage + percent — unlock resumes them where they stopped."""
    from . import alerts as alerts_mod  # local import: alerts never imports emergency
    from . import progress as progress_mod  # local import: progress never imports emergency

    state = load_state()
    paused = 0
    was_locked = state.lockdown
    if not was_locked:
        paused = progress_mod.pause_all_jobs()
    state = EmergencySettings(
        lockdown=True,
        reason=reason,
        triggered_by=triggered_by,
        triggered_at=time.time(),
        auto_lockdown=state.auto_lockdown,
        known_admin_ips=state.known_admin_ips,
    )
    save_state(state)
    log_event("lockdown_engaged", "system",
              f"Lockdown engaged by {triggered_by}: {reason} ({paused} job(s) paused).")
    # Out-of-band alert to the admin (fire-and-forget: a dead webhook
    # must never break lockdown itself). No-op when unconfigured/off.
    # Only on a NEW lockdown — re-engaging an already-live lockdown
    # does not re-page the admin.
    if not was_locked:
        alerts_mod.fire(
            "lockdown_engaged",
            f"Emergency lockdown engaged by {triggered_by}: {reason} ({paused} job(s) paused).",
            extra={"triggered_by": triggered_by, "reason": reason, "paused_jobs": paused},
        )
    return state


def disengage_lockdown() -> EmergencySettings:
    """Turn lockdown OFF and RESUME every paused job exactly where it
    stopped — same stage, same percent. Nothing is lost."""
    from . import progress as progress_mod

    state = load_state()
    resumed = 0
    if state.lockdown:
        resumed = progress_mod.resume_all_jobs()
    state = EmergencySettings(
        lockdown=False,
        reason=None,
        triggered_by=None,
        triggered_at=None,
        auto_lockdown=state.auto_lockdown,
        known_admin_ips=state.known_admin_ips,
    )
    save_state(state)
    log_event("lockdown_released", "system", f"Lockdown released by admin ({resumed} job(s) resumed).")
    return state


def public_status(paused_jobs: int = 0) -> dict:
    state = load_state()
    return {
        "lockdown": state.lockdown,
        "reason": state.reason,
        "triggered_by": state.triggered_by,
        "triggered_at": state.triggered_at,
        "paused_jobs": paused_jobs,
        "detail": LOCKDOWN_DETAIL if state.lockdown else "ShortSage is running normally.",
    }


# --- Intrusion counters (in-memory sliding windows, like rate_limits) -------
_LOCK = threading.Lock()
_COUNTERS: dict[str, list[float]] = {}  # "trigger_type|ip" -> hit timestamps


def _hits(key: str, limit: int, window: int) -> int:
    """Record one hit for key; return how many hits are inside the window."""
    now = time.time()
    with _LOCK:
        stamps = [t for t in _COUNTERS.get(key, []) if now - t < window]
        stamps.append(now)
        _COUNTERS[key] = stamps
        return len(stamps)


def reset_counters() -> dict:
    with _LOCK:
        _COUNTERS.clear()
    return {"detail": "Intrusion counters cleared."}


def _maybe_trigger(trigger_type: str, ip: str, detail: str) -> bool:
    """Log the signal; if this trigger type has auto-lockdown ON and we
    are not already locked down, engage lockdown. Returns True when a
    lockdown was (just now) engaged by this signal."""
    state = load_state()
    auto = state.auto_lockdown.get(trigger_type, True)
    if state.lockdown:
        log_event(trigger_type, ip, detail + " (already in lockdown)", auto_locked=False)
        return False
    if not auto:
        log_event(trigger_type, ip, detail + " (auto-lockdown OFF for this trigger)", auto_locked=False)
        return False
    engage_lockdown(detail, f"auto: {TRIGGER_LABELS.get(trigger_type, trigger_type)}")
    # engage_lockdown already logged the lockdown event; add the trigger itself too.
    log_event(trigger_type, ip, detail, auto_locked=True)
    return True


def note_failed_admin_attempt(ip: str) -> bool:
    """A request to /api/admin/* carrying neither the raw admin token
    nor a valid admin session token."""
    limit, window, _ = TRIGGERS["admin_login_burst"]
    count = _hits(f"admin_login_burst|{ip}", limit, window)
    if count >= limit:
        return _maybe_trigger("admin_login_burst", ip,
                              f"{count} failed admin-token attempts from {ip} in {window}s")
    return False


def note_auth_failure(ip: str) -> bool:
    """A 401/403 response served to this IP."""
    limit, window, _ = TRIGGERS["auth_failures"]
    count = _hits(f"auth_failures|{ip}", limit, window)
    if count >= limit:
        return _maybe_trigger("auth_failures", ip,
                              f"{count} HTTP 401/403 responses to {ip} in {window}s")
    return False


def note_sqli_attempt(ip: str, where: str) -> bool:
    """A request carrying a classic SQL-injection shape."""
    limit, window, _ = TRIGGERS["sqli_burst"]
    count = _hits(f"sqli_burst|{ip}", limit, window)
    if count >= limit:
        return _maybe_trigger("sqli_burst", ip,
                              f"{count} SQL-injection-shaped requests from {ip} in {window}s ({where})")
    log_event("sqli_detected", ip, f"SQL-injection-shaped request ({where}) — below auto-lockdown threshold.")
    return False


def note_delete_attempt(ip: str) -> bool:
    """A DELETE request to the API."""
    limit, window, _ = TRIGGERS["mass_delete"]
    count = _hits(f"mass_delete|{ip}", limit, window)
    if count >= limit:
        return _maybe_trigger("mass_delete", ip,
                              f"{count} DELETE requests from {ip} in {window}s")
    return False


def _is_loopback(ip: str) -> bool:
    """True for 127.0.0.0/8 and ::1 — the request originated on this host."""
    return ip == "::1" or ip.startswith("127.")


def note_admin_ip(ip: str) -> bool:
    """A VALID admin token was used from this IP. The first admin IP
    bootstraps the known list; a later new IP is a trigger.

    Loopback IPs are NEVER learned and NEVER trigger: loopback means the
    request originated on the same host (local admin tooling, tests,
    health checks). A remote intruder can never present a loopback
    socket IP, and behind Cloudflare the authoritative CF-Connecting-IP
    is never loopback for a real remote client. Without this exemption
    any test suite that mixes X-Forwarded-For headers with plain
    localhost admin calls locks the whole app down on its own admin
    (seen 2026-11-21: first admin call bootstrapped 203.0.113.254 from
    a test header, the next localhost admin call fired the trigger)."""
    if _is_loopback(ip):
        return False
    state = load_state()
    if ip in state.known_admin_ips:
        return False
    if not state.known_admin_ips:
        state.known_admin_ips = [ip]
        save_state(state)
        log_event("admin_ip_learned", ip, "First admin IP recorded as known.")
        return False
    state.known_admin_ips.append(ip)
    save_state(state)
    return _maybe_trigger("new_admin_ip", ip,
                          f"Valid admin token used from a new IP: {ip}")


def remove_known_admin_ip(ip: str) -> bool:
    """Remove one IP from known_admin_ips (admin action, e.g. a device
    that is lost or no longer trusted). Returns True when the IP was
    in the list and removed; False when it was never known. The next
    valid admin credential from that IP is treated as new again."""
    state = load_state()
    if ip not in state.known_admin_ips:
        return False
    state.known_admin_ips = [x for x in state.known_admin_ips if x != ip]
    save_state(state)
    log_event("admin_ip_removed", ip, f"Known admin IP removed by admin: {ip}")
    return True


# --- Middleware -------------------------------------------------------------
from fastapi import Request  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

from .rate_limits import client_ip  # noqa: E402
from .security import looks_like_sql_injection  # noqa: E402

_MUTATING = {"POST", "PATCH", "PUT", "DELETE"}
_EXEMPT_PATHS = {"/api/health", "/api/version", "/api/emergency/status"}


def _valid_admin_session(token: str | None) -> bool:
    """True when the token is a valid, unexpired admin session from
    POST /api/admin/login (the admin panel sends that session token in
    the X-Admin-Token header — see require_admin in main.py). Local
    import: admin_auth never imports emergency, but this module is
    imported early, so keep the import local like alerts/progress."""
    if not token:
        return False
    try:
        from . import admin_auth as admin_auth_mod  # noqa: E402
    except Exception:  # noqa: BLE001 — a broken import must never break a request
        return False
    return bool(admin_auth_mod.verify_admin_session(token))


class EmergencyMiddleware(BaseHTTPMiddleware):
    """Intrusion detection + lockdown enforcement.

    Runs on every /api request (after CORS + security headers, before
    maintenance/rate-limit). Exempt, always: OPTIONS, non-/api paths,
    /api/health, /api/version, /api/emergency/status, and ALL
    /api/admin/* (an admin must always reach the unlock switch).
    While lockdown is ON, every other mutating call answers 503 and
    read-only GETs pass through untouched."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        method = request.method
        if request.method == "OPTIONS" or not path.startswith("/api/"):
            return await call_next(request)
        ip = client_ip(request)

        # --- request-time intrusion signals (before routing) ---
        if path.startswith("/api/admin"):
            token = request.headers.get("x-admin-token")
            expected = os.getenv("ADMIN_TOKEN")
            if (expected and token and token == expected) or _valid_admin_session(token):
                # A valid admin credential — the raw token OR a signed
                # session from POST /api/admin/login. The admin panel
                # sends the session token in this header, so a signed-in
                # admin is never a "failed admin-token attempt" (before
                # this fix, every admin-panel call counted and 10 calls
                # in 60 s auto-locked the app on its own admin).
                note_admin_ip(ip)
            else:
                note_failed_admin_attempt(ip)
        if method == "DELETE" and path.startswith("/api/"):
            note_delete_attempt(ip)
        # SQLi shapes in the URL (path + query) and in small JSON bodies.
        # URL-DECODE first: a payload arrives percent-encoded
        # ("search=%27%20OR%20%271%27%3D%271"), and the detector only
        # sees quotes in the decoded text. Without this, query-string
        # SQLi sails straight past the check.
        from urllib.parse import unquote_plus  # noqa: E402

        haystacks = [unquote_plus(path)]
        if request.url.query:
            haystacks.append(unquote_plus(request.url.query))
        body_bytes = b""
        content_length = request.headers.get("content-length")
        if method in ("POST", "PATCH", "PUT") and content_length and content_length.isdigit() \
                and int(content_length) <= 64 * 1024 and not path.startswith("/api/upload"):
            try:
                body_bytes = await request.body()
                if body_bytes:
                    haystacks.append(body_bytes.decode("utf-8", errors="ignore"))
            except Exception:  # noqa: BLE001 — detection must never break a request
                pass
        for hay in haystacks:
            if looks_like_sql_injection(hay):
                note_sqli_attempt(ip, f"{method} {path}")
                break

        # --- lockdown enforcement ---
        state = load_state()
        if state.lockdown and method in _MUTATING and path not in _EXEMPT_PATHS \
                and not path.startswith("/api/admin"):
            return JSONResponse(
                status_code=503,
                content={
                    "detail": LOCKDOWN_DETAIL,
                    "lockdown": True,
                    "reason": state.reason,
                    "triggered_by": state.triggered_by,
                },
                headers={"Retry-After": "60"},
            )

        response = await call_next(request)

        # --- response-time signal: mass 401/403 from one IP ---
        if response.status_code in (401, 403):
            note_auth_failure(ip)
        return response
