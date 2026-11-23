"""Filler words per language for clip cleaning (Phase 2).

A filler is a word the speaker says out of habit ("um", "uh") that
adds nothing — the cleaner can cut it out of a rendered clip. The
list lives in the database (JSON store, like the caption languages)
per language, and only an admin can edit it. Only words ON the list
are ever removed — the cleaner never guesses.

Seed: English only (um, uh, erm, hmm). Hindi and Telugu start empty
(the feature shows "Beta" for them) until an admin adds words.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_FILLER_WORDS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "filler_words.json"

# Seed (user spec): English only. Hindi and Telugu start empty.
_SEED: dict[str, list[str]] = {
    "en": ["um", "uh", "erm", "hmm"],
    "hi": [],
    "te": [],
}

_LOCK = threading.RLock()
_WORD_RE = re.compile(r"^[a-z\u0900-\u097f\u0c00-\u0c7f]+$")


def _normalise(word: str) -> str:
    """Lowercase, strip punctuation/whitespace. '' when not a word."""
    w = (word or "").strip().lower()
    w = w.strip(".,!?;:'\"()[]{}…—–-")
    return w


def _load_raw() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("words"), dict):
                out = {}
                for lang, words in data["words"].items():
                    if isinstance(words, list):
                        out[str(lang).lower()] = [_normalise(w) for w in words if _normalise(w)]
                return out
        except (json.JSONDecodeError, OSError):
            pass
    return {lang: list(words) for lang, words in _SEED.items()}


def _save_raw(words: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"words": {lang: sorted(set(ws)) for lang, ws in words.items()}}, f, indent=2)
    os.replace(tmp, STORE_PATH)


def list_words(language: str) -> list[str]:
    """Active filler words for one language (empty list = none).
    Sorted, so the order is deterministic whatever the stored order."""
    with _LOCK:
        return sorted(_load_raw().get((language or "en").lower(), []))


def all_words() -> dict[str, list[str]]:
    """The whole list, per language (admin view). Sorted per language."""
    with _LOCK:
        return {lang: sorted(ws) for lang, ws in _load_raw().items()}


def is_beta(language: str) -> bool:
    """True when a language has no filler words yet (Hindi/Telugu
    start here) — the UI shows 'Beta' and removes nothing."""
    return not list_words(language)


def set_words(language: str, words: list) -> list[str]:
    """Replace one language's list (admin only). Words are
    normalised; anything that is not a plain word is rejected."""
    lang = (language or "").strip().lower()
    if not lang or len(lang) > 10:
        raise ValueError("A language code is required (e.g. 'en', 'hi', 'te').")
    if not isinstance(words, list) or len(words) > 200:
        raise ValueError("Provide a list of at most 200 words.")
    clean: list[str] = []
    for w in words:
        norm = _normalise(str(w))
        if not norm or not _WORD_RE.match(norm):
            raise ValueError(f"'{w}' is not a plain word — only letters are allowed.")
        clean.append(norm)
    with _LOCK:
        data = _load_raw()
        data[lang] = sorted(set(clean))
        _save_raw(data)
    return list(data[lang])


def is_filler(word: str, language: str) -> bool:
    """True when this spoken word is on the language's filler list."""
    return _normalise(word) in set(list_words(language))
