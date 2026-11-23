"""Multi-language captions for ShortSage.

Languages live in ``backend/data/caption_languages.json`` (tracked config,
like plans.json — admins edit it via /api/admin/captions/languages).
Caption tracks (user content) live in ``backend/data/caption_tracks.json``
(gitignored user data; in production these are Postgres ``subtitle_tracks``).

Rules:
- ``code`` is a BCP 47-ish tag: 2-3 lowercase letters, optionally
  ``-`` + 2-letter region (``fr-CA``) or 4-letter script (``zh-Hans``).
  It is normalised on write (language lower, region upper, script Title).
- ``en`` / ``te`` / ``hi`` are core languages and can never be deleted.
  They can be disabled only if another default exists — in practice the
  API refuses to disable the current default language.
- Exactly one language is the default (``is_default``). Setting a new
  default unsets the previous one.
- A caption track is only accepted for an *enabled* language (422
  otherwise), so a disabled language can never be rendered.

Fonts — the part that keeps Telugu / Hindi / Tamil / Kannada / etc. from
turning into garbled boxes: burned-in rendering MUST use the language's
``font_family`` / ``font_file`` (all Noto, SIL OFL — free to embed).
The worker downloads the Noto fonts once (see docs/ARCHITECTURE.md,
Captions) and picks the font from ``font_for_language()``; it must never
fall back to a Latin-only font for a non-Latin script. Transcription /
translation quality varies by language and is benchmarked in Phase 3 —
the flags here say whether the pipeline *attempts* it, not that the
quality is equal across languages.
"""
import json
import os
import re
import time
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_CAPTIONS_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
LANGUAGES_PATH = DATA_DIR / "caption_languages.json"
TRACKS_PATH = DATA_DIR / "caption_tracks.json"

# Core languages: never deletable (the product's primary caption languages).
CORE_CODES = {"en", "te", "hi"}

_CODE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")


def normalise_code(raw: str) -> str:
    """Normalise a language tag: ``FR-ca`` -> ``fr-CA``, ``zh-hans`` -> ``zh-Hans``."""
    raw = (raw or "").strip()
    if "-" not in raw:
        return raw.lower()
    lang, sub = raw.split("-", 1)
    if len(sub) == 2:
        return f"{lang.lower()}-{sub.upper()}"
    return f"{lang.lower()}-{sub[:1].upper()}{sub[1:].lower()}"


def valid_code(raw: str) -> bool:
    return bool(raw and _CODE_RE.match(raw.strip()))


class CaptionLanguage(BaseModel):
    code: str
    name: str
    native_name: str
    direction: str = Field(default="ltr", pattern="^(ltr|rtl)$")
    font_family: str
    font_file: str = ""
    is_active: bool = True
    is_default: bool = False
    supports_transcription: bool = True
    supports_translation: bool = True


class CaptionLanguageCreate(BaseModel):
    code: str
    name: str = Field(..., min_length=1, max_length=100)
    native_name: str = Field(..., min_length=1, max_length=100)
    direction: str = Field(default="ltr", pattern="^(ltr|rtl)$")
    font_family: str = Field(default="Noto Sans", min_length=1, max_length=100)
    font_file: str = ""
    supports_transcription: bool = True
    supports_translation: bool = True


class CaptionLanguageUpdate(BaseModel):
    name: str | None = None
    native_name: str | None = None
    direction: str | None = Field(default=None, pattern="^(ltr|rtl)$")
    font_family: str | None = None
    font_file: str | None = None
    is_active: bool | None = None
    is_default: bool | None = None
    supports_transcription: bool | None = None
    supports_translation: bool | None = None


_SEED: list[dict] = [
    {"code": "en", "name": "English", "native_name": "English", "direction": "ltr",
     "font_family": "Noto Sans", "font_file": "NotoSans-Regular.ttf", "is_active": True, "is_default": True,
     "supports_transcription": True, "supports_translation": True},
    {"code": "hi", "name": "Hindi", "native_name": "हिन्दी", "direction": "ltr",
     "font_family": "Noto Sans Devanagari", "font_file": "NotoSansDevanagari-Regular.ttf", "is_active": True, "is_default": False,
     "supports_transcription": True, "supports_translation": True},
    {"code": "te", "name": "Telugu", "native_name": "తెలుగు", "direction": "ltr",
     "font_family": "Noto Sans Telugu", "font_file": "NotoSansTelugu-Regular.ttf", "is_active": True, "is_default": False,
     "supports_transcription": True, "supports_translation": True},
]


def _read_raw() -> list[dict]:
    if LANGUAGES_PATH.exists():
        with open(LANGUAGES_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data["languages"] if isinstance(data, dict) else data
    return [dict(x) for x in _SEED]


def load_languages() -> list[CaptionLanguage]:
    return [CaptionLanguage(**x) for x in _read_raw()]


def load_enabled_languages() -> list[CaptionLanguage]:
    return [x for x in load_languages() if x.is_active]


def get_language(code: str) -> CaptionLanguage | None:
    code = normalise_code(code)
    for lang in load_languages():
        if lang.code == code:
            return lang
    return None


def get_default_language() -> CaptionLanguage:
    for lang in load_languages():
        if lang.is_default:
            return lang
    return get_language("en") or load_languages()[0]


def font_for_language(code: str) -> tuple[str, str]:
    """(font_family, font_file) the worker must use when burning in
    captions for this language. Falls back to the default language's
    font — never to a Latin-only font for a non-Latin script."""
    lang = get_language(code)
    if lang is None:
        lang = get_default_language()
    return lang.font_family, lang.font_file or "NotoSans-Regular.ttf"


def _save(languages: list[CaptionLanguage]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "note": "Admin-editable caption language store. See docs/ARCHITECTURE.md (Captions). "
                "Fonts are Noto (OFL) — the worker must use the language's font when burning captions in, "
                "so non-Latin scripts render correctly.",
        "languages": [x.model_dump() for x in languages],
    }
    tmp = LANGUAGES_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, LANGUAGES_PATH)


def add_language(body: CaptionLanguageCreate) -> CaptionLanguage:
    code = normalise_code(body.code)
    if not valid_code(body.code):
        raise ValueError(
            "Invalid language code. Use 2-3 lowercase letters, optionally -XX "
            "(region, e.g. fr-CA) or -Xxxx (script, e.g. zh-Hans)."
        )
    languages = load_languages()
    if any(x.code == code for x in languages):
        raise ValueError(f"Language code already exists: {code}.")
    lang = CaptionLanguage(
        code=code, name=body.name, native_name=body.native_name,
        direction=body.direction, font_family=body.font_family, font_file=body.font_file,
        is_active=True, is_default=False,
        supports_transcription=body.supports_transcription,
        supports_translation=body.supports_translation,
    )
    languages.append(lang)
    _save(languages)
    return lang


def update_language(code: str, body: CaptionLanguageUpdate) -> CaptionLanguage | None:
    code = normalise_code(code)
    languages = load_languages()
    for i, lang in enumerate(languages):
        if lang.code != code:
            continue
        changes = body.model_dump(exclude_unset=True)
        if changes.get("is_default") is True:
            for other in languages:
                other.is_default = False
        if changes.get("is_active") is False and lang.is_default:
            raise ValueError("Cannot disable the default caption language. Set another language as default first.")
        merged = lang.model_dump()
        merged.update(changes)
        updated = CaptionLanguage(**merged)
        languages[i] = updated
        _save(languages)
        return updated
    return None


def delete_language(code: str) -> str | None:
    """Delete a language. Returns an error message, or None on success.
    Core languages (en/te/hi) and the current default can never be deleted."""
    code = normalise_code(code)
    if code in CORE_CODES:
        return f"Cannot delete {code} — it is a core caption language."
    languages = load_languages()
    for i, lang in enumerate(languages):
        if lang.code != code:
            continue
        if lang.is_default:
            return f"Cannot delete {code} — it is the default caption language. Set another language as default first."
        del languages[i]
        _save(languages)
        return None
    return f"Unknown caption language: {code}."


# --- Caption tracks (per clip) ----------------------------------------------

def _load_tracks() -> dict:
    if TRACKS_PATH.exists():
        try:
            with open(TRACKS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {"tracks": []}
    return {"tracks": []}


def _save_tracks(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = TRACKS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)
    os.replace(tmp, TRACKS_PATH)


def save_caption_track(clip_id: str, language: str, text: str) -> dict:
    """Save a caption track for a clip. Only enabled languages are
    accepted — a disabled or unknown language is a 422 (caller maps
    ValueError to 422). The stored track carries the language's font so
    the Phase 4 worker renders it with the right glyphs."""
    code = normalise_code(language)
    lang = get_language(code)
    if lang is None:
        raise ValueError(f"Unknown caption language: {code}. Ask an admin to add it first.")
    if not lang.is_active:
        raise ValueError(f"Caption language {code} ({lang.name}) is disabled by the admin.")
    if not (text or "").strip():
        raise ValueError("Caption text cannot be empty.")
    store = _load_tracks()
    track = {
        "id": uuid.uuid4().hex[:12],
        "clip_id": clip_id,
        "language": code,
        "language_name": lang.name,
        "font_family": lang.font_family,
        "font_file": lang.font_file,
        "direction": lang.direction,
        "text": text.strip(),
        "created_at": int(time.time()),
    }
    store["tracks"] = [t for t in store["tracks"] if not (t["clip_id"] == clip_id and t["language"] == code)]
    store["tracks"].append(track)
    _save_tracks(store)
    return track


def list_caption_tracks(clip_id: str) -> list[dict]:
    return [t for t in _load_tracks()["tracks"] if t["clip_id"] == clip_id]
