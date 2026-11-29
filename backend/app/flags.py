"""Admin feature flags for ShortSage (Phase 6 — server-only kill switches).

One switch per major feature. When a flag is OFF the matching
endpoints answer 503 with a plain message (never a silent failure)
and the frontend hides or disables the action (GET /api/flags is
public so the UI can do that without an admin token).

Storage: ``backend/data/feature_flags.json`` (env override
``SHORTSAGE_FLAGS_DATA_DIR`` — the None-aware form). All flags
default ON — EXCEPT ``phone_verification``, which defaults OFF
(the phone-OTP gate must be opt-in: an admin enables it only once
an SMS provider is configured). Only an admin can flip them
(PATCH /api/admin/flags).
"""
import json
import os
import threading
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_FLAGS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "feature_flags.json"

FLAGS = ("uploads", "analysis", "rendering", "publishing", "signups",
         "virality", "word_captions", "clip_cleaning", "auto_edit", "speech_enhancement", "youtube_autopost",
         "instagram_autopost", "facebook_autopost", "tiktok_autopost",
         "scheduler", "translation", "broll", "media_library", "phone_verification",
         "public_api_enabled", "pro_wait")

# Per-flag defaults. Everything defaults ON except phone_verification:
# the phone-OTP signup gate is OFF until an admin configures an SMS
# provider and flips it on (see phone_verification.py).
FLAG_DEFAULTS = {"phone_verification": False, "public_api_enabled": False}

FLAG_MESSAGES = {
    "uploads": "Uploads are temporarily turned off by the admin. Try again later.",
    "analysis": "Video analysis is temporarily turned off by the admin. Try again later.",
    "rendering": "Rendering is temporarily turned off by the admin. Try again later.",
    "publishing": "Publishing is temporarily turned off by the admin. Try again later.",
    "signups": "New signups are temporarily turned off by the admin. Try again later.",
    "virality": "Virality scores are temporarily turned off by the admin.",
    "word_captions": "Animated word-highlight captions are temporarily turned off by the admin.",
    "clip_cleaning": "Clip cleaning (silence and filler removal) is temporarily turned off by the admin.",
    "auto_edit": "Auto-edit (whole-video silence and filler removal) is temporarily turned off by the admin.",
    "speech_enhancement": "Speech enhancement is temporarily turned off by the admin.",
    "youtube_autopost": "YouTube auto-post is temporarily turned off by the admin.",
    "instagram_autopost": "Instagram auto-post is temporarily turned off by the admin.",
    "facebook_autopost": "Facebook auto-post is temporarily turned off by the admin.",
    "tiktok_autopost": "TikTok auto-post is temporarily turned off by the admin.",
    "scheduler": "Scheduling posts is temporarily turned off by the admin.",
    "translation": "Caption translation is temporarily turned off by the admin.",
    "broll": "Stock B-roll is temporarily turned off by the admin.",
    "media_library": "The media library (music, sound effects and motion graphics) is temporarily turned off by the admin.",
    "phone_verification": "Phone verification is turned off by the admin.",
    "public_api_enabled": "The Public API is turned off by the admin.",
    "pro_wait": "Waiting for ShortSage Pro is temporarily turned off by the admin.",
}

_LOCK = threading.RLock()


def _default(name: str) -> bool:
    """The default for a flag that has never been set explicitly."""
    return FLAG_DEFAULTS.get(name, True)


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("flags"), dict):
                return {name: bool(data["flags"].get(name, _default(name))) for name in FLAGS}
        except (json.JSONDecodeError, OSError):
            pass
    return {name: _default(name) for name in FLAGS}


def _save(flags: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"flags": {name: bool(flags.get(name, _default(name))) for name in FLAGS}}, f, indent=2)
    os.replace(tmp, STORE_PATH)


def all_flags() -> dict:
    """Current flags (missing keys default ON, except
    phone_verification which defaults OFF)."""
    with _LOCK:
        return _load()


def is_enabled(name: str) -> bool:
    if name not in FLAGS:
        raise ValueError(f"Unknown feature flag: {name}.")
    with _LOCK:
        return bool(_load().get(name, _default(name)))


def set_flags(patch: dict) -> dict:
    """Flip one or more flags. Unknown flag names raise ValueError.
    Returns the new flag state."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Provide at least one flag to change.")
    unknown = sorted(set(patch) - set(FLAGS))
    if unknown:
        raise ValueError(f"Unknown feature flag(s): {', '.join(unknown)}.")
    with _LOCK:
        flags = _load()
        for name, value in patch.items():
            flags[name] = bool(value)
        _save(flags)
        return dict(flags)


def require(name: str) -> None:
    """Raise ValueError with the plain off-message when a flag is
    OFF. The API maps this to 503 (service unavailable)."""
    if not is_enabled(name):
        raise ValueError(FLAG_MESSAGES.get(name, f"{name} is temporarily turned off by the admin."))
