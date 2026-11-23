"""Billing display settings — admin-editable, stored in the shared
backend/data/admin_settings.json under the "billing" section (the
same file auth_methods / support use). No secrets here — only
display text.

- gst_mode: "included" (default) or "extra". The pricing pages and
  the order summary show "GST included" or "GST extra" from this
  setting — never a hardcoded GST line. The admin changes it from
  /handrika/payments (PATCH /api/admin/billing/settings, audit-logged).
"""
import json
import os
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)

GST_MODES = ("included", "extra")
_DEFAULTS = {"gst_mode": "included"}


def _load_all() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_all(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def get_billing_settings() -> dict:
    """The billing section merged over defaults."""
    section = _load_all().get("billing") or {}
    return {**_DEFAULTS, **{k: v for k, v in section.items() if k in _DEFAULTS}}


def get_gst_text() -> str:
    """The GST line the pricing pages and order summary show."""
    return "GST included" if get_billing_settings()["gst_mode"] == "included" else "GST extra"


def set_billing_settings(updates: dict) -> dict:
    """Set billing display settings. gst_mode must be "included" or
    "extra" — anything else is a ValueError (the endpoint answers
    422). Returns the merged settings."""
    merged = get_billing_settings()
    if "gst_mode" in updates and updates["gst_mode"] is not None:
        mode = str(updates["gst_mode"]).strip().lower()
        if mode not in GST_MODES:
            raise ValueError('gst_mode must be "included" or "extra".')
        merged["gst_mode"] = mode
    data = _load_all()
    data["billing"] = merged
    _save_all(data)
    return dict(merged)
