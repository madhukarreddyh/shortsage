"""Admin settings for Phase 2: YouTube auto-post + clip cleaning.

One JSON store (backend/data/publish_settings.json, env override
SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR), admin-only writes, every
change audited by the caller. All values have safe defaults, so a
missing store behaves exactly like the defaults.

- youtube_audit_status: "pending" (default — the app is in Google
  testing mode, uploads may be forced private) or "approved".
- youtube_daily_quota_units: central YouTube API budget per day
  (default 10000, Google's default daily quota). videos.insert costs
  1600 units.
- youtube_max_uploads_per_user_per_day: per-user cap (default 5).
- youtube_auto_post_enabled: the kill switch for YouTube auto-post
  (default True). OFF rejects new publish jobs; queued jobs wait.
- silence_threshold_db / silence_min_seconds / silence_padding_seconds:
  silencedetect defaults (-35 dB, 0.7 s, keep 0.25 s at each cut).
- max_remove_share: never remove more than this share of a clip
  (default 0.35).
- min_clip_seconds: a cleaned clip shorter than this warns the user
  (default 5.0).

Phase 3 — Instagram / Facebook / TikTok publishing + scheduler:
- instagram_review_status / facebook_review_status: "pending"
  (default — the Meta app is in testing mode, only app-role accounts
  can connect) or "approved".
- tiktok_audit_status: "pending" (default — unaudited clients are
  forced private) or "approved".
- instagram_auto_post_enabled / facebook_auto_post_enabled /
  tiktok_auto_post_enabled: per-platform kill switches (default True).
- instagram_daily_budget_posts / facebook_daily_budget_posts /
  tiktok_daily_budget_posts: central daily post budgets per platform
  (defaults 50 / 30 / 15 — Meta's and TikTok's published caps).
- instagram_max_uploads_per_user_per_day / facebook_... / tiktok_...:
  per-user daily caps (default 5 each).
- scheduler_enabled: the global scheduler kill switch (default True).
- signed_url_ttl_minutes: how long an Instagram signed media URL
  lives (default 60, the spec's 15-60 min window).
- max_scheduled_posts_default: per-user scheduled-post cap when the
  plan has no value (default 10).
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_PUBLISH_SETTINGS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "publish_settings.json"

_DEFAULTS: dict = {
    "youtube_audit_status": "pending",
    "youtube_daily_quota_units": 10000,
    "youtube_max_uploads_per_user_per_day": 5,
    "youtube_auto_post_enabled": True,
    "silence_threshold_db": -35,
    "silence_min_seconds": 0.7,
    "silence_padding_seconds": 0.25,
    "max_remove_share": 0.35,
    "min_clip_seconds": 5.0,
    # Phase 3 — per-platform review/audit status, kill switches,
    # daily budgets (posts, not quota units) and per-user daily caps.
    "instagram_review_status": "pending",
    "facebook_review_status": "pending",
    "tiktok_audit_status": "pending",
    "instagram_auto_post_enabled": True,
    "facebook_auto_post_enabled": True,
    "tiktok_auto_post_enabled": True,
    "instagram_daily_budget_posts": 50,
    "facebook_daily_budget_posts": 30,
    "tiktok_daily_budget_posts": 15,
    "instagram_max_uploads_per_user_per_day": 5,
    "facebook_max_uploads_per_user_per_day": 5,
    "tiktok_max_uploads_per_user_per_day": 5,
    "scheduler_enabled": True,
    "signed_url_ttl_minutes": 60,
    "max_scheduled_posts_default": 10,
}

_LOCK = threading.RLock()

# videos.insert costs 1600 quota units (YouTube Data API v3).
YOUTUBE_UPLOAD_QUOTA_COST = 1600


def _load_raw() -> dict:
    merged = dict(_DEFAULTS)
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for key, value in data.items():
                    if key in _DEFAULTS:
                        merged[key] = value
        except (json.JSONDecodeError, OSError):
            pass
    return merged


def _save_raw(settings: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: settings[k] for k in _DEFAULTS}, f, indent=2)
    os.replace(tmp, STORE_PATH)


def get_settings() -> dict:
    """Current settings (defaults for anything missing)."""
    with _LOCK:
        return _load_raw()


def get(key: str):
    return _load_raw().get(key, _DEFAULTS.get(key))


def update_settings(patch: dict) -> dict:
    """Apply an admin patch. Unknown keys and out-of-range values
    raise ValueError (the API maps it to 422). Returns the new
    settings."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Provide at least one setting to change.")
    unknown = sorted(set(patch) - set(_DEFAULTS))
    if unknown:
        raise ValueError(f"Unknown setting(s): {', '.join(unknown)}.")
    with _LOCK:
        settings = _load_raw()
        for key, value in patch.items():
            if key == "youtube_audit_status":
                if value not in ("pending", "approved"):
                    raise ValueError("youtube_audit_status must be 'pending' or 'approved'.")
                settings[key] = value
            elif key in ("instagram_review_status", "facebook_review_status",
                         "tiktok_audit_status"):
                if value not in ("pending", "approved"):
                    raise ValueError(f"{key} must be 'pending' or 'approved'.")
                settings[key] = value
            elif key == "youtube_auto_post_enabled":
                if not isinstance(value, bool):
                    raise ValueError("youtube_auto_post_enabled must be true or false.")
                settings[key] = value
            elif key in ("instagram_auto_post_enabled", "facebook_auto_post_enabled",
                         "tiktok_auto_post_enabled", "scheduler_enabled"):
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be true or false.")
                settings[key] = value
            elif key in ("youtube_daily_quota_units", "youtube_max_uploads_per_user_per_day"):
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"{key} must be a whole number of 0 or more.")
                if key == "youtube_daily_quota_units" and value > 1_000_000:
                    raise ValueError("youtube_daily_quota_units is unrealistically large (max 1000000).")
                settings[key] = value
            elif key in ("instagram_daily_budget_posts", "facebook_daily_budget_posts",
                         "tiktok_daily_budget_posts",
                         "instagram_max_uploads_per_user_per_day",
                         "facebook_max_uploads_per_user_per_day",
                         "tiktok_max_uploads_per_user_per_day",
                         "max_scheduled_posts_default"):
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"{key} must be a whole number of 0 or more.")
                settings[key] = value
            elif key == "signed_url_ttl_minutes":
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError("signed_url_ttl_minutes must be a whole number of minutes.")
                if not 15 <= value <= 60:
                    raise ValueError("signed_url_ttl_minutes must be between 15 and 60 minutes.")
                settings[key] = value
            elif key in ("silence_threshold_db",):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("silence_threshold_db must be a number.")
                if not -80 <= float(value) <= 0:
                    raise ValueError("silence_threshold_db must be between -80 and 0 dB.")
                settings[key] = float(value)
            elif key in ("silence_min_seconds", "silence_padding_seconds", "min_clip_seconds"):
                if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) < 0:
                    raise ValueError(f"{key} must be a number of 0 or more.")
                if key == "silence_min_seconds" and float(value) > 10:
                    raise ValueError("silence_min_seconds must be at most 10 seconds.")
                if key == "silence_padding_seconds" and float(value) > 1:
                    raise ValueError("silence_padding_seconds must be at most 1 second.")
                settings[key] = float(value)
            elif key == "max_remove_share":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("max_remove_share must be a number.")
                if not 0 < float(value) <= 0.9:
                    raise ValueError("max_remove_share must be more than 0 and at most 0.9.")
                settings[key] = float(value)
        _save_raw(settings)
    return dict(settings)
