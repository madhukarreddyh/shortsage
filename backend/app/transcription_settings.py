"""Transcription safeguards settings for ShortSage (benchmark3 follow-up).

Admin-configurable knobs for the transcription safeguards, stored in the
``transcription`` section of the shared ``backend/data/admin_settings.json``
(the same file / env override as the queue worker settings in ``queue.py`` —
``SHORTSAGE_ADMIN_SETTINGS_FILE`` wins, else ``SHORTSAGE_QUEUE_DATA_DIR`` /
``SHORTSAGE_DATA_DIR``, else ``backend/data``). Read live on every analyze,
so an admin change applies to the next job without a restart. Changes go
through PATCH /api/admin/transcription/settings and are audit-logged.

Knobs:
- ``language_confidence_threshold`` (default 0.80): a detected language with
  probability below this does NOT silently proceed — the job is flagged
  ``needs_language_choice`` and fails honestly so the user can pick the
  language and re-run. Default justification (benchmark3, fresh evidence):
  faster-whisper SMALL mis-detected clean English as Welsh (cy) at 0.595 in
  both reps, while MEDIUM detected en correctly at 0.828 — 0.80 sits between
  the caught case and the passing case.
- ``model_load_allowance_sec`` (default 120): the fixed part of the scaled
  transcription timeout — covers the model load (measured warm load 6–15 s
  for small/medium; 120 s leaves room for a cold start).
- ``seconds_per_minute`` (per model): measured decode seconds per video
  minute. Defaults are PIPELINE rates — decode under real pipeline
  conditions, including contention — NOT isolated direct rates. That
  distinction is load-bearing: benchmark3 direct STT for small was ~21
  s/min, but the same model + video through the pipeline measured 30, 59
  and 71 s/min across three runs, and a timeout built on the direct rate
  (427 s for a 584 s video) killed a healthy decode in the safeguards e2e
  run — the same budget would have killed benchmark3's own 695 s pipeline
  run too. Defaults: small 60 (median of the three pipeline runs:
  30/59/71), medium 90 (direct 60 × 1.5 contention allowance — unmeasured
  in the pipeline, labelled as an estimate). tiny 15, base 18, large-v3
  90, turbo 30 are conservative UNMEASURED placeholders — measure before
  relying on them; an admin can correct any rate here without a code
  change.
- ``transcription_timeout_min_sec`` (default 120) /
  ``transcription_timeout_max_sec`` (default 1800): floor and HARD CAP of the
  scaled timeout. The 1800 s cap is the pre-existing 30-minute pipeline
  ceiling (``analysis.TRANSCRIBE_TIMEOUT_MAX_SEC`` / queue
  ``job_timeout_sec``) — kept, not raised: one hung decode must never hold
  the single heavy-job slot for hours.

Scaled timeout (see ``compute_transcription_timeout``)::

    timeout = clamp(model_load_allowance_sec
                    + video_minutes * seconds_per_minute[model] * 1.5,
                    min_sec, max_sec)

The 1.5x multiplier is headroom over the measured direct rate for a loaded
host. Note the honest limit: pipeline transcription under contention measured
up to ~72 s/min for small (benchmark3 clips=3 run, overlapped post-boot apt
replay) vs the 21 s/min direct rate — a heavily contended host can still hit
the scaled timeout, and then the job fails honestly instead of hanging.
"""
import json
import os
from pathlib import Path

# Same resolution as queue.py — the shared admin_settings.json.
_DATA_DIR_ENV = os.environ.get("SHORTSAGE_QUEUE_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)
_SECTION = "transcription"

# Language-confidence guard: 0.595 (small/en mis-detect) must be caught,
# 0.828 (medium/en correct) must pass — 0.80 sits between them.
DEFAULT_LANGUAGE_CONFIDENCE_THRESHOLD = 0.80
LANGUAGE_CONFIDENCE_MIN = 0.0
LANGUAGE_CONFIDENCE_MAX = 1.0

DEFAULT_MODEL_LOAD_ALLOWANCE_SEC = 120.0
MODEL_LOAD_ALLOWANCE_MIN_SEC = 0.0
MODEL_LOAD_ALLOWANCE_MAX_SEC = 600.0

# Pipeline-measured in benchmark3 (same model + video through the real
# pipeline: small 30/59/71 s/min across three runs — median 60; direct
# isolated STT was only ~21 s/min, which is NOT the right input: a
# timeout built on the direct rate killed a healthy decode at 427 s in
# the safeguards e2e run). Medium: direct 60 s/min × 1.5 contention
# allowance — unmeasured in the pipeline, an estimate. The rest are
# conservative unmeasured placeholders.
DEFAULT_SECONDS_PER_MINUTE = {
    "tiny": 15.0,
    "base": 18.0,
    "small": 60.0,
    "medium": 90.0,
    "large-v3": 90.0,
    "turbo": 30.0,
}
SECONDS_PER_MINUTE_MIN = 0.1
SECONDS_PER_MINUTE_MAX = 600.0
# A model with no measured rate gets the medium rate — slow enough not to
# starve a big model, fast enough not to hand a small model hours.
DEFAULT_SECONDS_PER_MINUTE_UNKNOWN_MODEL = 60.0

# Floor / hard cap of the scaled timeout. The 1800 s cap is the
# pre-existing 30-minute ceiling — kept deliberately (see docstring).
DEFAULT_TRANSCRIBE_TIMEOUT_MIN_SEC = 120.0
TRANSCRIBE_TIMEOUT_MIN_MIN_SEC = 30.0
TRANSCRIBE_TIMEOUT_MIN_MAX_SEC = 600.0
DEFAULT_TRANSCRIBE_TIMEOUT_MAX_SEC = 1800.0
TRANSCRIBE_TIMEOUT_MAX_MIN_SEC = 300.0
TRANSCRIBE_TIMEOUT_MAX_MAX_SEC = 7200.0

# Headroom multiplier over the measured per-minute rate.
TIMEOUT_HEADROOM_MULTIPLIER = 1.5

DEFAULT_SETTINGS = {
    "language_confidence_threshold": DEFAULT_LANGUAGE_CONFIDENCE_THRESHOLD,
    "model_load_allowance_sec": DEFAULT_MODEL_LOAD_ALLOWANCE_SEC,
    "seconds_per_minute": dict(DEFAULT_SECONDS_PER_MINUTE),
    "transcription_timeout_min_sec": DEFAULT_TRANSCRIBE_TIMEOUT_MIN_SEC,
    "transcription_timeout_max_sec": DEFAULT_TRANSCRIBE_TIMEOUT_MAX_SEC,
}


def _load_settings_all() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_settings_all(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, SETTINGS_PATH)


def _clamp_number(value, low, high, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def get_settings() -> dict:
    """The transcription settings (stored values merged over defaults;
    a corrupt / out-of-range stored value falls back to its default)."""
    section = _load_settings_all().get(_SECTION) or {}
    settings = {
        "language_confidence_threshold": _clamp_number(
            section.get("language_confidence_threshold", DEFAULT_LANGUAGE_CONFIDENCE_THRESHOLD),
            LANGUAGE_CONFIDENCE_MIN, LANGUAGE_CONFIDENCE_MAX,
            DEFAULT_LANGUAGE_CONFIDENCE_THRESHOLD),
        "model_load_allowance_sec": _clamp_number(
            section.get("model_load_allowance_sec", DEFAULT_MODEL_LOAD_ALLOWANCE_SEC),
            MODEL_LOAD_ALLOWANCE_MIN_SEC, MODEL_LOAD_ALLOWANCE_MAX_SEC,
            DEFAULT_MODEL_LOAD_ALLOWANCE_SEC),
        "transcription_timeout_min_sec": _clamp_number(
            section.get("transcription_timeout_min_sec", DEFAULT_TRANSCRIBE_TIMEOUT_MIN_SEC),
            TRANSCRIBE_TIMEOUT_MIN_MIN_SEC, TRANSCRIBE_TIMEOUT_MIN_MAX_SEC,
            DEFAULT_TRANSCRIBE_TIMEOUT_MIN_SEC),
        "transcription_timeout_max_sec": _clamp_number(
            section.get("transcription_timeout_max_sec", DEFAULT_TRANSCRIBE_TIMEOUT_MAX_SEC),
            TRANSCRIBE_TIMEOUT_MAX_MIN_SEC, TRANSCRIBE_TIMEOUT_MAX_MAX_SEC,
            DEFAULT_TRANSCRIBE_TIMEOUT_MAX_SEC),
    }
    rates = dict(DEFAULT_SECONDS_PER_MINUTE)
    stored_rates = section.get("seconds_per_minute")
    if isinstance(stored_rates, dict):
        for model, rate in stored_rates.items():
            if isinstance(model, str) and model:
                rates[model] = _clamp_number(
                    rate, SECONDS_PER_MINUTE_MIN, SECONDS_PER_MINUTE_MAX,
                    DEFAULT_SECONDS_PER_MINUTE.get(model, DEFAULT_SECONDS_PER_MINUTE_UNKNOWN_MODEL))
    settings["seconds_per_minute"] = rates
    # The floor must never exceed the cap.
    if settings["transcription_timeout_min_sec"] > settings["transcription_timeout_max_sec"]:
        settings["transcription_timeout_min_sec"] = settings["transcription_timeout_max_sec"]
    return settings


def set_settings(patch: dict) -> dict:
    """Validate and store transcription settings. Raises ValueError on
    anything invalid. Returns the stored settings."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Provide at least one setting to change.")
    unknown = sorted(set(patch) - set(DEFAULT_SETTINGS))
    if unknown:
        raise ValueError(f"Unknown transcription setting(s): {', '.join(unknown)}.")
    merged = get_settings()
    for key, value in patch.items():
        if key == "language_confidence_threshold":
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError("language_confidence_threshold must be a number.") from None
            if number < LANGUAGE_CONFIDENCE_MIN or number > LANGUAGE_CONFIDENCE_MAX:
                raise ValueError("language_confidence_threshold must be between 0 and 1.")
            merged[key] = number
        elif key == "model_load_allowance_sec":
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError("model_load_allowance_sec must be a number.") from None
            if number < MODEL_LOAD_ALLOWANCE_MIN_SEC or number > MODEL_LOAD_ALLOWANCE_MAX_SEC:
                raise ValueError(
                    f"model_load_allowance_sec must be between {MODEL_LOAD_ALLOWANCE_MIN_SEC:g} "
                    f"and {MODEL_LOAD_ALLOWANCE_MAX_SEC:g} seconds.")
            merged[key] = number
        elif key in ("transcription_timeout_min_sec", "transcription_timeout_max_sec"):
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number.") from None
            low, high = ((TRANSCRIBE_TIMEOUT_MIN_MIN_SEC, TRANSCRIBE_TIMEOUT_MIN_MAX_SEC)
                         if key.endswith("min_sec")
                         else (TRANSCRIBE_TIMEOUT_MAX_MIN_SEC, TRANSCRIBE_TIMEOUT_MAX_MAX_SEC))
            if number < low or number > high:
                raise ValueError(f"{key} must be between {low:g} and {high:g} seconds.")
            merged[key] = number
        elif key == "seconds_per_minute":
            if not isinstance(value, dict) or not value:
                raise ValueError("seconds_per_minute must be a non-empty object mapping model names to seconds.")
            rates = dict(merged["seconds_per_minute"])
            for model, rate in value.items():
                if not isinstance(model, str) or not model:
                    raise ValueError("seconds_per_minute keys must be model names.")
                try:
                    number = float(rate)
                except (TypeError, ValueError):
                    raise ValueError(f"seconds_per_minute[{model!r}] must be a number.") from None
                if number < SECONDS_PER_MINUTE_MIN or number > SECONDS_PER_MINUTE_MAX:
                    raise ValueError(
                        f"seconds_per_minute[{model!r}] must be between "
                        f"{SECONDS_PER_MINUTE_MIN:g} and {SECONDS_PER_MINUTE_MAX:g}.")
                rates[model] = number
            merged[key] = rates
    if merged["transcription_timeout_min_sec"] > merged["transcription_timeout_max_sec"]:
        raise ValueError("transcription_timeout_min_sec must not exceed transcription_timeout_max_sec.")
    data = _load_settings_all()
    data[_SECTION] = merged
    _save_settings_all(data)
    return dict(merged)


def seconds_per_minute_for(model_name: str | None, settings: dict | None = None) -> float:
    """Measured decode seconds per video minute for this model."""
    settings = settings or get_settings()
    rates = settings.get("seconds_per_minute") or {}
    return float(rates.get(model_name or "", DEFAULT_SECONDS_PER_MINUTE_UNKNOWN_MODEL))


def compute_transcription_timeout(duration_sec: float | None, model_name: str | None = None,
                                  settings: dict | None = None) -> float:
    """Scaled transcription timeout: model-load allowance + video minutes
    × measured seconds-per-minute × 1.5, clamped to [min, max]. The max
    is the hard cap (default 1800 s / 30 min)."""
    settings = settings or get_settings()
    duration = max(0.0, float(duration_sec or 0))
    raw = (float(settings["model_load_allowance_sec"])
           + (duration / 60.0) * seconds_per_minute_for(model_name, settings)
           * TIMEOUT_HEADROOM_MULTIPLIER)
    return min(max(raw, float(settings["transcription_timeout_min_sec"])),
               float(settings["transcription_timeout_max_sec"]))


def supported_transcription_languages() -> list[str]:
    """The app's supported transcription language codes — all 100
    Scribe languages (``captions.SCRIBE_LANGUAGES``, verified
    2026-11-25 against the Scribe v3 language list). Any of them
    can be FORCED for transcription on any plan (user decision
    2026-11-26, point 3 — supersedes the old 26-code list from the
    caption registry's ``supports_transcription`` flag). The two
    engines do not accept all 100 identically: Scribe takes every
    code, while the local engine only takes 81 (see
    ``stt.resolve_forced_language`` — the other 19 fall back to
    auto-detect with a clear note, never a failure). Falls back to
    the registry's own seed (en/hi/te) when the list cannot be read
    (e.g. an isolated scratch backend)."""
    try:
        from . import captions as captions_mod

        return list(captions_mod.SCRIBE_LANGUAGES.keys())
    except Exception:  # noqa: BLE001 — validation must never break on a registry read
        return ["en", "hi", "te"]


def validate_language(code: str | None) -> str:
    """Normalise + validate a forced language code against the app's
    supported list (all 100 Scribe languages). Returns the lowercase
    code. Raises ValueError (mapped to 422 by the API) for anything
    unknown. ``None`` means "no forced language" and passes through
    as None. A region tag (``pt-BR``) is accepted as its base code
    (``pt``) — the same rule the caption resolver uses."""
    if code is None:
        return None  # type: ignore[return-value]
    normalised = str(code).strip().lower().split("-")[0]
    supported = supported_transcription_languages()
    if normalised not in supported:
        raise ValueError(
            f"Unknown language: {code!r}. Pick one of the 100 supported "
            f"transcription languages (GET /api/transcription/languages).")
    return normalised
