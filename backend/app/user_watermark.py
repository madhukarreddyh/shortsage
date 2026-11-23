"""Per-user custom watermark logo (paid plans only).

A user on a paid plan (any plan with a price above zero — Creator,
Studio Pro, Business) may upload their OWN logo. That logo REPLACES
the ShortSage watermark on their clips: one mark only, never the
ShortSage mark and the user's mark together. Free users keep the
ShortSage watermark forced ON and cannot upload or enable a custom
logo.

Rules (all enforced server-side — the frontend never decides):
- Upload / enable is a paid-plan gate: a Free user gets 403 with a
  plain upgrade hint. The gate is re-checked at RENDER time
  (``resolve_logo_path``) against the user's LIVE subscription, not
  the plan recorded on the job: even if a logo file somehow exists
  for a Free user (e.g. they downgraded after uploading), a render
  never burns it in — the user gets the ShortSage mark (or none, per
  plan) instead.
- The uploaded logo is converted to a transparent PNG with the same
  ``watermark.make_transparent()`` path as the admin logo, so a white
  box can never appear on a clip. If transparency cannot be produced
  the upload is rejected (422) — never stored with its background.
- One mark only: the render burns the user's logo with the same
  treatment as the ShortSage logo (single moving logo, corner to
  corner, burned into the pixels) and skips the ShortSage text and
  logo entirely for that clip.
- The user can enable/disable their watermark and replace or remove
  the uploaded logo at any time. Enabling with no logo is a 422.

Storage: ``backend/data/user_watermarks.json`` (one small record per
user) + the transparent PNGs under ``backend/data/user_watermarks/``.
File names are a hash of the email — the raw email is never a file
name. ``SHORTSAGE_USER_WATERMARK_DATA_DIR`` overrides the data dir
(tests use a temp dir — the None-aware form, never
``Path(os.environ.get("X", "")) or fallback``: ``Path("")`` is truthy).
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

from pydantic import BaseModel

from . import subscriptions as subscriptions_mod
from . import watermark as watermark_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_USER_WATERMARK_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "user_watermarks.json"
LOGOS_DIR = DATA_DIR / "user_watermarks"

MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB
ALLOWED_CONTENT_TYPES = {"image/png", "image/jpeg", "image/jpg"}

_LOCK = threading.RLock()


class UserWatermarkUpdate(BaseModel):
    """PATCH /api/me/watermark — enable/disable the user's logo."""
    enabled: bool


def is_paid_plan(plan) -> bool:
    """A plan is paid when it has a price above zero in either
    currency. Free (Starter) is price 0 in both. No new plan field —
    the existing price fields decide."""
    if plan is None:
        return False
    return (int(plan.price_monthly_inr_paise or 0) > 0) or (int(plan.price_monthly_usd_cents or 0) > 0)


def _logo_filename(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16] + ".png"


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"users": {}}


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def get_status(email: str) -> dict:
    """What the dashboard settings page shows. ``active`` is the
    honest render-time answer: the logo is actually burned in only
    when the user is on a paid plan, has a logo, and has it enabled."""
    email = (email or "").strip().lower()
    plan = subscriptions_mod.effective_plan(email)
    with _LOCK:
        rec = _load()["users"].get(email) or {}
    has_logo = bool(rec.get("has_logo")) and (LOGOS_DIR / _logo_filename(email)).exists()
    enabled = bool(rec.get("enabled"))
    return {
        "email": email,
        "plan_slug": plan.slug,
        "plan_name": plan.name,
        "can_upload": is_paid_plan(plan),
        "has_logo": has_logo,
        "enabled": enabled,
        "active": bool(is_paid_plan(plan) and has_logo and enabled),
        "updated_at": rec.get("updated_at"),
    }


def logo_path(email: str) -> str | None:
    """Stored transparent-PNG path for this user, or None."""
    email = (email or "").strip().lower()
    with _LOCK:
        rec = _load()["users"].get(email) or {}
    if not rec.get("has_logo"):
        return None
    path = LOGOS_DIR / _logo_filename(email)
    return str(path) if path.exists() else None


def resolve_logo_path(email: str, plan_slug: str) -> str | None:
    """Render-time gate. Returns the user's logo path ONLY when the
    user's LIVE plan is paid, the user has a logo, and it is enabled.
    Anything else returns None — a Free user never gets a custom logo
    on a clip even if a file somehow exists (e.g. after a downgrade).
    The plan is resolved from the user's live subscription
    (``subscriptions.effective_plan``), NEVER from the ``plan_slug``
    the caller passes in: that slug is the plan recorded when the
    job/project was created, so a user who downgraded after upload
    would otherwise keep their custom logo on the render. The
    parameter is kept only so existing callers need no change — it
    is ignored for the paid check."""
    if not email:
        return None
    plan = subscriptions_mod.effective_plan(email.strip().lower())
    if not is_paid_plan(plan):
        return None
    with _LOCK:
        rec = _load()["users"].get(email.strip().lower()) or {}
    if not rec.get("has_logo") or not rec.get("enabled"):
        return None
    path = LOGOS_DIR / _logo_filename(email)
    return str(path) if path.exists() else None


def save_logo(email: str, png_bytes: bytes) -> dict:
    """Store an already-converted transparent PNG. Uploading (or
    replacing) a logo enables it — the user uploaded it to use it.
    Returns the fresh status."""
    email = (email or "").strip().lower()
    LOGOS_DIR.mkdir(parents=True, exist_ok=True)
    path = LOGOS_DIR / _logo_filename(email)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        f.write(png_bytes)
    os.replace(tmp, path)
    with _LOCK:
        store = _load()
        store["users"][email] = {
            "has_logo": True,
            "enabled": True,
            "updated_at": int(time.time()),
        }
        _save(store)
    return get_status(email)


def delete_logo(email: str) -> dict:
    """Remove the logo file and the record. Returns the fresh status."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        store["users"].pop(email, None)
        _save(store)
    try:
        (LOGOS_DIR / _logo_filename(email)).unlink()
    except OSError:
        pass
    return get_status(email)


def set_enabled(email: str, enabled: bool) -> dict:
    """Enable/disable the user's logo. Enabling needs a logo first
    (422); disabling always works. The paid-plan gate is enforced by
    the caller (the endpoint) and again at render time."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        rec = store["users"].get(email)
        if enabled and (not rec or not rec.get("has_logo")):
            raise ValueError("Upload a logo first — there is no watermark to enable.")
        if rec is None:
            rec = {"has_logo": False, "enabled": False, "updated_at": int(time.time())}
            store["users"][email] = rec
        rec["enabled"] = bool(enabled)
        rec["updated_at"] = int(time.time())
        _save(store)
    return get_status(email)


def convert_upload_to_png(upload_bytes: bytes) -> bytes:
    """Validate + convert raw upload bytes to a transparent PNG using
    the admin logo path (``watermark.make_transparent``). Raises
    ValueError with a plain message when the file is not a usable
    image or its background cannot be removed — the caller maps it
    to 422 and never stores the file."""
    import tempfile

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            suffix=".upload", prefix="user-wm-", delete=False
        ) as tmp:
            tmp.write(upload_bytes)
            tmp_path = tmp.name
        return watermark_mod.make_transparent(tmp_path)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
