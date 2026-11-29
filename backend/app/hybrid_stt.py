"""Hybrid speech-to-text for ShortSage (Step 2, 2026-11-25).

Free users get local Whisper tiny on our VPS; paid users (Creator /
Studio Pro / Business) get ElevenLabs Scribe via API (100
languages, fast, priority). All plans include ALL languages — no
language is ever refused for any plan (user decision 2026-11-25,
supersedes the old free-tier gate of 14 Indian languages +
English).

Routing (server-side only — the frontend never decides):
- Plan is resolved server-side via subscriptions.effective_plan()
  (never from a client-sent slug).
- The user picks a transcription quality with the analyze request
  (``transcription_quality`` "standard" | "pro", user-facing names
  "ShortSage Lite" / "ShortSage Pro" — provider/model names
  never leak to the user). Defaults: paid -> Pro, free -> Lite.
  The display names are admin-editable (``get_quality_names`` /
  ``set_quality_names``); the old "Standard" name must not appear
  anywhere user-facing.
- Free (starter) + Standard -> Whisper tiny, always.
- Free + Pro -> ONE taste video: the first video on which the user
  explicitly picks Pro uses Scribe; the taste is consumed ONLY
  when that Scribe transcription completes successfully (see
  ``scribe_taste_used`` below). After the taste is used, Pro is
  locked for free users — picking it raises
  ``ProUpgradeRequiredError`` (the API maps it to 402 with an
  upgrade prompt). It is never spent automatically: a free user
  who never picks Pro keeps the taste.
- Paid -> Scribe when it is enabled AND a key is configured AND the
  cost caps allow it; otherwise Whisper, with the reason recorded
  on the result (``fallback_reason``) so the analysis record says
  honestly which engine did the work. Paid + Standard uses Whisper.

All languages, all plans (user decision 2026-11-25):
- Every plan includes every transcription language — there is NO
  language gate. A forced language is never refused for language
  on any plan, and an auto-detected language is never refused
  after the decode either. (This supersedes the old free-tier
  gate: 14 Indian languages + English only.)
- Low-confidence detection is still guarded, but as a PROMPT, not
  a refusal: analysis.py flags the transcript
  ``needs_language_choice`` so the user picks the real language
  and re-runs (see the language-confidence guard in
  transcription_settings.py).

Scribe key (server-side only):
- From ``ELEVENLABS_API_KEY`` / ``SHORTSAGE_SCRIBE_API_KEY`` env,
  else the admin-stored key in ``backend/data/scribe_settings.json``
  (0600), Fernet-encrypted at rest (the connections.py
  encrypt_token/decrypt_token pattern, same as phone_verification).
  The key is NEVER returned by any API, NEVER logged, and only a
  masked hint (last 4 chars) is ever shown to an admin. No key is
  hardcoded or shipped.

Balance + fallback:
- Scribe API calls are billed per audio hour in dollars
  ($0.20/hr batch) with included plan hours — they do NOT draw
  from the subscription endpoint's character allowance, which is
  the text-to-speech meter. There is NO character-based low-credit
  gate: a real Scribe call succeeded live on 2026-11-27 with 292
  characters left while the old character-based guard said "low"
  and blocked every Pro job. The only definitive low-balance
  signal is a 402 / insufficient-credits answer from the STT call
  itself, which records an alert and falls back to Whisper.
  ``fetch_character_allowance`` reports the remaining characters
  for the admin page only — it never blocks a job.
- ANY Scribe failure (network error, 4xx/5xx, unreadable reply,
  timeout) falls back to Whisper — transcription never hard-fails
  because the paid provider is down.
- ANY Scribe failure (network error, 4xx/5xx, unreadable reply,
  timeout) falls back to Whisper — transcription never hard-fails
  because the paid provider is down.

Cost caps (admin-configurable, enforced server-side):
- ``max_scribe_minutes_per_user_per_day`` (default 120) and
  ``max_scribe_minutes_global_per_day`` (default 600). A job that
  would exceed a cap uses Whisper instead (``fallback_reason``
  "cap") — it is never refused outright. Usage is recorded per
  user per day in ``backend/data/scribe_usage.json``.

Weekly minutes pool:
- Scribe minutes are NOT a separate pool. The analysis job's
  weekly-minutes reserve (usage_limits.check_and_reserve, taken at
  analyze time) already charges the video's minutes against the
  SAME weekly pool whatever engine transcribes it; this module
  only records the Scribe share of those minutes for cost/cap
  accounting. A Scribe transcription never bypasses the weekly
  limit.

Test hook: ``SHORTSAGE_SCRIBE_API_URL`` overrides the ElevenLabs
base URL (tests point it at a fake local HTTP server — no real
Scribe calls, no real charges). ``SHORTSAGE_SCRIBE_DATA_DIR``
redirects the settings/usage stores to an isolated temp dir.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import connections as connections_mod

logger = logging.getLogger("shortsage.hybrid_stt")

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_SCRIBE_DATA_DIR")
if _DATA_DIR_ENV:
    DATA_DIR = Path(_DATA_DIR_ENV)
elif any(k.startswith("SHORTSAGE_") and k.endswith("_DATA_DIR") for k in os.environ):
    # Test server: suites isolate every store with SHORTSAGE_*_DATA_DIR
    # overrides pointing at temp dirs. If any such override is set but
    # the scribe one is missing, the server would otherwise read the
    # LIVE backend/data/scribe_settings.json — which holds the user's
    # real ElevenLabs key (seen 2026-11-25: a test server read it and
    # fired a live low-credit alert). A test server must never touch
    # live scribe settings, so use a throwaway dir instead.
    DATA_DIR = Path(tempfile.mkdtemp(prefix="scribe_test_"))
else:
    DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = DATA_DIR / "scribe_settings.json"
USAGE_PATH = DATA_DIR / "scribe_usage.json"

DEFAULT_BASE_URL = "https://api.elevenlabs.io/v1"
# Scribe v3 (user order 2026-11-27): the current model. Admin-configurable
# via the scribe_model setting (/handrika/scribe) — never hardcoded
# anywhere else. v2 stays as the automatic fallback, retried once when
# the configured model errors (same price $0.20/hr, same endpoint,
# same request shape), before the pipeline falls back to Whisper.
SCRIBE_MODEL = "scribe_v3"
SCRIBE_FALLBACK_MODEL = "scribe_v2"
SCRIBE_MODELS = (SCRIBE_MODEL, SCRIBE_FALLBACK_MODEL)
# ElevenLabs speech-to-text limits (docs: 5 GB per file; duration is
# 10 h in one capabilities listing and 15 h in another — enforce the
# smaller 10 h, so a file the API would refuse fails honestly here
# first and falls back to Whisper instead of a confusing API error).
SCRIBE_MAX_FILE_BYTES = 5 * 1024 ** 3
SCRIBE_MAX_DURATION_SEC = 10 * 3600
# 330 credits/minute is the ElevenLabs WEBSITE Speech-to-Text tool rate
# (pricing FAQ), NOT the API rate. The Scribe API bills ₹17.60/hour in
# rupees, and live tests (2026-11-25, 30s + 60s Telugu) cost 0 credits
# from the pool. This constant is display-only in admin responses; it is
# never used for billing, caps, or the low-credit alert.
SCRIBE_CREDITS_PER_MINUTE = 330

# Paid plan slugs (server-owned plan names). Anything else — starter
# or an unknown slug — is treated as Free.
PAID_PLAN_SLUGS = frozenset({"creator", "studio-pro", "enterprise"})
FREE_PLAN_SLUGS = frozenset({"starter"})

# NOTE (user decision 2026-11-25): ALL plans include ALL languages.
# The old free-tier language set (FREE_LANGUAGES: 14 Indian
# languages + English) and its upgrade refusal
# (LanguageNotAllowedError / UPGRADE_MESSAGE) were removed with the
# gate — no language is ever refused for any plan. The full
# supported list lives in transcription_settings
# (supported_transcription_languages) and is reported by
# public_settings() as "transcription_languages" (same list for
# every plan).
DEFAULT_SETTINGS = {
    "enabled": True,
    "scribe_model": SCRIBE_MODEL,
    "max_scribe_minutes_per_user_per_day": 120,
    "max_scribe_minutes_global_per_day": 600,
    "alert_cooldown_hours": 24,
}


# User-facing, provider-free: the picker calls the engines
# "ShortSage Lite" and "ShortSage Pro" — this message must never
# name the provider or model behind Pro. The Pro name is dynamic
# (an admin rename must not leave a stale name in user-facing
# copy), so the message is built by pro_upgrade_message() below.
def pro_upgrade_message() -> str:
    """The 402 upgrade message, using the CURRENT Pro display name.
    Provider-free by construction: the name itself is validated to
    never contain a provider/model name."""
    pro = get_quality_names()[QUALITY_PRO]
    return (
        f"{pro} transcription is a premium feature. Free accounts "
        "can try it on one video — you have already used that trial. "
        f"Upgrade to use {pro} on every video."
    )


class ProUpgradeRequiredError(ValueError):
    """A Free user picked Pro quality after already using their one
    Pro trial video. The API maps this to 402 with the upgrade
    prompt (never to a silent Whisper fallback — the user explicitly
    asked for Pro, so quietly giving them Standard would be a lie)."""


# Transcription quality picker — display names (user decision
# 2026-11-25 ~15:42 IST, LOCKED): the free engine is "ShortSage
# Lite", the premium engine is "ShortSage Pro". The old "Standard"
# name must not appear anywhere user-facing. The keys ("standard"/"pro")
# are internal; the display names are admin-editable (server-side,
# audited) and the picker reads them from the server. The server
# resolves the default: paid -> "pro", free -> "standard". Unknown
# values raise ValueError (422) — never silently treated as either
# engine.
QUALITY_STANDARD = "standard"
QUALITY_PRO = "pro"
QUALITIES = (QUALITY_STANDARD, QUALITY_PRO)

DEFAULT_QUALITY_NAMES = {
    QUALITY_STANDARD: "ShortSage Lite",
    QUALITY_PRO: "ShortSage Pro",
}
QUALITY_NAME_MAX_LEN = 40
# Provider + model names the branding rule forbids anywhere the user
# can see — rejected as substrings, any casing, in an admin-entered
# quality name too.
BANNED_QUALITY_NAME_TOKENS = (
    "scribe", "elevenlabs", "whisper", "gemini", "openai", "gpt",
    "claude", "faster-whisper", "tiny", "small", "medium", "large",
    "turbo",
)


def validate_quality_name(name, which: str) -> str:
    """Validate one admin-entered picker display name. Returns the
    stripped name. Raises ValueError (the API maps it to 422) when
    empty, over 40 characters, or naming an AI provider/model
    (substring, any casing)."""
    text = str(name or "").strip()
    if not text:
        raise ValueError(f"The {which} quality name cannot be empty.")
    if len(text) > QUALITY_NAME_MAX_LEN:
        raise ValueError(
            f"The {which} quality name must be {QUALITY_NAME_MAX_LEN} "
            "characters or fewer.")
    lowered = text.lower()
    for token in BANNED_QUALITY_NAME_TOKENS:
        if token in lowered:
            raise ValueError(
                f"The {which} quality name must not name an AI provider or model.")
    return text


def get_quality_names() -> dict:
    """Current picker display names, server-side. Stored names win;
    anything missing or invalid falls back to the locked defaults,
    so the picker never renders blank or a provider name."""
    stored = _load_settings_raw().get("quality_names") or {}
    names = dict(DEFAULT_QUALITY_NAMES)
    if isinstance(stored, dict):
        for key in QUALITIES:
            raw = stored.get(key)
            if isinstance(raw, str):
                try:
                    names[key] = validate_quality_name(raw, key)
                except ValueError:
                    pass  # stored junk predates validation — default wins
    return names


def _merge_quality_names(stored: dict, standard=None, pro=None) -> dict:
    """Validate + merge one or both picker names into a settings
    dict (in place). Raises ValueError on a bad name; the caller
    saves the dict. ``None`` means 'leave that name unchanged'."""
    names = stored.get("quality_names") or {}
    if not isinstance(names, dict):
        names = {}
    if standard is not None:
        names[QUALITY_STANDARD] = validate_quality_name(standard, "standard")
    if pro is not None:
        names[QUALITY_PRO] = validate_quality_name(pro, "pro")
    stored["quality_names"] = names
    return stored


def set_quality_names(standard=None, pro=None) -> dict:
    """Admin rename of one or both picker display names (validated).
    Persists into the Scribe settings store and returns the new
    names. A failed validation raises before anything is saved, so
    the old names stay."""
    stored = _load_settings_raw()
    _merge_quality_names(stored, standard=standard, pro=pro)
    _save_settings_raw(stored)
    return get_quality_names()


def normalize_quality(value: str | None) -> str | None:
    """Validate a client-sent quality choice. Returns "standard" /
    "pro", or None when nothing was sent. Raises ValueError on an
    unknown value."""
    if value is None:
        return None
    q = str(value).strip().lower()
    if q in QUALITIES:
        return q
    raise ValueError(
        f"Unknown transcription quality: {value!r}. Choose \"standard\" or \"pro\".")


def public_fallback_reason(reason: str | None) -> str | None:
    """User-facing fallback reason for the analysis record: plain
    words, no provider names. The internal code stays in logs and
    in the transcribe result — only the record users see is masked."""
    if reason is None:
        return None
    if reason.startswith("cap:"):
        return "pro_limit"
    if reason.startswith("scribe_error:"):
        return "pro_error"
    if reason in ("scribe_disabled", "scribe_not_configured", "low_credit"):
        return "pro_unavailable"
    return "standard_used"


def public_quality_label(provider: str | None, model: str | None) -> str:
    """User-facing label for the engine behind a transcript.

    The analysis record is returned to the user (dashboard + /v1
    API), so it must never name the provider or model — the picker
    vocabulary ("pro" / "standard") is all the user ever sees.
    Backend logs and admin pages keep the technical names; only
    this label is masked."""
    if provider == "scribe" or model in SCRIBE_MODELS:
        return QUALITY_PRO
    return QUALITY_STANDARD


def resolve_quality(value: str | None, email: str, plan_slug: str | None = None) -> str:
    """The effective quality for one analyze request: the explicit
    choice when sent, else Pro for paid users and Standard for free
    users. Never trusts a client-sent plan slug — the plan comes
    from the server-owned subscription."""
    q = normalize_quality(value)
    if q is not None:
        return q
    return QUALITY_PRO if is_paid_plan(resolve_plan_slug(email, plan_slug)) else QUALITY_STANDARD


def enforce_pro_allowed(email: str, quality: str, plan_slug: str | None = None) -> None:
    """Refuse a Pro analyze before it is queued when the account
    may not use Pro: a free account whose one taste video is already
    spent. Raises ProUpgradeRequiredError (the API maps it to 402).
    Paid accounts and Standard quality never raise. The worker
    enforces the same rule again at transcription time (a taste can
    be spent between queueing and running) — this early check only
    gives the fast, honest 402 instead of a queued-then-failed job."""
    if quality != QUALITY_PRO:
        return
    if is_paid_plan(resolve_plan_slug(email, plan_slug)):
        return
    if not taste_available(email):
        raise ProUpgradeRequiredError(pro_upgrade_message())


class ScribeError(ValueError):
    """Scribe could not transcribe (network, auth, rate limit,
    unreadable reply). The caller falls back to Whisper.

    ``retryable`` says whether the v2 fallback is worth trying:
    auth (401) and exhausted credits (402) will not differ by
    model, so they are not retried; transport errors, 5xx, 429
    and unreadable replies are."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


def _base_url() -> str:
    return (os.environ.get("SHORTSAGE_SCRIBE_API_URL") or DEFAULT_BASE_URL).rstrip("/")


def _today_key(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time(), tz=timezone.utc).strftime("%Y-%m-%d")


# --- Settings (Fernet-encrypted key at rest) -------------------------------

def _load_settings_raw() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {}


def _save_settings_raw(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SETTINGS_PATH)


def get_api_key() -> str | None:
    """The Scribe API key: env first, else the admin-stored
    (Fernet-encrypted) key. Never logged, never returned by an API."""
    key = (os.environ.get("ELEVENLABS_API_KEY") or os.environ.get("SHORTSAGE_SCRIBE_API_KEY") or "").strip()
    if key:
        return key
    stored = _load_settings_raw().get("api_key_enc") or ""
    if not stored:
        return None
    try:
        return connections_mod.decrypt_token(str(stored), connections_mod.DATA_DIR) or None
    except Exception:  # noqa: BLE001 — a bad record means "no key"
        return None


def get_settings() -> dict:
    """Decrypted settings for internal use (never returned by an API)."""
    stored = _load_settings_raw()
    out = dict(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        if key in stored:
            out[key] = stored[key]
    # The model is validated here, the single reader: an unknown
    # stored value (hand-edited file, old record) falls back to the
    # default instead of ever being sent to the API. The admin PATCH
    # validates strictly instead (422 on an unknown model).
    model = str(out.get("scribe_model") or "").strip().lower()
    out["scribe_model"] = model if model in SCRIBE_MODELS else SCRIBE_MODEL
    out["api_key"] = get_api_key() or ""
    out["api_key_configured"] = bool(out["api_key"])
    out["api_key_from_env"] = bool(
        (os.environ.get("ELEVENLABS_API_KEY") or os.environ.get("SHORTSAGE_SCRIBE_API_KEY") or "").strip())
    return out


def _mask(value: str, keep: int = 4) -> str:
    value = str(value or "")
    if not value:
        return ""
    if len(value) <= keep:
        return "*" * len(value)
    return "*" * (len(value) - keep) + value[-keep:]


def get_scribe_model() -> str:
    """The configured Scribe model id (admin setting, default v3).
    Never raises; unknown values fall back to the default (see
    get_settings)."""
    return str(get_settings().get("scribe_model") or SCRIBE_MODEL)


def public_settings() -> dict:
    """What the admin GET returns: flags + caps + a masked key hint
    only. The key itself is NEVER in this dict."""
    s = get_settings()
    return {
        "enabled": bool(s["enabled"]),
        "scribe_model": str(s["scribe_model"]),
        "scribe_models": list(SCRIBE_MODELS),
        "configured": bool(s["api_key_configured"]),
        "api_key_hint": _mask(s["api_key"]) if s["api_key"] else "",
        "api_key_from_env": bool(s["api_key_from_env"]),
        "max_scribe_minutes_per_user_per_day": float(s["max_scribe_minutes_per_user_per_day"]),
        "max_scribe_minutes_global_per_day": float(s["max_scribe_minutes_global_per_day"]),
        "alert_cooldown_hours": float(s["alert_cooldown_hours"]),
        "credits_per_minute": SCRIBE_CREDITS_PER_MINUTE,
        # All plans include ALL languages (user decision 2026-11-25):
        # the same full supported list for every plan, never a
        # restricted subset. "free_languages" is kept as a
        # compatibility alias with the SAME full list — the old
        # 15-code free-only subset is gone.
        "transcription_languages": all_transcription_languages(),
        "free_languages": all_transcription_languages(),
        "paid_plans": sorted(PAID_PLAN_SLUGS),
        "standard_name": get_quality_names()[QUALITY_STANDARD],
        "pro_name": get_quality_names()[QUALITY_PRO],
    }


def set_settings(patch: dict) -> dict:
    """Admin PATCH: merge the given fields. The key is
    Fernet-encrypted at rest. Returns the public view (never the key)."""
    if not isinstance(patch, dict):
        raise ValueError("Provide the settings to change.")
    stored = _load_settings_raw()
    if patch.get("enabled") is not None:
        stored["enabled"] = bool(patch["enabled"])
    if patch.get("scribe_model") is not None:
        model = str(patch["scribe_model"]).strip().lower()
        if model not in SCRIBE_MODELS:
            raise ValueError(
                f"Unknown Scribe model: {patch['scribe_model']!r}. "
                f"Choose one of: {', '.join(SCRIBE_MODELS)}.")
        stored["scribe_model"] = model
    if patch.get("api_key"):
        key = str(patch["api_key"]).strip()
        if not key:
            raise ValueError("API key cannot be empty.")
        stored["api_key_enc"] = connections_mod.encrypt_token(key, connections_mod.DATA_DIR)
    if patch.get("clear_api_key"):
        stored.pop("api_key_enc", None)
    for field in ("max_scribe_minutes_per_user_per_day", "max_scribe_minutes_global_per_day",
                  "alert_cooldown_hours"):
        if patch.get(field) is not None:
            try:
                value = float(patch[field])
            except (TypeError, ValueError):
                raise ValueError(f"{field} must be a number.") from None
            if value < 0:
                raise ValueError(f"{field} cannot be negative.")
            stored[field] = value
    if patch.get("standard_name") is not None or patch.get("pro_name") is not None:
        _merge_quality_names(stored, standard=patch.get("standard_name"),
                             pro=patch.get("pro_name"))
    _save_settings_raw(stored)
    return public_settings()


def is_configured() -> bool:
    """True when Scribe is enabled AND a key is available."""
    s = get_settings()
    return bool(s["enabled"]) and bool(s["api_key_configured"])


# --- Plan + language gate ---------------------------------------------------

def resolve_plan_slug(email: str, plan_slug: str | None = None) -> str:
    """The user's server-owned plan slug. A caller-supplied slug is
    only a hint for tests — the server-owned subscription wins
    whenever an email is given."""
    if email:
        try:
            from . import subscriptions as subscriptions_mod

            return str(subscriptions_mod.effective_plan(email).slug)
        except Exception:  # noqa: BLE001 — fall through to the hint
            pass
    return str(plan_slug or "starter")


def is_paid_plan(plan_slug: str | None) -> bool:
    return str(plan_slug or "").strip().lower() in PAID_PLAN_SLUGS


def all_transcription_languages() -> list[str]:
    """The full supported transcription language list — the same
    list for EVERY plan (user decision 2026-11-25: all plans
    include all languages). All 100 Scribe languages (user decision
    2026-11-26, point 3 — supersedes the old 26-code caption
    registry list); the registry fallback (en/hi/te) applies when
    the list cannot be read."""
    try:
        from . import transcription_settings as _ts

        return list(_ts.supported_transcription_languages())
    except Exception:  # noqa: BLE001 — the settings view must never break
        return ["en", "hi", "te"]


def check_language_allowed(email: str, language: str | None, plan_slug: str | None = None) -> str:
    """FORCED-language check — now a pass-through. All plans include
    all languages (user decision 2026-11-25), so a forced language
    is NEVER refused for language on any plan. Kept (same
    signature, returns the resolved plan slug) so existing callers
    need no change; the old LanguageNotAllowedError refusal is
    gone. ``None`` (auto-detect) passes through as before."""
    return resolve_plan_slug(email, plan_slug)


def check_detected_language(email: str, detected: str | None, plan_slug: str | None = None) -> str:
    """AUTO-DETECTED-language check — now a pass-through. All plans
    include all languages (user decision 2026-11-25), so a detected
    language is NEVER refused for language on any plan. Kept (same
    signature, returns the resolved plan slug) so existing callers
    need no change. Low-confidence detection is a separate quality
    guard, not a refusal: analysis.py flags the transcript
    ``needs_language_choice`` so the user picks the language and
    re-runs."""
    return resolve_plan_slug(email, plan_slug)


# --- Usage / caps / alerts ---------------------------------------------------

def _empty_usage() -> dict:
    return {"daily": {}, "alerts": []}


def _load_usage() -> dict:
    try:
        with open(USAGE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            store = _empty_usage()
            store.update(data)
            return store
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return _empty_usage()


def _save_usage(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = USAGE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, USAGE_PATH)


def _day_record(store: dict, day: str) -> dict:
    return store.setdefault("daily", {}).setdefault(day, {"users": {}, "global_minutes": 0.0})


def scribe_minutes_today(email: str, day: str | None = None) -> tuple[float, float]:
    """(this user's Scribe minutes today, all users' Scribe minutes today)."""
    email = (email or "").strip().lower()
    store = _load_usage()
    rec = (store.get("daily") or {}).get(day or _today_key()) or {}
    users = rec.get("users") or {}
    return round(float(users.get(email, 0) or 0), 2), round(float(rec.get("global_minutes", 0) or 0), 2)


def check_caps(email: str, minutes: float, settings: dict | None = None) -> tuple[bool, str]:
    """True when a Scribe job of ``minutes`` fits both caps. Returns
    (ok, reason) — reason is "" when ok, else the cap that blocks."""
    settings = settings or get_settings()
    user_today, global_today = scribe_minutes_today(email)
    per_user = float(settings["max_scribe_minutes_per_user_per_day"])
    glob = float(settings["max_scribe_minutes_global_per_day"])
    if per_user >= 0 and user_today + float(minutes) > per_user + 1e-9:
        return False, f"per-user daily Scribe cap ({per_user:g} min) reached"
    if glob >= 0 and global_today + float(minutes) > glob + 1e-9:
        return False, f"global daily Scribe cap ({glob:g} min) reached"
    return True, ""


def record_scribe_minutes(email: str, minutes: float, day: str | None = None) -> dict:
    """Record a successful Scribe transcription's minutes (cost/cap
    accounting only — the weekly pool was already charged by the
    analysis job's reserve). Returns today's totals."""
    email = (email or "").strip().lower()
    minutes = round(max(0.0, float(minutes)), 2)
    store = _load_usage()
    rec = _day_record(store, day or _today_key())
    users = rec.setdefault("users", {})
    users[email] = round(float(users.get(email, 0) or 0) + minutes, 2)
    rec["global_minutes"] = round(float(rec.get("global_minutes", 0) or 0) + minutes, 2)
    # Prune days older than 30 days so the file stays small.
    cutoff = _today_key(time.time() - 30 * 86400)
    for day_key in list(store.get("daily", {})):
        if day_key < cutoff:
            store["daily"].pop(day_key, None)
    store["alerts"] = list(store.get("alerts") or [])[-100:]
    _save_usage(store)
    return {"user_minutes_today": users[email], "global_minutes_today": rec["global_minutes"]}


# --- Free Pro taste: exactly one Scribe video per free account --------
# The picker (not the server) offers "ShortSage Pro" to free users;
# the taste is the one Pro video a free account gets. Server-side
# flag, keyed by account email, in the same usage store
# (``scribe_usage.json``) as the Scribe minutes — never anything
# from the client. Consumed ONLY when a Scribe transcription
# completes SUCCESSFULLY for a free user: unconfigured key, Scribe
# error, cap hit, or low balance all fall back to Whisper WITHOUT
# consuming it — the user never got the benefit, so their next Pro
# pick retries Scribe. (There is no language-gate refusal any
# more — all plans include all languages, user decision
# 2026-11-25.) Paid users never touch this flag (Pro is unlimited
# for them).

def taste_used(email: str) -> bool:
    """Has this account already used its one free Pro video?"""
    email = (email or "").strip().lower()
    if not email:
        return False
    return bool((_load_usage().get("scribe_taste_used") or {}).get(email))


def taste_available(email: str) -> bool:
    """May this free account still use its one Pro video?"""
    return not taste_used(email)


def consume_taste(email: str) -> dict:
    """Record that this account's one free Pro video completed
    successfully. Returns the stored record."""
    email = (email or "").strip().lower()
    store = _load_usage()
    used = store.setdefault("scribe_taste_used", {})
    record = {"used_at": datetime.now(timezone.utc).isoformat()}
    used[email] = record
    _save_usage(store)
    return record


def taste_users() -> list[str]:
    """Accounts that have used their free Pro video (admin view)."""
    return sorted((_load_usage().get("scribe_taste_used") or {}).keys())


def record_alert(kind: str, detail: str) -> dict | None:
    """Record a low-credit / Scribe alert (at most one per kind per
    cooldown window). Returns the alert, or None when the cooldown
    suppressed a repeat. Details never contain the API key."""
    settings = get_settings()
    cooldown_sec = float(settings.get("alert_cooldown_hours") or 24) * 3600
    now = int(time.time())
    store = _load_usage()
    alerts = store.setdefault("alerts", [])
    for alert in reversed(alerts):
        if alert.get("kind") == kind and now - int(alert.get("ts", 0)) < cooldown_sec:
            return None
    alert = {"ts": now, "kind": kind, "detail": str(detail)[:500],
             "at": datetime.now(timezone.utc).isoformat()}
    alerts.append(alert)
    store["alerts"] = alerts[-100:]
    _save_usage(store)
    logger.warning("Scribe alert (%s): %s", kind, detail)
    return alert


def get_alerts(limit: int = 20) -> list[dict]:
    return list(reversed(_load_usage().get("alerts") or []))[: max(1, min(limit, 100))]


def get_usage_summary() -> dict:
    """Today's Scribe usage for the admin page: per-user minutes,
    global minutes, caps, and recent alerts."""
    settings = get_settings()
    user_today, global_today = scribe_minutes_today("")
    store = _load_usage()
    rec = (store.get("daily") or {}).get(_today_key()) or {}
    users = {email: round(float(v), 2) for email, v in (rec.get("users") or {}).items()}
    return {
        "date": _today_key(),
        "users": users,
        "global_minutes_today": round(float(rec.get("global_minutes", 0) or 0), 2),
        "max_scribe_minutes_per_user_per_day": float(settings["max_scribe_minutes_per_user_per_day"]),
        "max_scribe_minutes_global_per_day": float(settings["max_scribe_minutes_global_per_day"]),
        "credits_per_minute": SCRIBE_CREDITS_PER_MINUTE,
        "alerts": get_alerts(),
        # Free Pro taste (admin view): accounts that already spent
        # their one free Pro video — Pro is locked for them.
        "scribe_taste_used": taste_users(),
    }


# --- ElevenLabs Scribe client -------------------------------------------------

def _httpx_client(base_url: str):
    """httpx client honouring the egress proxy (like ai_providers)
    except loopback hosts, which go direct."""
    import httpx
    from urllib.parse import urlparse

    host = (urlparse(base_url or "").hostname or "").lower()
    proxy = None
    if host not in ("127.0.0.1", "localhost", "::1"):
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None
    verify = os.getenv("SSL_CERT_FILE") or True
    return httpx.Client(timeout=httpx.Timeout(120.0), trust_env=False, proxy=proxy, verify=verify)


def fetch_character_allowance(api_key: str | None = None, base_url: str | None = None) -> dict:
    """Best-effort remaining text-to-speech character allowance from
    the subscription endpoint. Returns {"remaining_characters":
    int|None, "character_limit": int|None, "source": str}.

    This is the TTS meter ONLY — Scribe API calls are billed per
    audio hour in dollars and do not draw from it (proven live
    2026-11-27: a real Scribe call succeeded with 292 characters
    left). The number is for the admin page; it NEVER blocks a job.
    Never raises, never logs the key."""
    key = api_key or get_api_key()
    if not key:
        return {"remaining_characters": None, "character_limit": None, "source": "no_key"}
    base = (base_url or _base_url()).rstrip("/")
    try:
        with _httpx_client(base) as client:
            resp = client.get(f"{base}/user/subscription", headers={"xi-api-key": key})
    except Exception as e:  # noqa: BLE001 — allowance unknown, never blocks
        logger.warning("Scribe allowance check failed (network): %s", type(e).__name__)
        return {"remaining_characters": None, "character_limit": None, "source": "unreachable"}
    if resp.status_code != 200:
        logger.warning("Scribe allowance check answered %s.", resp.status_code)
        return {"remaining_characters": None, "character_limit": None, "source": f"http_{resp.status_code}"}
    try:
        payload = resp.json()
    except ValueError:
        return {"remaining_characters": None, "character_limit": None, "source": "unreadable"}
    sub = payload.get("subscription") or payload if isinstance(payload, dict) else {}
    if not isinstance(sub, dict):
        return {"remaining_characters": None, "character_limit": None, "source": "unreadable"}
    try:
        limit = sub.get("character_limit")
        used = sub.get("character_count")
        if limit is not None and used is not None:
            return {"remaining_characters": int(limit) - int(used),
                    "character_limit": int(limit), "source": "character_allowance"}
    except (TypeError, ValueError):
        pass
    return {"remaining_characters": None, "character_limit": None, "source": "unknown_shape"}


# --- Pro wait (paid fallback, user decision 2026-11-26) -------------------
# When Pro is unavailable, a Pro job NEVER silently falls back to
# Standard: the job pauses and the user chooses — wait for Pro, or
# use Standard now (with an accuracy note). User-facing copy only
# ever says "ShortSage Pro" / "ShortSage Lite" — never a provider
# name, never "Whisper".

LITE_ACCURACY_NOTICE = (
    "This script was made with ShortSage Lite, so it may not be fully accurate."
)

LITE_CHOICE_NOTE = (
    "ShortSage Lite starts right away, but the script may not be fully accurate."
)


def pro_wait_message(reason: str | None) -> str:
    """Plain-words reason a Pro job is waiting. ``reason`` is the
    public code from public_fallback_reason()."""
    if reason == "pro_limit":
        return ("ShortSage Pro's daily limit is reached. Your video is waiting — "
                "it will start automatically when the limit resets at 5:30 AM (IST).")
    if reason == "pro_error":
        return ("ShortSage Pro had a problem just now. Your video is waiting — "
                "it will start automatically when Pro is ready.")
    return ("ShortSage Pro is not available right now. Your video is waiting — "
            "it will start automatically when Pro is back.")


def pro_available(email: str, minutes: float | None = None,
                  settings: dict | None = None) -> tuple[bool, str]:
    """Cheap pre-check: could a Pro job for ``email`` run Scribe
    right now? Runs the same gates transcribe_for_user runs, without
    transcribing anything. Returns (True, "") when Pro is available,
    else (False, public_reason) — "pro_limit" when a cap blocks,
    "pro_unavailable" when Pro is disabled or unconfigured. A
    mid-call Scribe failure is NOT detectable here — that surfaces
    as "pro_error" from the transcribe call itself. There is no
    balance gate: the subscription endpoint exposes only the
    text-to-speech character allowance, which does not gate Scribe
    API calls (see fetch_character_allowance)."""
    settings = settings or get_settings()
    if not bool(settings["enabled"]):
        return False, "pro_unavailable"
    if not settings["api_key_configured"]:
        return False, "pro_unavailable"
    if minutes is not None:
        ok, _cap_reason = check_caps(email, minutes, settings)
        if not ok:
            return False, "pro_limit"
    return True, ""


_CJK_RE = re.compile(
    r"[\u3040-\u30ff"      # Hiragana + Katakana
    r"\u3400-\u4dbf"        # CJK Extension A
    r"\u4e00-\u9fff"        # CJK Unified Ideographs
    r"\uf900-\ufaff"        # CJK Compatibility Ideographs
    r"\u1100-\u11ff"        # Hangul Jamo
    r"\u3130-\u318f"        # Hangul Compatibility Jamo
    r"\uac00-\ud7a3]")      # Hangul Syllables

# Space before a closing punctuation mark is a join artifact, not
# real spacing: "Hello , world !" -> "Hello, world!".
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,?!:;)\]”।])")


def _join_segment_words(word_texts: list[str]) -> str:
    """Join Scribe word texts into readable segment text.

    Scribe words carry no spaces, so non-CJK text joins with " "
    (each word stripped first, so words that already carry a
    trailing space do not produce double spaces). CJK-dominant
    text (over half the non-space characters are CJK) joins with
    "" — Chinese/Japanese/Korean do not separate words with
    spaces. Space before closing punctuation is collapsed.
    """
    texts = [str(t).strip() for t in word_texts]
    texts = [t for t in texts if t]
    if not texts:
        return ""
    chars = "".join(texts)
    non_space = [c for c in chars if not c.isspace()]
    if non_space:
        cjk = sum(1 for c in non_space if _CJK_RE.match(c))
        if cjk / len(non_space) > 0.5:
            return chars
    joined = " ".join(texts)
    joined = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", joined)
    return re.sub(r"\s+", " ", joined).strip()


def _words_to_segments(words: list[dict], duration_sec: float | None) -> list[dict]:
    """Group Scribe word timestamps into segments (max ~12 s, split
    on sentence-end punctuation). Scribe returns word-level
    timestamps; the pipeline needs segments with start/end/text/words.

    Spacing (live bug, 2026-11-25): Scribe word texts carry NO
    spaces ("మూడుఉత్తంకుడి..."), so joining them raw produces
    unreadable run-together captions. Words are therefore joined
    with a space, then any space before closing punctuation
    (., ,, ?, !, :, ;, ), ], ”, ।) is collapsed — "Hello , world !"
    becomes "Hello, world!". CJK-dominant text (zh/ja/ko, where
    words are not space-separated) joins with "" instead: a segment
    is CJK-dominant when over half its non-space characters are
    CJK (Hiragana/Katakana/Kanji/Hangul). The payload's own
    ``text`` field is NOT re-spaced — it is used verbatim as the
    fallback when no word timestamps exist."""
    cleaned = []
    for w in words or []:
        if not isinstance(w, dict):
            continue
        text = str(w.get("text") or "")
        if not text.strip():
            continue
        try:
            start = float(w.get("start"))
            end = float(w.get("end"))
        except (TypeError, ValueError):
            continue
        cleaned.append({"start": start, "end": end, "word": text})
    if not cleaned:
        return []
    segments: list[dict] = []
    current: list[dict] = []

    def _flush() -> None:
        if not current:
            return
        segments.append({
            "start": round(current[0]["start"], 3),
            "end": round(current[-1]["end"], 3),
            "text": _join_segment_words([w["word"] for w in current]),
            "words": [{"start": round(w["start"], 3), "end": round(w["end"], 3),
                       "word": w["word"]} for w in current],
        })

    for w in cleaned:
        current.append(w)
        span = w["end"] - current[0]["start"]
        ends_sentence = w["word"].strip().endswith((".", "?", "!"))
        if span >= 12.0 or (ends_sentence and span >= 3.0):
            _flush()
            current = []
    _flush()
    return [s for s in segments if s["text"]]


def _wav_duration_sec(wav_path: str) -> float | None:
    """Duration of a WAV file from its header (fast, no subprocess).
    None when the header cannot be read — the caller skips the
    duration check then (the size check still applies)."""
    try:
        import wave as _wave
        with _wave.open(wav_path, "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate() or 0
            if frames and rate:
                return frames / rate
    except Exception:  # noqa: BLE001 — unreadable header, no duration
        pass
    return None


def _wav_to_flac(wav_path: str) -> str:
    """Convert a WAV file to a temp FLAC file (lossless, roughly half
    the size) for the Scribe upload. Returns the temp path; the
    caller must delete it. Raises ScribeError when ffmpeg is missing
    or the conversion fails — the pipeline then falls back to
    Whisper, never a silent WAV upload: the point of this switch is
    FLAC, and a half-sent file would be worse than a fallback."""
    import subprocess
    fd, flac_path = tempfile.mkstemp(prefix="shortsage-scribe-", suffix=".flac")
    os.close(fd)
    try:
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", wav_path,
             "-c:a", "flac", flac_path],
            capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        try:
            os.unlink(flac_path)
        except OSError:
            pass
        raise ScribeError(
            f"Could not prepare the audio for transcription ({type(e).__name__}).") from e
    if proc.returncode != 0 or not os.path.exists(flac_path) \
            or os.path.getsize(flac_path) == 0:
        try:
            os.unlink(flac_path)
        except OSError:
            pass
        raise ScribeError(
            "Could not prepare the audio for transcription (ffmpeg failed).") from None
    return flac_path


def _post_scribe(flac_path: str, model: str, language: str | None,
                 key: str, base: str) -> dict:
    """One Scribe POST for one model. Returns the parsed payload.
    Raises ScribeError on any failure (retryable unless auth or
    exhausted credits — those will not differ by model).

    Diarization and audio-event tags are explicitly OFF (user
    order): the pipeline wants words + language only, never
    speaker labels or [laughter]/[applause] events. Word-level
    timestamps are requested explicitly so caption timing never
    depends on a default."""
    try:
        with open(flac_path, "rb") as f:
            audio_bytes = f.read()
    except OSError as e:
        raise ScribeError(f"Could not read the audio for transcription. Detail: {e}") from e
    if len(audio_bytes) > SCRIBE_MAX_FILE_BYTES:
        raise ScribeError(
            "The audio is larger than the 5 GB Scribe limit — falling back to Whisper.",
            retryable=False)
    try:
        with _httpx_client(base) as client:
            files = {"file": ("audio.flac", audio_bytes, "audio/flac")}
            data = {"model_id": model,
                    "diarize": "false",
                    "tag_audio_events": "false",
                    "timestamps_granularity": "word"}
            if language:
                data["language_code"] = str(language).strip().lower()
            resp = client.post(f"{base}/speech-to-text", headers={"xi-api-key": key},
                               files=files, data=data)
    except Exception as e:  # noqa: BLE001 — any transport failure is a fallback trigger
        raise ScribeError(f"Scribe could not be reached. Detail: {type(e).__name__}") from e
    if resp.status_code == 401:
        raise ScribeError("Scribe rejected the API key — the admin needs to check it.",
                          retryable=False)
    if resp.status_code == 402:
        record_alert("low_credit",
                     "Scribe refused a transcription for insufficient credits (402). "
                     "Paid transcriptions fall back to Whisper until the account is topped up.")
        raise ScribeError("Scribe credits are exhausted — falling back to Whisper.",
                          retryable=False)
    if resp.status_code == 429:
        raise ScribeError("Scribe is rate-limiting requests right now — falling back to Whisper.")
    if resp.status_code >= 400:
        raise ScribeError(f"Scribe returned an error ({resp.status_code}) — falling back to Whisper.")
    try:
        payload = resp.json()
    except ValueError as e:
        raise ScribeError("Scribe returned an unreadable reply — falling back to Whisper.") from e
    if not isinstance(payload, dict):
        raise ScribeError("Scribe returned an unreadable reply — falling back to Whisper.")
    return payload


def transcribe_with_scribe(wav_path: str, language: str | None = None,
                            timeout_sec: float | None = None,
                            api_key: str | None = None,
                            base_url: str | None = None) -> dict:
    """One Scribe transcription. Raises ScribeError on any failure
    (no key, network, 4xx/5xx, unreadable reply). The key is never
    logged. Returns the pipeline transcript shape + provider/model.

    The audio is sent as FLAC (converted from the pipeline WAV),
    with diarization and audio-event tags explicitly off. The
    configured model (default v3) is tried first; when it errors
    with a retryable failure, v2 is retried once on the same audio
    before giving up — the returned ``model`` is the model that
    actually produced the transcript, and ``model_fallback`` says
    whether the fallback ran."""
    key = api_key or get_api_key()
    if not key:
        raise ScribeError("Scribe is not set up yet — the admin needs to add the API key.",
                          retryable=False)
    base = (base_url or _base_url()).rstrip("/")
    duration = _wav_duration_sec(wav_path)
    if duration is not None and duration > SCRIBE_MAX_DURATION_SEC:
        raise ScribeError(
            "The audio is longer than the 10 hour Scribe limit — falling back to Whisper.",
            retryable=False)
    flac_path = _wav_to_flac(wav_path)
    try:
        primary = get_scribe_model()
        fallback = SCRIBE_FALLBACK_MODEL if primary != SCRIBE_FALLBACK_MODEL else None
        try:
            payload = _post_scribe(flac_path, primary, language, key, base)
            used_model = primary
        except ScribeError as e:
            if fallback is None or not e.retryable:
                raise
            logger.warning("Scribe %s failed (%s) — retrying with %s.",
                           primary, e, fallback)
            payload = _post_scribe(flac_path, fallback, language, key, base)
            used_model = fallback
    finally:
        try:
            os.unlink(flac_path)
        except OSError:
            pass
    words = payload.get("words") or []
    # v3 can tag non-speech sounds as words (type "audio_event");
    # with tag_audio_events off none should arrive, but never let
    # one into the captions if it does — only real words (and the
    # spacing between them) belong in segments.
    words = [w for w in words
             if not isinstance(w, dict) or w.get("type", "word") in ("word", "spacing")]
    duration = None
    if words:
        try:
            duration = float(words[-1].get("end") or 0)
        except (TypeError, ValueError):
            duration = None
    segments = _words_to_segments(words, duration)
    text = str(payload.get("text") or "").strip()
    if not segments and text:
        end = duration or 0.0
        segments = [{"start": 0.0, "end": round(end, 3), "text": text, "words": []}]
    if not segments and not text:
        raise ScribeError("Scribe returned an empty transcript — falling back to Whisper.")
    lang = str(payload.get("language_code") or payload.get("language") or (language or "unknown"))
    if lang != "unknown":
        # Scribe returns three-letter codes ("eng"); the app works in
        # two-letter codes ("en", like Whisper) — fold here so the
        # stored analysis language, caption fonts and translation
        # guards all agree.
        from . import captions as _captions_mod
        lang = _captions_mod.to_two_letter(lang)
    prob = payload.get("language_probability")
    try:
        prob = round(float(prob), 3) if prob is not None else 0.0
    except (TypeError, ValueError):
        prob = 0.0
    return {
        "language": lang,
        "language_probability": prob,
        "language_forced": bool(language),
        "language_detection": "forced" if language else "detected",
        "segments": segments,
        "text": text or " ".join(s["text"] for s in segments),
        "provider": "scribe",
        "model": used_model,
        "model_fallback": used_model != primary,
    }


# --- Routing: the transcription entry point ---------------------------------

def transcribe_for_user(wav_path: str, user_email: str, language: str | None = None,
                        timeout_sec: float | None = None, duration_sec: float | None = None,
                        plan_slug: str | None = None, whisper_fn=None,
                        transcription_quality: str | None = None) -> dict:
    """Transcribe for one user, routing by their server-owned plan
    and their quality pick (never by anything the client claims).

    - Standard (free default, or anyone's explicit pick) -> Whisper
      tiny (local). Any language is allowed on any plan (user
      decision 2026-11-25 — no language gate).
    - Pro (paid default, or a free user's explicit pick) -> Scribe
      when enabled + key configured + caps allow + balance not low;
      any Scribe failure, cap hit or low balance falls back to
      Whisper with ``fallback_reason`` set. Scribe minutes are
      recorded for cap/cost accounting (the weekly pool was already
      charged by the analysis job's reserve).
    - Free + Pro is the ONE taste video: it runs Scribe only while
      the taste is unused. After the taste is used, picking Pro
      raises ProUpgradeRequiredError (402) — never a silent
      Standard fallback. The taste is consumed ONLY when the Scribe
      transcription completes successfully: an unconfigured key, a
      Scribe error, a cap hit, or a low balance all leave it
      unconsumed, so the next Pro pick retries Scribe.
    - Low-confidence language detection is NOT a refusal here: the
      transcript is returned as-is and analysis.py's
      language-confidence guard flags it ``needs_language_choice``
      so the user picks the real language and re-runs.
    Returns the transcript dict with ``provider`` ("whisper" |
    "scribe"), ``model``, and ``fallback_reason`` (None when Scribe
    was used, or the reason Whisper ran instead). Raises
    ValueError when Whisper itself fails.
    """
    email = (user_email or "").strip().lower()
    slug = check_language_allowed(email, language, plan_slug)
    paid = is_paid_plan(slug)
    quality = resolve_quality(transcription_quality, email, slug)
    if whisper_fn is None:
        from . import stt as stt_mod

        whisper_fn = stt_mod.transcribe

    def _whisper(reason: str | None = None) -> dict:
        # No language gate here: all plans include all languages
        # (user decision 2026-11-25). Whatever language Whisper
        # detects — confidently or not — the transcript is returned
        # as-is; a low-confidence detection is handled by
        # analysis.py's language-confidence guard, which flags the
        # job needs_language_choice so the user picks the real
        # language and re-runs (a prompt, never a refusal).
        result = whisper_fn(wav_path, timeout_sec=timeout_sec, language=language)
        result["provider"] = "whisper"
        result["fallback_reason"] = reason
        return result

    if quality == QUALITY_STANDARD:
        # Standard is Whisper for everyone — free default, or an
        # explicit pick (paid users may choose it too). No taste is
        # touched: Standard never spends it.
        return _whisper(None)
    # Pro from here. A free user spends their one taste video — but
    # only on success (see below); a used taste refuses up front.
    enforce_pro_allowed(email, quality, slug)
    settings = get_settings()
    if not bool(settings["enabled"]):
        return _whisper("scribe_disabled")
    if not settings["api_key_configured"]:
        return _whisper("scribe_not_configured")
    minutes = None
    if duration_sec:
        try:
            minutes = max(0.01, round(float(duration_sec) / 60.0, 2))
        except (TypeError, ValueError):
            minutes = None
    if minutes is not None:
        ok, cap_reason = check_caps(email, minutes, settings)
        if not ok:
            logger.warning("Scribe cap hit for %s (%s) — using Whisper.", email, cap_reason)
            return _whisper(f"cap: {cap_reason}")
    try:
        result = transcribe_with_scribe(wav_path, language=language, timeout_sec=timeout_sec)
    except ScribeError as e:
        logger.warning("Scribe failed for %s (%s) — falling back to Whisper.", email, e)
        return _whisper(f"scribe_error: {e}")
    if minutes is None:
        try:
            last_end = max((float(s.get("end") or 0) for s in result.get("segments") or []), default=0.0)
            minutes = max(0.01, round(last_end / 60.0, 2))
        except (TypeError, ValueError):
            minutes = None
    if minutes is not None:
        record_scribe_minutes(email, minutes)
    if not paid:
        # Free taste: the taste is consumed on a successful Scribe
        # transcription, whatever the language — all plans include
        # all languages (user decision 2026-11-25), so there is no
        # post-Scribe language check any more. The minutes above
        # stay recorded — the call was made.
        consume_taste(email)
    result["fallback_reason"] = None
    result["scribe_minutes"] = minutes
    return result


def test_connection() -> dict:
    """Admin test: checks the key against the subscription endpoint.
    Returns {ok, detail, remaining_characters}. Never raises, never
    returns the key. The character number is the text-to-speech
    allowance — Scribe is billed per audio hour, not from it."""
    settings = get_settings()
    if not settings["api_key_configured"]:
        return {"ok": False, "detail": "No Scribe API key is set up yet.", "remaining_characters": None}
    allowance = fetch_character_allowance()
    remaining = allowance.get("remaining_characters")
    if remaining is None:
        return {"ok": False,
                "detail": "The key was accepted but the character allowance could not be read "
                          f"({allowance.get('source')}). Transcription may still work.",
                "remaining_characters": None}
    return {"ok": True,
            "detail": (f"Connected — {remaining} characters remaining "
                       f"(text-to-speech allowance; Scribe is billed per audio hour)."),
            "remaining_characters": remaining}
