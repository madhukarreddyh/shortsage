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


# ISO 639-2 (three-letter, both the bibliographic and the
# terminology form where they differ, e.g. "ger"/"deu") ->
# ISO 639-1 (two-letter). Scribe returns three-letter codes
# ("eng", "tel"); Whisper returns two-letter ("en", "te") — and
# everything downstream (caption fonts, translation guards) works
# in two-letter, so provider codes are folded with to_two_letter
# at the boundary instead of leaking three-letter codes into
# stored analyses and clips. Unknown codes pass through unchanged.
ISO_639_2_TO_1: dict[str, str] = {
    "aar": "aa", "abk": "ab", "afr": "af", "aka": "ak",
    "alb": "sq", "sqi": "sq", "amh": "am", "ara": "ar",
    "arg": "an", "arm": "hy", "hye": "hy", "asm": "as",
    "ava": "av", "ave": "ae", "aym": "ay", "aze": "az",
    "bak": "ba", "bam": "bm", "baq": "eu", "eus": "eu",
    "bel": "be", "ben": "bn", "bis": "bi", "bos": "bs",
    "bre": "br", "bul": "bg", "bur": "my", "mya": "my",
    "cat": "ca", "cha": "ch", "che": "ce", "chi": "zh",
    "zho": "zh", "chu": "cu", "chv": "cv", "cor": "kw",
    "cos": "co", "cre": "cr", "cze": "cs", "ces": "cs",
    "dan": "da", "div": "dv", "dut": "nl", "nld": "nl",
    "dzo": "dz", "ell": "el", "gre": "el", "eng": "en",
    "epo": "eo", "est": "et", "ewe": "ee", "fao": "fo",
    "fij": "fj", "fin": "fi", "fre": "fr", "fra": "fr",
    "fry": "fy", "ful": "ff", "geo": "ka", "kat": "ka",
    "ger": "de", "deu": "de", "gla": "gd", "gle": "ga",
    "glg": "gl", "glv": "gv", "grn": "gn", "guj": "gu",
    "hat": "ht", "hau": "ha", "heb": "he", "her": "hz",
    "hin": "hi", "hmo": "ho", "hrv": "hr", "scr": "hr",
    "hun": "hu", "ibo": "ig", "ice": "is", "isl": "is",
    "ido": "io", "iii": "ii", "iku": "iu", "ile": "ie",
    "ina": "ia", "ind": "id", "ipk": "ik", "ita": "it",
    "jav": "jv", "jpn": "ja", "kal": "kl", "kan": "kn",
    "kas": "ks", "kaz": "kk", "khm": "km", "kik": "ki",
    "kin": "rw", "kir": "ky", "kom": "kv", "kon": "kg",
    "kor": "ko", "kua": "kj", "kur": "ku", "lao": "lo",
    "lat": "la", "lav": "lv", "lim": "li", "lin": "ln",
    "lit": "lt", "ltz": "lb", "lub": "lu", "lug": "lg",
    "mac": "mk", "mkd": "mk", "mah": "mh", "mal": "ml",
    "mao": "mi", "mri": "mi", "mar": "mr", "may": "ms",
    "msa": "ms", "mlg": "mg", "mlt": "mt", "mon": "mn",
    "nau": "na", "nav": "nv", "nbl": "nr", "nde": "nd",
    "ndo": "ng", "nep": "ne", "nno": "nn", "nob": "nb",
    "nor": "no", "nya": "ny", "oci": "oc", "oji": "oj",
    "ori": "or", "orm": "om", "oss": "os", "pan": "pa",
    "per": "fa", "fas": "fa", "pli": "pi", "pol": "pl",
    "por": "pt", "pus": "ps", "que": "qu", "roh": "rm",
    "rum": "ro", "ron": "ro", "run": "rn", "rus": "ru",
    "sag": "sg", "san": "sa", "sin": "si", "slo": "sk",
    "slk": "sk", "slv": "sl", "smo": "sm", "sna": "sn",
    "som": "so", "sot": "st", "spa": "es", "srd": "sc",
    "srp": "sr", "ssw": "ss", "sun": "su", "swa": "sw",
    "swe": "sv", "tah": "ty", "tam": "ta", "tat": "tt",
    "tel": "te", "tgk": "tg", "tgl": "tl", "tha": "th",
    "tib": "bo", "bod": "bo", "tir": "ti", "ton": "to",
    "tsn": "tn", "tso": "ts", "tuk": "tk", "tur": "tr",
    "twi": "tw", "uig": "ug", "ukr": "uk", "urd": "ur",
    "uzb": "uz", "vie": "vi", "vol": "vo", "wel": "cy",
    "cym": "cy", "wln": "wa", "wol": "wo", "xho": "xh",
    "yid": "yi", "yor": "yo", "zha": "za", "zul": "zu",
}


def to_two_letter(raw: str) -> str:
    """Fold a language code to its two-letter form when known
    ("eng" -> "en", "tel" -> "te"); two-letter codes and unknown
    codes pass through unchanged. A region/script subtag ("zh-Hans")
    is dropped — the base language is what downstream compares."""
    code = (raw or "").strip().lower()
    if "-" in code:
        code = code.split("-", 1)[0]
    return ISO_639_2_TO_1.get(code, code)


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
     # ExtraBold (800), not Bold (700): Telugu's conjunct subscripts
     # are a fraction of the main glyph, and at caption sizes Bold
     # leaves them too thin to tell apart. Verified 2026-11-24 by
     # rendering the same conjuncts in Bold / ExtraBold / Black at
     # 1080x1920: ExtraBold keeps every subscript distinct; Black
     # starts to fill the smallest counters in. The ASS still sets
     # Bold=1 — fontconfig resolves the ExtraBold family to this file
     # either way (verified by ink measurement).
     "font_family": "Noto Sans Telugu ExtraBold", "font_file": "NotoSansTelugu-ExtraBold.ttf", "is_active": True, "is_default": False,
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
    captions for this language. Resolved by resolve_caption_font():
    the language's own font when it has one, else a bundled font for
    the same script — never a Latin-only font for a non-Latin script.
    Raises ValueError when no bundled font can render the language
    (callers that must not fail use resolve_caption_font() instead
    and render without burned-in captions). The old behaviour —
    silently falling back to the default (English) font for any
    unknown code — burned e.g. Hebrew text in a Latin font, which
    prints tofu boxes; that silent fallback is gone (2026-11-25)."""
    resolved = resolve_caption_font(code)
    if resolved["status"] == "unsupported":
        raise ValueError(resolved["message"])
    return resolved["font_family"], resolved["font_file"]


# --- Caption font registry (backend/app/caption_fonts.json) -----------------
# Shipped file listing every bundled caption font per language:
# {"version": 1, "languages": {"te": {"sample": "...", "fonts": [
#   {"file", "family", "weight", "recommended", "libass_factor",
#    "license", "source"}]}}}. Lists are ordered recommended-first.
# ``libass_factor`` is measured per font from its WIN metrics
# (upem / (OS/2 usWinAscent + usWinDescent)) — see
# caption_style.libass_factor_for_font: libass makes the ASS size
# equal the font's win line height, NOT its hhea metrics (verified
# 2026-11-24; the two agree for Noto fonts but differ widely
# elsewhere). It is FONT-DEPENDENT, never the global 0.75. Fonts
# whose factor falls outside [0.6, 1.0] are rejected for caption
# use and never appear here (e.g. Baloo Tammudu 2 at 0.44, Mandali
# at 0.51 — hhea-era figures; the win-measured rejects are listed
# in the registry build report).
FONTS_REGISTRY_PATH = Path(__file__).resolve().parent / "caption_fonts.json"

_registry_cache: dict | None = None
_registry_mtime: float | None = None


def load_font_registry() -> dict:
    """The shipped font registry (cached; re-read when the file
    changes). Returns {} when the file is absent or unreadable —
    callers treat that as 'no fonts listed', never as a crash."""
    global _registry_cache, _registry_mtime
    try:
        mtime = FONTS_REGISTRY_PATH.stat().st_mtime
    except OSError:
        return {}
    if _registry_cache is not None and _registry_mtime == mtime:
        return _registry_cache
    try:
        with open(FONTS_REGISTRY_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
    _registry_cache = data if isinstance(data, dict) else {}
    _registry_mtime = mtime
    return _registry_cache


def fonts_for_language(code: str) -> dict | None:
    """{"sample", "fonts": [...]} for a language code, or None when
    the language has no registry entry. The font list is ordered
    recommended-first."""
    code = normalise_code(code)
    langs = load_font_registry().get("languages") or {}
    entry = langs.get(code)
    if not isinstance(entry, dict):
        return None
    fonts = [dict(x) for x in (entry.get("fonts") or []) if isinstance(x, dict)]
    fonts.sort(key=lambda x: (not bool(x.get("recommended")), x.get("file") or ""))
    return {"sample": entry.get("sample") or "", "fonts": fonts}


def font_registry_entry(font_file: str) -> dict | None:
    """The registry entry for one font file (any language), or None
    when the file is not listed — unlisted files are never served
    and never selectable, so a stray file in worker/fonts/ cannot
    be reached through the API."""
    name = (font_file or "").strip()
    if not name or name != Path(name).name:
        return None
    for lang in (load_font_registry().get("languages") or {}).values():
        if not isinstance(lang, dict):
            continue
        for entry in (lang.get("fonts") or []):
            if isinstance(entry, dict) and entry.get("file") == name:
                return dict(entry)
    return None


def font_libass_factor(font_file: str) -> float | None:
    """The measured libass factor for a font file, or None when the
    file is not in the registry / the factor is out of range."""
    entry = font_registry_entry(font_file)
    if entry is None:
        return None
    try:
        factor = float(entry.get("libass_factor"))
    except (TypeError, ValueError):
        return None
    if not 0.6 <= factor <= 1.0:
        return None
    return factor


# --- Scribe transcription languages vs caption fonts (2026-11-25) -----------
# "All languages" means two different things, and the audit keeps them
# apart: TRANSCRIPTION covers Scribe's 100 languages below (verified
# 2026-11-25 against ElevenLabs' Scribe v3 language list — the
# AllModels mirror of the Scribe v3 model card lists exactly these
# 100 codes; ElevenLabs' own docs say "90+" and its FLEURS accuracy
# figures cover 102 languages, but the named catalog is these 100,
# and the language registry — not any marketing number — is the only
# source the app ever reports).
# BURNED-IN CAPTIONS cover the 34 languages in caption_fonts.json
# natively (26 on 2026-11-25, +8 on 2026-11-26: Amharic, Hebrew,
# Armenian, Georgian, Khmer, Lao, Burmese, Sinhala — see
# docs/caption-fonts-11-build-report-2026-11-26.md). The other 66
# Scribe languages fall into two groups:
#   * script fallback (63): no font of their own, but a BUNDLED font
#     for the same script renders their text correctly. Every claim
#     below was verified by checking the needed glyphs against the
#     font's cmap with fontTools on 2026-11-25 (see
#     tests/test_caption_language_fallback.py) — not guessed from the
#     script name. Only bundled worker/fonts/ files already listed
#     in the registry are used, so the fallback works on any deploy
#     and every fallback font has a measured libass factor.
#   * unsupported (3): Pashto, Sindhi, Kurdish-Sorani — no bundled
#     font covers their Arabic-script letters within the libass
#     factor rule ([0.6, 1.0] from WIN metrics). Noto Naskh Arabic
#     covers every letter they need, but its factor is 0.4904
#     (google/fonts build) / 0.5872 (OS-shipped static build), and
#     every other full-coverage OFL Arabic font measured is also
#     below 0.6 — see the 2026-11-26 build report for the full
#     table and the decision still owed. Those renders keep the
#     video + the SRT transcript and burn NO captions, with a
#     plain message recorded on the clip (never a silent wrong font).
# The dev VM's system Noto directory happens to hold fonts for the
# remaining unsupported scripts, but they are NOT bundled, NOT in
# the registry and have no measured libass factor — the render must
# not depend on them. To move a language out of UNSUPPORTED, bundle
# its proper font (registry entry with a WIN-measured libass factor
# inside [0.6, 1.0]) and move it to the native list.
SCRIBE_LANGUAGES: dict[str, str] = {
    "af": "Afrikaans", "am": "Amharic", "ar": "Arabic", "hy": "Armenian",
    "as": "Assamese", "ast": "Asturian", "az": "Azerbaijani",
    "be": "Belarusian", "bn": "Bengali", "bs": "Bosnian",
    "bg": "Bulgarian", "my": "Burmese", "yue": "Cantonese",
    "ca": "Catalan", "ceb": "Cebuano", "ny": "Chichewa",
    "hr": "Croatian", "cs": "Czech", "da": "Danish", "nl": "Dutch",
    "en": "English", "et": "Estonian", "fil": "Filipino",
    "fi": "Finnish", "fr": "French", "ff": "Fulah", "gl": "Galician",
    "lg": "Ganda", "ka": "Georgian", "de": "German", "el": "Greek",
    "gu": "Gujarati", "ha": "Hausa", "he": "Hebrew", "hi": "Hindi",
    "hu": "Hungarian", "is": "Icelandic", "ig": "Igbo",
    "id": "Indonesian", "ga": "Irish", "it": "Italian",
    "ja": "Japanese", "jv": "Javanese", "kea": "Kabuverdianu",
    "kn": "Kannada", "kk": "Kazakh", "km": "Khmer", "ko": "Korean",
    "ku": "Kurdish", "ky": "Kyrgyz", "lo": "Lao", "lv": "Latvian",
    "ln": "Lingala", "lt": "Lithuanian", "luo": "Luo",
    "lb": "Luxembourgish", "mk": "Macedonian", "ms": "Malay",
    "ml": "Malayalam", "mt": "Maltese", "zh": "Mandarin Chinese",
    "mi": "Maori", "mr": "Marathi", "mn": "Mongolian", "ne": "Nepali",
    "nso": "Northern Sotho", "no": "Norwegian", "oc": "Occitan",
    "or": "Odia", "ps": "Pashto", "fa": "Persian", "pl": "Polish",
    "pt": "Portuguese", "pa": "Punjabi", "ro": "Romanian",
    "ru": "Russian", "sr": "Serbian", "sn": "Shona", "sd": "Sindhi",
    "si": "Sinhala", "sk": "Slovak", "sl": "Slovenian",
    "so": "Somali", "es": "Spanish", "sw": "Swahili", "sv": "Swedish",
    "ta": "Tamil", "tg": "Tajik", "te": "Telugu", "th": "Thai",
    "tr": "Turkish", "uk": "Ukrainian", "umb": "Umbundu",
    "ur": "Urdu", "uz": "Uzbek", "vi": "Vietnamese", "cy": "Welsh",
    "wo": "Wolof", "xh": "Xhosa", "zu": "Zulu",
}

# Scribe languages with no native caption font, grouped by the script
# a BUNDLED font genuinely covers (cmap-verified 2026-11-25):
#  - Latin (50): Noto Sans covers Latin + Latin Extended-A/B fully,
#    including Polish/Czech/Romanian diacritics and African IPA
#    letters (Hausa, Igbo, Fulah, Lingala, Wolof).
#  - Cyrillic (9): Noto Sans covers Cyrillic fully, including the
#    Kazakh/Kyrgyz/Tajik/Mongolian extra letters. Serbian is written
#    in Latin AND Cyrillic — Noto Sans covers both, so either way
#    renders. Same for Uzbek (Latin + Cyrillic) and Kazakh.
#  - Greek (1): Noto Sans covers Greek fully.
#  - Devanagari (1): Nepali uses the same script as Hindi/Marathi.
#  - Arabic (1): Persian ONLY — Almarai covers every Persian letter
#    (peh, tcheh, zheh, gaf). It does NOT cover Pashto, Sindhi or
#    Kurdish letters, so those three stay unsupported below.
#  - Han (1): Cantonese is written in Chinese characters; Noto Sans
#    SC covers the Traditional characters Cantonese uses (verified,
#    including the Cantonese-only 嘅).
_LATIN_SCRIPT_CODES = (
    "af", "ast", "az", "bs", "ca", "ceb", "cs", "cy", "da", "et",
    "ff", "fi", "fil", "ga", "gl", "ha", "hr", "hu", "ig", "is",
    "it", "jv", "kea", "lb", "lg", "ln", "lt", "luo", "lv", "mi",
    "ms", "mt", "nl", "no", "nso", "ny", "oc", "pl", "ro", "sk",
    "sl", "sn", "so", "sv", "sw", "umb", "uz", "wo", "xh", "zu",
)
_CYRILLIC_SCRIPT_CODES = ("be", "bg", "kk", "ky", "mk", "mn", "sr", "tg", "uk")
SCRIPT_FALLBACK_FONTS: dict[str, tuple[str, str, str]] = {
    **{c: ("Noto Sans", "NotoSans-Bold.ttf", "Latin") for c in _LATIN_SCRIPT_CODES},
    **{c: ("Noto Sans", "NotoSans-Bold.ttf", "Cyrillic") for c in _CYRILLIC_SCRIPT_CODES},
    "el": ("Noto Sans", "NotoSans-Bold.ttf", "Greek"),
    "ne": ("Noto Sans Devanagari", "NotoSansDevanagari-Bold.ttf", "Devanagari"),
    "fa": ("Almarai ExtraBold", "Almarai-ExtraBold.ttf", "Arabic"),
    "yue": ("Noto Sans SC", "NotoSansSC-Bold.ttf", "Han"),
}

# Scribe languages no bundled font can render within the libass
# factor rule. Three use the Arabic script but the only bundled
# Arabic fonts (Almarai, Markazi Text, Tajawal) are missing letters
# they need every day — Pashto (teh, hah, ddal, rreh, ...), Sindhi
# (teh, thah, bhah, ...), Kurdish-Sorani (rreh, lleh, ...). Noto
# Naskh Arabic covers all of them, but its WIN-measured libass
# factor (0.4904 / 0.5872) is below the 0.6 floor, so it is NOT
# bundled — see the 2026-11-26 build report. Kurdish and Sindhi
# are also written in Latin script in some regions: when the actual
# caption text is Latin, the resolver below renders it with Noto
# Sans instead (see resolve_caption_font).
UNSUPPORTED_CAPTION_LANGUAGES: dict[str, str] = {
    "ps": "Pashto", "sd": "Sindhi", "ku": "Kurdish",
}

# Languages whose script depends on the actual text, not the code:
# Kurdish (Sorani = Arabic script, Kurmanji = Latin) and Sindhi
# (Pakistan = Arabic script, India = Devanagari/Latin). The resolver
# looks at the caption text for these two; with no text it assumes
# the majority Arabic-script form, i.e. unsupported.
_TEXT_SCRIPT_CODES = ("ku", "sd")

# Unicode ranges used to tell one script from another in caption
# text (letters only; digits/punctuation/spaces never count). Only
# scripts a bundled font fully covers get a fallback here — Arabic
# text for an unknown language stays unsupported, because the
# bundled Arabic font does not cover every Arabic-script language.
_SCRIPT_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    "latin": ((0x0041, 0x005A), (0x0061, 0x007A), (0x00C0, 0x024F),
              (0x1E00, 0x1EFF), (0x0300, 0x036F)),
    "cyrillic": ((0x0400, 0x04FF), (0x0500, 0x052F)),
    "greek": ((0x0370, 0x03FF), (0x1F00, 0x1FFF)),
    "devanagari": ((0x0900, 0x097F),),
    "han": ((0x3400, 0x4DBF), (0x4E00, 0x9FFF)),
    "arabic": ((0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF),
               (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)),
}
_SCRIPT_FONTS: dict[str, tuple[str, str]] = {
    "latin": ("Noto Sans", "NotoSans-Bold.ttf"),
    "cyrillic": ("Noto Sans", "NotoSans-Bold.ttf"),
    "greek": ("Noto Sans", "NotoSans-Bold.ttf"),
    "devanagari": ("Noto Sans Devanagari", "NotoSansDevanagari-Bold.ttf"),
    "han": ("Noto Sans SC", "NotoSansSC-Bold.ttf"),
}


def _dominant_script(text: str) -> str:
    """The script most letters in ``text`` belong to ("latin",
    "cyrillic", "greek", "devanagari", "han", "arabic"), or "" when
    the text has no letters from any of them. Used only to pick a
    fallback font for a language whose script is not fixed by its
    code (Kurdish, Sindhi) and for codes no list knows (a Whisper
    detection outside Scribe's 100, e.g. Latin "la")."""
    counts: dict[str, int] = {name: 0 for name in _SCRIPT_RANGES}
    for ch in (text or ""):
        cp = ord(ch)
        for name, ranges in _SCRIPT_RANGES.items():
            if any(lo <= cp <= hi for lo, hi in ranges):
                counts[name] += 1
                break
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] > 0 else ""


def resolve_caption_font(code: str, sample_text: str = "") -> dict:
    """How burned-in captions are rendered for ``code``.

    Returns {"code", "name", "status", "font_family", "font_file",
    "script", "message"} where status is:
      * "native" — the language has its own caption font: the
        admin-configured font wins, else the registry's first
        recommended font. ``message`` is "".
      * "script" — no font of its own, but a bundled font for the
        same script renders the text correctly (see
        SCRIPT_FALLBACK_FONTS). ``message`` says which font was
        used, so the clip record can show it.
      * "unsupported" — no bundled font covers the script. The
        font fields are "" and ``message`` is the plain user-facing
        reason: the clip must render WITHOUT burned-in captions
        (SRT transcript still written), never in a wrong font.
    ``sample_text`` (the caption text, when the caller has it) only
    decides Kurdish/Sindhi and otherwise-unknown codes: Latin text
    renders with Noto Sans, Arabic-script text for those languages
    stays unsupported. Without text the language-table answer is
    used, so trigger-time validation (no text yet) stays
    deterministic. Never returns a Latin font for non-Latin text."""
    base = normalise_code(code or "").split("-")[0].lower()
    name = SCRIBE_LANGUAGES.get(base) or ""
    if not name:
        lang = get_language(base)
        name = lang.name if lang is not None else base
    # 1. Admin-configured language: its own font (the admin's pick).
    lang = get_language(base)
    if lang is not None:
        return {"code": base, "name": lang.name, "status": "native",
                "font_family": lang.font_family,
                "font_file": lang.font_file or "NotoSans-Regular.ttf",
                "script": "", "message": ""}
    # 2. Registry entry: a font exists even if the language is not
    #    configured in caption_languages.json (recommended-first).
    entry = fonts_for_language(base)
    if entry is not None and entry.get("fonts"):
        first = entry["fonts"][0]
        return {"code": base, "name": name, "status": "native",
                "font_family": str(first.get("family") or "Noto Sans"),
                "font_file": str(first.get("file") or "NotoSans-Bold.ttf"),
                "script": "", "message": ""}
    # 3. Script fallback from the language table.
    if base in SCRIPT_FALLBACK_FONTS:
        family, font_file, script = SCRIPT_FALLBACK_FONTS[base]
        return {"code": base, "name": name, "status": "script",
                "font_family": family, "font_file": font_file,
                "script": script,
                "message": (f"Captions in {name} use the {script} font "
                            f"({family}) — no {name}-specific caption "
                            f"font is bundled yet.")}
    # 4. Kurdish / Sindhi: the script depends on the actual text.
    if base in _TEXT_SCRIPT_CODES:
        script = _dominant_script(sample_text)
        if script in _SCRIPT_FONTS:
            family, font_file = _SCRIPT_FONTS[script]
            return {"code": base, "name": name, "status": "script",
                    "font_family": family, "font_file": font_file,
                    "script": script,
                    "message": (f"Captions in {name} use the {script.title()} font "
                                f"({family}) — no {name}-specific caption "
                                f"font is bundled yet.")}
        return {"code": base, "name": name, "status": "unsupported",
                "font_family": "", "font_file": "", "script": "Arabic",
                "message": (f"Captions in {name} are not available yet — "
                            f"the bundled Arabic font is missing letters "
                            f"{name} needs. This clip renders without "
                            f"burned-in captions; the transcript is still "
                            f"available to download.")}
    # 5. Otherwise-unknown code (not Scribe, not in the registry):
    #    Whisper can detect languages outside Scribe's 100. When the
    #    actual text is in a script a bundled font fully covers
    #    (Latin/Cyrillic/Greek/Devanagari/Han), render it with that
    #    font; Arabic-script text stays unsupported (the bundled
    #    Arabic font does not cover every Arabic-script language),
    #    and anything else is unsupported too.
    if base not in SCRIBE_LANGUAGES:
        script = _dominant_script(sample_text)
        if script in _SCRIPT_FONTS:
            family, font_file = _SCRIPT_FONTS[script]
            return {"code": base, "name": name, "status": "script",
                    "font_family": family, "font_file": font_file,
                    "script": script,
                    "message": (f"Captions use the {script.title()} font "
                                f"({family}) — no caption font is bundled "
                                f"for language '{base}'.")}
        if not sample_text.strip():
            return {"code": base, "name": name, "status": "unsupported",
                    "font_family": "", "font_file": "", "script": "",
                    "message": f"Unknown caption language: {base}."}
        return {"code": base, "name": name, "status": "unsupported",
                "font_family": "", "font_file": "", "script": script,
                "message": (f"Captions in {name} are not available yet — "
                            f"no caption font is bundled for this script. "
                            f"This clip renders without burned-in captions; "
                            f"the transcript is still available to download.")}
    # 6. Known Scribe language with no bundled font for its script.
    #    Only Pashto reaches here now (Kurdish/Sindhi are caught by
    #    step 4; the other eight former unsupported languages have
    #    native fonts since 2026-11-26). Pashto is the odd one: an
    #    Arabic font IS bundled, but it is missing letters Pashto
    #    needs every day, so its message says that instead of
    #    claiming no Arabic font exists. The generic return below is
    #    a defensive safety net for any future Scribe language that
    #    lands here.
    if base == "ps":
        return {"code": base, "name": name, "status": "unsupported",
                "font_family": "", "font_file": "", "script": "Arabic",
                "message": (f"Captions in {name} are not available yet — "
                            f"the bundled Arabic font is missing letters "
                            f"{name} needs. This clip renders without "
                            f"burned-in captions; the transcript is still "
                            f"available to download.")}
    return {"code": base, "name": name, "status": "unsupported",
            "font_family": "", "font_file": "", "script": "",
            "message": (f"Captions in {name} are not available yet — "
                        f"no caption font is bundled for this script. "
                        f"This clip renders without burned-in captions; "
                        f"the transcript is still available to download.")}


def set_language_font(code: str, font_file: str) -> CaptionLanguage:
    """Admin font pick: validate ``font_file`` is in that language's
    registry list (ValueError otherwise — the endpoint answers 422),
    then update caption_languages.json font_family + font_file from
    the registry entry. The language's other settings are untouched,
    and the current defaults stay as-is unless an admin changes them
    through this call."""
    code = normalise_code(code)
    lang = get_language(code)
    if lang is None:
        raise ValueError(f"Unknown caption language: {code}.")
    entry = fonts_for_language(code)
    if entry is None:
        raise ValueError(f"No fonts registered for caption language: {code}.")
    match = next((x for x in entry["fonts"] if x.get("file") == (font_file or "").strip()), None)
    if match is None:
        raise ValueError(
            f"Font {font_file!r} is not registered for language {code}. "
            "Pick one from GET /api/captions/languages/{code}/fonts."
        )
    languages = load_languages()
    for i, item in enumerate(languages):
        if item.code != code:
            continue
        merged = item.model_dump()
        merged["font_family"] = str(match.get("family") or item.font_family)
        merged["font_file"] = str(match["file"])
        updated = CaptionLanguage(**merged)
        languages[i] = updated
        _save(languages)
        return updated
    raise ValueError(f"Unknown caption language: {code}.")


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
