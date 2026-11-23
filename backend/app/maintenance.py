"""Maintenance mode for ShortSage.

Rules (user requirement):
* An admin can turn maintenance ON/OFF from /handrika (GET/PATCH
  /api/admin/maintenance, signed-in admin session cookie).
* While ON, every public API route answers 503 with a friendly
  message + Retry-After. /api/health, /api/version, the public status
  endpoint and ALL /api/admin/* routes keep working — an admin must
  always be able to reach the switch that turns maintenance off.
  An admin request carrying a valid session cookie bypasses the 503
  even on public routes (``allow_admin_bypass``).
* During ANY automated update / deploy the app goes into maintenance
  FIRST, then updates, then comes back: ``begin_update()`` /
  ``end_update()`` are the hooks the updater calls.
* SAFETY TIMEOUT: enabling maintenance always sets an auto-disable
  deadline (default 30 minutes). If the update crashes and never
  calls end_update(), the mode switches itself off at the deadline
  so the app can never stay stuck in maintenance. The deadline is
  checked on every read — no background job is needed.

State lives in ``backend/data/maintenance.json`` (tracked config,
like plans.json). Local dev mirrors it; production keeps it in
``admin_settings``.
"""
import json
import os
import time
from pathlib import Path

from pydantic import BaseModel, Field

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_MAINTENANCE_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
MAINTENANCE_PATH = DATA_DIR / "maintenance.json"

# Safety net: maintenance auto-disables after this long unless the
# admin explicitly re-enables it. 30 minutes = 1800 seconds.
DEFAULT_AUTO_DISABLE_SECONDS = 1800
MAX_AUTO_DISABLE_SECONDS = 24 * 3600  # an admin may allow up to a day, never "forever"

DEFAULT_MESSAGE = "ShortSage is under maintenance — we'll be back soon."


class MaintenanceSettings(BaseModel):
    enabled: bool = False
    message: str = DEFAULT_MESSAGE
    retry_after_seconds: int = 900
    allowed_ips: list[str] = Field(default_factory=list)
    allow_admin_bypass: bool = True
    started_at: float | None = None
    auto_disable_at: float | None = None
    reason: str | None = None


class MaintenanceUpdate(BaseModel):
    """Fields an admin may PATCH. All optional."""
    enabled: bool | None = None
    message: str | None = None
    retry_after_seconds: int | None = Field(default=None, ge=0, le=86400)
    allowed_ips: list[str] | None = None
    allow_admin_bypass: bool | None = None
    auto_disable_after_seconds: int | None = Field(default=None, ge=0, le=MAX_AUTO_DISABLE_SECONDS)
    reason: str | None = None


def _seed() -> dict:
    return {
        "enabled": False,
        "message": DEFAULT_MESSAGE,
        "retry_after_seconds": 900,
        "allowed_ips": [],
        "allow_admin_bypass": True,
        "started_at": None,
        "auto_disable_at": None,
        "reason": None,
    }


def load_state() -> MaintenanceSettings:
    """Current state. If the auto-disable deadline has passed, the mode
    is switched off (and persisted) right here — the app can never
    stay stuck in maintenance after a crashed update."""
    raw: dict = {}
    if MAINTENANCE_PATH.exists():
        try:
            with open(MAINTENANCE_PATH, encoding="utf-8") as f:
                raw = json.load(f)
        except (json.JSONDecodeError, OSError):
            raw = {}
    merged = {**_seed(), **raw}
    state = MaintenanceSettings(**merged)
    if state.enabled and state.auto_disable_at is not None and time.time() >= state.auto_disable_at:
        state = MaintenanceSettings(**{**merged, "enabled": False, "started_at": None,
                                       "auto_disable_at": None, "reason": "auto-disabled: safety timeout reached"})
        save_state(state)
    return state


def save_state(state: MaintenanceSettings) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MAINTENANCE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state.model_dump(), f, indent=2, sort_keys=True)
    os.replace(tmp, MAINTENANCE_PATH)


def _deadline(auto_disable_after_seconds: int | None) -> float:
    seconds = DEFAULT_AUTO_DISABLE_SECONDS if auto_disable_after_seconds is None else auto_disable_after_seconds
    if seconds <= 0:
        seconds = DEFAULT_AUTO_DISABLE_SECONDS
    return time.time() + seconds


def enable(message: str | None = None, reason: str | None = None,
           allowed_ips: list[str] | None = None,
           auto_disable_after_seconds: int | None = None,
           retry_after_seconds: int | None = None) -> MaintenanceSettings:
    """Turn maintenance ON. Always arms the safety timeout."""
    current = load_state()
    state = MaintenanceSettings(
        enabled=True,
        message=message or current.message or DEFAULT_MESSAGE,
        retry_after_seconds=retry_after_seconds if retry_after_seconds is not None else current.retry_after_seconds,
        allowed_ips=allowed_ips if allowed_ips is not None else current.allowed_ips,
        allow_admin_bypass=current.allow_admin_bypass,
        started_at=time.time(),
        auto_disable_at=_deadline(auto_disable_after_seconds),
        reason=reason,
    )
    save_state(state)
    return state


def disable(reason: str | None = None) -> MaintenanceSettings:
    """Turn maintenance OFF."""
    current = load_state()
    state = MaintenanceSettings(
        enabled=False,
        message=current.message,
        retry_after_seconds=current.retry_after_seconds,
        allowed_ips=current.allowed_ips,
        allow_admin_bypass=current.allow_admin_bypass,
        started_at=None,
        auto_disable_at=None,
        reason=reason,
    )
    save_state(state)
    return state


def update_state(update: MaintenanceUpdate) -> MaintenanceSettings:
    """Apply an admin PATCH. Enabling (re)arms the safety timeout;
    disabling clears it. Other fields update in place."""
    current = load_state()
    data = current.model_dump()
    changes = update.model_dump(exclude_unset=True)
    auto_after = changes.pop("auto_disable_after_seconds", None)
    data.update({k: v for k, v in changes.items() if k != "enabled"})
    if update.enabled is True:
        data["enabled"] = True
        data["started_at"] = time.time()
        data["auto_disable_at"] = _deadline(auto_after)
    elif update.enabled is False:
        data["enabled"] = False
        data["started_at"] = None
        data["auto_disable_at"] = None
    state = MaintenanceSettings(**data)
    save_state(state)
    return state


# --- Auto-update hooks ------------------------------------------------------
def begin_update(reason: str = "automated update") -> MaintenanceSettings:
    """The updater calls this FIRST, before touching any code:
    maintenance ON with the update message and the 30-minute safety
    timeout. Returns the state so the updater can log it."""
    return enable(
        message="ShortSage is being updated — we'll be back in a few minutes.",
        reason=reason,
        auto_disable_after_seconds=DEFAULT_AUTO_DISABLE_SECONDS,
    )


def end_update() -> MaintenanceSettings:
    """The updater calls this AFTER a successful deploy + health
    check: maintenance OFF, app back to normal."""
    return disable(reason="update complete")


# --- Request-time checks (used by the middleware) ---------------------------
def is_admin_bypass(request_headers, client_ip: str) -> bool:
    """True when this request is allowed through maintenance: a valid
    admin session cookie (when bypass is on) or an explicitly allowed IP.
    Cookie-only admin (D1): the shortsage-admin session cookie is
    verified via admin_auth — no header token exists any more."""
    state = load_state()
    if client_ip and client_ip in (state.allowed_ips or []):
        return True
    if not state.allow_admin_bypass:
        return False
    from . import admin_auth as admin_auth_mod

    cookie = ""
    try:
        cookie = str(request_headers.get("cookie") or "")
    except Exception:
        cookie = ""
    token = None
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("shortsage-admin="):
            token = part[len("shortsage-admin="):].strip()
            break
    if not token:
        return False
    return admin_auth_mod.verify_admin_session(token) is not None


def is_active() -> bool:
    return load_state().enabled


def public_status() -> dict:
    """What the frontend (and anyone) may read without auth."""
    state = load_state()
    return {
        "enabled": state.enabled,
        "message": state.message,
        "retry_after_seconds": state.retry_after_seconds,
        "started_at": state.started_at,
        "auto_disable_at": state.auto_disable_at,
        "reason": state.reason,
    }


# --- Middleware ---------------------------------------------------------------
from fastapi import Request  # noqa: E402  (import here: keeps the top of the file config-only)
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

from .rate_limits import client_ip  # noqa: E402  (rate_limits never imports maintenance: no cycle)


class MaintenanceMiddleware(BaseHTTPMiddleware):
    """Short-circuits public API routes with 503 while maintenance is
    ON. Exempt, always: /api/health, /api/version (monitoring),
    /api/maintenance/status (so the frontend can read the message),
    ALL /api/admin/* (an admin must always reach the off-switch),
    OPTIONS, and anything that is not an /api route. Admin token /
    allowed-IP requests bypass the 503 when ``allow_admin_bypass``."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        if (
            request.method == "OPTIONS"
            or path in ("/api/health", "/api/version", "/api/maintenance/status")
            or path.startswith("/api/admin")
            or not path.startswith("/api/")
        ):
            return await call_next(request)
        state = load_state()  # also auto-disables past the safety deadline
        if not state.enabled:
            return await call_next(request)
        if is_admin_bypass(request.headers, client_ip(request)):
            return await call_next(request)
        return JSONResponse(
            status_code=503,
            content={
                "detail": state.message,
                "maintenance": True,
                "retry_after_seconds": state.retry_after_seconds,
            },
            headers={"Retry-After": str(state.retry_after_seconds)},
        )
