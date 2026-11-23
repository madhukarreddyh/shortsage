"""Admin feature flags for ShortSage (Phase 6 — server-only kill switches).

One switch per major feature. When a flag is OFF the matching
endpoints answer 503 with a plain message (never a silent failure)
and the frontend hides or disables the action (GET /api/flags is
public so the UI can do that without an admin token).

Storage: ``backend/data/feature_flags.json`` (env override
``SHORTSAGE_FLAGS_DATA_DIR`` — the None-aware form). All flags
default ON. Only an admin can flip them (PATCH /api/admin/flags).
"""
import json
import os
import threading
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_FLAGS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "feature_flags.json"

FLAGS = ("uploads", "analysis", "rendering", "publishing", "signups",
         "virality", "word_captions", "clip_cleaning", "youtube_autopost",
         "instagram_autopost", "facebook_autopost", "tiktok_autopost",
         "scheduler")

FLAG_MESSAGES = {
    "uploads": "Uploads are temporarily turned off by the admin. Try again later.",
    "analysis": "Video analysis is temporarily turned off by the admin. Try again later.",
    "rendering": "Rendering is temporarily turned off by the admin. Try again later.",
    "publishing": "Publishing is temporarily turned off by the admin. Try again later.",
    "signups": "New signups are temporarily turned off by the admin. Try again later.",
    "virality": "Virality scores are temporarily turned off by the admin.",
    "word_captions": "Animated word-highlight captions are temporarily turned off by the admin.",
    "clip_cleaning": "Clip cleaning (silence and filler removal) is temporarily turned off by the admin.",
    "youtube_autopost": "YouTube auto-post is temporarily turned off by the admin.",
    "instagram_autopost": "Instagram auto-post is temporarily turned off by the admin.",
    "facebook_autopost": "Facebook auto-post is temporarily turned off by the admin.",
    "tiktok_autopost": "TikTok auto-post is temporarily turned off by the admin.",
    "scheduler": "Scheduling posts is temporarily turned off by the admin.",
}

_LOCK = threading.RLock()


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("flags"), dict):
                return {name: bool(data["flags"].get(name, True)) for name in FLAGS}
        except (json.JSONDecodeError, OSError):
            pass
    return {name: True for name in FLAGS}


def _save(flags: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"flags": {name: bool(flags.get(name, True)) for name in FLAGS}}, f, indent=2)
    os.replace(tmp, STORE_PATH)


def all_flags() -> dict:
    """Current flags (missing keys default ON)."""
    with _LOCK:
        return _load()


def is_enabled(name: str) -> bool:
    if name not in FLAGS:
        raise ValueError(f"Unknown feature flag: {name}.")
    with _LOCK:
        return bool(_load().get(name, True))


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
