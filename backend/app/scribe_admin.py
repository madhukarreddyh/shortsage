"""Admin API for the hybrid STT / Scribe integration (Step 2).

Router — register in main.py with ``app.include_router(scribe_admin_mod.router)``
(the coordinator applies that one line; this module must NOT be
edited into main.py by a worker). All endpoints are admin-only via
main.require_admin (deferred import — main.py imports this router).

Endpoints:
- GET    /api/admin/scribe/settings — flags + caps + masked key hint (never the key)
- PATCH  /api/admin/scribe/settings — set key / enabled / thresholds / caps
- POST   /api/admin/scribe/test     — check the key against the balance endpoint
- GET    /api/admin/scribe/usage    — today's per-user + global Scribe minutes, caps, alerts
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import admin_audit as admin_audit_mod
from . import hybrid_stt as hybrid_mod

router = APIRouter()


def _admin(request: Request) -> str:
    # Deferred import: main.py imports this router, so importing main
    # at module load would be circular.
    from .main import require_admin

    return require_admin(request)


class ScribeSettingsUpdate(BaseModel):
    enabled: bool | None = None
    # Transcription model (admin-configurable, default scribe_v3;
    # scribe_v2 is the automatic fallback when the configured model
    # errors — validated server-side against the allowed list).
    scribe_model: str | None = None
    api_key: str | None = None
    clear_api_key: bool | None = None
    max_scribe_minutes_per_user_per_day: float | None = None
    max_scribe_minutes_global_per_day: float | None = None
    alert_cooldown_hours: float | None = None
    # Picker display names ("ShortSage Lite" / "ShortSage Pro" by
    # default) — admin-editable, validated server-side (non-empty,
    # <= 40 chars, no provider/model names).
    standard_name: str | None = None
    pro_name: str | None = None


@router.get("/api/admin/scribe/settings")
def admin_get_scribe_settings(request: Request) -> dict:
    """Scribe settings (admin only). Returns flags + caps + a masked
    key hint only — the key itself is NEVER returned."""
    _admin(request)
    return hybrid_mod.public_settings()


@router.patch("/api/admin/scribe/settings")
def admin_update_scribe_settings(body: ScribeSettingsUpdate, request: Request) -> dict:
    """Set the Scribe key / enabled flag / thresholds / caps (admin
    only, audited). The key is Fernet-encrypted at rest; the audit
    log records only that the key was replaced, never its value."""
    admin_email = _admin(request)
    changed = [name for name, val in (
        ("enabled", body.enabled),
        ("scribe_model", body.scribe_model),
        ("max_scribe_minutes_per_user_per_day", body.max_scribe_minutes_per_user_per_day),
        ("max_scribe_minutes_global_per_day", body.max_scribe_minutes_global_per_day),
        ("alert_cooldown_hours", body.alert_cooldown_hours),
        ("standard_name", body.standard_name),
        ("pro_name", body.pro_name),
    ) if val is not None]
    if body.api_key:
        changed.append("api_key replaced")
    if body.clear_api_key:
        changed.append("api_key cleared")
    try:
        result = hybrid_mod.set_settings(body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "scribe_settings_updated",
        f"Scribe settings updated ({', '.join(changed) or 'nothing'}).",
        admin_email)
    return result


@router.post("/api/admin/scribe/test")
def admin_test_scribe(request: Request) -> dict:
    """Test the stored Scribe key against the balance endpoint
    (admin only, audited). No transcription is run, so no credits
    are spent. The response never contains the key."""
    admin_email = _admin(request)
    result = hybrid_mod.test_connection()
    admin_audit_mod.log_admin_event(
        "scribe_test",
        f"Scribe connection test: {'ok' if result.get('ok') else 'failed'}.",
        admin_email)
    return result


@router.get("/api/admin/scribe/usage")
def admin_get_scribe_usage(request: Request) -> dict:
    """Today's Scribe usage: per-user minutes, global minutes, caps
    and recent low-credit / failure alerts (admin only)."""
    _admin(request)
    return hybrid_mod.get_usage_summary()
