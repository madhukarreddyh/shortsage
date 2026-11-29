"""Phase 5 (A) — caption translation.

One AI translation per (clip, language), stored in
``backend/data/caption_translations.json`` (gitignored user data,
same atomic-write pattern as ``clip_reframes.json`` in reframe.py).
One record per (clip_id, language):

    {clip_id, language, source_language,
     segments: [{start, end, text}] (clip-relative, timestamps
       preserved EXACTLY from the source segments),
     status ("ready"), tokens_used, tokens_estimated (bool),
     provider_source ("ai" / "openrouter" / "custom:..." — internal
       only, never shown to users), transcript_hash,
     mixed_language (bool), created_at, updated_at, edited (bool)}

Rules (all server-side, never trusted from the client):
- Translation ONLY happens when the user picks a language and
  presses "Translate captions" — there is no auto-translate on
  render or anywhere else. The endpoint REQUIRES target_language.
- ONE batched AI call per translation (all segments, numbered,
  with timestamps for context; the model returns translated text
  only, same order/count). Timestamps are NEVER taken from the
  model — they are copied from the source segments.
- The AI call goes through ``ai_providers.generate_text_with_fallback``
  only — never a provider SDK directly. The provider name is never
  shown to users ("AI translation").
- Cache: transcript_hash = sha256 of the source segments JSON
  (start/end/text) + target language. A matching stored translation
  is returned WITHOUT calling the AI. A changed transcript changes
  the hash and re-translates.
- Tokens: the provider's reported usage when available, else an
  estimate (chars / 4) with tokens_estimated=True. Per-user weekly
  usage is tracked in ``backend/data/translation_usage.json`` and
  capped by the admin setting (default 20000 tokens/week, admin
  GET/PATCH /api/admin/translation/settings, audit-logged). The week
  is the user's billing-anchored week — the same anchor as the
  minutes system (usage_limits.week_window with the user's email).
- Plan gate: Studio Pro and above (plans.translation_enabled),
  mirroring reframe.require_face_tracking — 422 naming Studio Pro.
  Flag "translation" OFF -> 503 with the flag message.
- Translated segments have NO word timestamps, so they render as
  sentence captions (words_usable() returns False without words) —
  that is correct and honest; the UI says so.
- A re-render with a translation (kind="translation_render") is a
  render only: temp-file + replace-on-success like restyle, NO
  re-transcribe, NO new AI call, and the real render seconds are
  recorded in the safety budget (kind="rerender"). Translation AI
  time does NOT count toward the render budget (it is not a render).
"""
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

# --- tuning (config values, not hardcoded magic in the call sites) ----
DEFAULT_WEEKLY_TOKEN_CAP = 20000
MAX_WEEKLY_TOKEN_CAP = 1_000_000
# Max characters per caption line, per target language. Config in
# this module — never hardcoded in the UI.
LINE_LIMITS = {"en": 42, "hi": 36, "te": 36}
DEFAULT_LINE_LIMIT = 42
MAX_OUTPUT_TOKENS = 4096
# The label the UI shows on every translated track.
AI_LABEL = "AI translation. Please review before publishing."

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_TRANSLATIONS_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
TRANSLATIONS_PATH = DATA_DIR / "caption_translations.json"
USAGE_PATH = DATA_DIR / "translation_usage.json"
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def line_limit(language: str) -> int:
    """Max characters per caption line for the target language."""
    return int(LINE_LIMITS.get((language or "").lower(), DEFAULT_LINE_LIMIT))


# --- plan gate ---------------------------------------------------------------

def translation_allowed(plan) -> bool:
    """True when the plan (Plan model or dict) enables translation."""
    if plan is None:
        return False
    if isinstance(plan, dict):
        return bool(plan.get("translation_enabled"))
    return bool(getattr(plan, "translation_enabled", False))


def require_translation(plan) -> None:
    """Raise ValueError (API maps to 422) naming the plan needed when
    the user's plan does not include caption translation."""
    if translation_allowed(plan):
        return
    name = "Free"
    if plan is not None:
        name = (plan.get("name") if isinstance(plan, dict)
                else getattr(plan, "name", None)) or "Free"
    raise ValueError(
        f"Caption translation needs the Studio Pro plan or above. Your {name} plan "
        f"does not include it — upgrade to Studio Pro to translate captions.")


# --- language validation ------------------------------------------------------

def validate_target_language(code: str):
    """Return the CaptionLanguage for a translation target, or raise
    ValueError (API maps to 422) for an unknown / disabled language
    or one that does not support translation."""
    from . import captions as captions_mod

    if not (code or "").strip():
        raise ValueError("Choose a language to translate the captions into.")
    norm = captions_mod.normalise_code(code)
    lang = captions_mod.get_language(norm)
    if lang is None:
        raise ValueError(f"Unknown caption language: {norm}.")
    if not lang.is_active:
        raise ValueError(f"Caption language {norm} ({lang.name}) is disabled by the admin.")
    if not lang.supports_translation:
        raise ValueError(f"Caption language {norm} ({lang.name}) does not support translation.")
    return lang


# --- admin settings (weekly token cap) ---------------------------------------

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


def get_settings() -> dict:
    """The translation admin settings (weekly token cap)."""
    section = _load_settings_all().get("translation") or {}
    try:
        cap = int(section.get("weekly_token_cap", DEFAULT_WEEKLY_TOKEN_CAP))
    except (TypeError, ValueError):
        cap = DEFAULT_WEEKLY_TOKEN_CAP
    cap = max(0, min(MAX_WEEKLY_TOKEN_CAP, cap))
    return {"weekly_token_cap": cap}


def set_settings(updates: dict) -> dict:
    """Store admin translation settings (validated). Partial updates
    keep the previously stored values. Returns the merged settings."""
    if not isinstance(updates, dict):
        raise ValueError("Translation settings must be an object.")
    current = get_settings()
    merged = dict(current)
    if "weekly_token_cap" in updates:
        try:
            cap = int(updates["weekly_token_cap"])
        except (TypeError, ValueError):
            raise ValueError("weekly_token_cap must be a whole number of tokens.") from None
        if cap < 0 or cap > MAX_WEEKLY_TOKEN_CAP:
            raise ValueError(
                f"weekly_token_cap must be between 0 and {MAX_WEEKLY_TOKEN_CAP} tokens.")
        merged["weekly_token_cap"] = cap
    data = _load_settings_all()
    data["translation"] = merged
    _save_settings_all(data)
    return dict(merged)


# --- token usage (per user per billing-anchored week) --------------------------

def _load_usage() -> dict:
    if USAGE_PATH.exists():
        try:
            with open(USAGE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            return {"users": {}}
    return {"users": {}}


def _save_usage(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = USAGE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)
    os.replace(tmp, USAGE_PATH)


def current_week_start_iso(email: str) -> str:
    """ISO start of the user's current usage week — the billing-anchored
    week, the same anchor as the minutes system (usage_limits)."""
    from . import usage_limits as usage_limits_mod

    tz = usage_limits_mod.get_timezone(email or "")
    start, _end = usage_limits_mod.week_window(tz, email=email or None)
    return start.isoformat()


def tokens_used_this_week(email: str) -> int:
    """Tokens this user has spent on translation in the current week."""
    email = (email or "").strip().lower()
    week = current_week_start_iso(email)
    return int((_load_usage()["users"].get(email) or {}).get(week) or 0)


def check_token_cap(email: str, tokens_needed: int) -> dict:
    """Raise ValueError (API maps to 422) when the estimated tokens
    would take the user over this week's cap. Returns
    {cap, used, remaining} otherwise."""
    cap = get_settings()["weekly_token_cap"]
    used = tokens_used_this_week(email)
    if used + int(tokens_needed) > cap:
        raise ValueError(
            f"Translation token cap reached: this week's cap is {cap} tokens "
            f"and you have already used {used} — this translation needs about "
            f"{int(tokens_needed)} more. The cap resets next week; ask an admin "
            f"to raise it if you need more.")
    return {"cap": cap, "used": used, "remaining": cap - used}


def record_token_usage(email: str, tokens: int) -> dict:
    """Add tokens to the user's current-week usage. Returns
    {week_start, tokens_used}."""
    email = (email or "").strip().lower()
    week = current_week_start_iso(email)
    store = _load_usage()
    users = store.setdefault("users", {})
    entry = users.setdefault(email, {})
    entry[week] = int(entry.get(week) or 0) + max(0, int(tokens))
    _save_usage(store)
    return {"week_start": week, "tokens_used": entry[week]}


def list_usage() -> list[dict]:
    """Per-user weekly token usage for the admin page: one row per
    user with usage in their current week."""
    cap = get_settings()["weekly_token_cap"]
    rows = []
    for email, weeks in _load_usage()["users"].items():
        week = current_week_start_iso(email)
        used = int((weeks or {}).get(week) or 0)
        rows.append({"user_email": email, "week_start": week,
                     "tokens_used": used, "weekly_token_cap": cap,
                     "tokens_remaining": max(0, cap - used)})
    rows.sort(key=lambda r: (-r["tokens_used"], r["user_email"]))
    return rows


# --- translation store ---------------------------------------------------------

def _load_store() -> dict:
    if TRANSLATIONS_PATH.exists():
        try:
            with open(TRANSLATIONS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("translations"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            return {"translations": {}}
    return {"translations": {}}


def _save_store(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = TRANSLATIONS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)
    os.replace(tmp, TRANSLATIONS_PATH)


def _key(clip_id: str, language: str) -> str:
    return f"{clip_id}:{language}"


def transcript_hash(source_segments: list, target_language: str) -> str:
    """sha256 of the source segments JSON (start/end/text) + target
    language. A changed transcript changes the hash and re-translates."""
    payload = {
        "segments": [
            {"start": round(float(s.get("start") or 0), 3),
             "end": round(float(s.get("end") or 0), 3),
             "text": str(s.get("text") or "").strip()}
            for s in (source_segments or [])
        ],
        "target": target_language,
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def public_view(record: dict) -> dict:
    """A translation record as the API shows it: provider_source is
    internal only and never leaves the server."""
    if not record:
        return record
    out = {k: v for k, v in record.items() if k != "provider_source"}
    out["ai_label"] = AI_LABEL
    return out


def get_translation(clip_id: str, language: str) -> dict | None:
    """The stored translation for (clip, language), or None."""
    return _load_store()["translations"].get(_key(clip_id, language))


def list_translations(clip_id: str) -> list[dict]:
    """All stored translations for a clip (public view)."""
    out = []
    for key, rec in _load_store()["translations"].items():
        if key.startswith(f"{clip_id}:"):
            out.append(public_view(rec))
    out.sort(key=lambda r: r.get("language") or "")
    return out


def save_translation(record: dict) -> dict:
    """Persist a translation record. Returns the stored record."""
    store = _load_store()
    store.setdefault("translations", {})[_key(record["clip_id"], record["language"])] = record
    _save_store(store)
    return record


# --- mixed-language detection + line splitting ---------------------------------

def detect_mixed_language(segments: list) -> bool:
    """True when the source segments use more than one script
    (Latin vs Devanagari vs Telugu) — the UI labels the translation
    beta. A segment's script is the script of its letters; a segment
    with no letters in any of the three scripts counts as none."""
    scripts: set[str] = set()
    for seg in segments or []:
        text = str(seg.get("text") or "")
        if _DEVANAGARI_RE.search(text):
            scripts.add("devanagari")
        if _TELUGU_RE.search(text):
            scripts.add("telugu")
        if _LATIN_RE.search(text):
            scripts.add("latin")
    return len(scripts) > 1


def _split_long_segment(segment: dict, limit: int) -> list[dict]:
    """Split one translated segment whose text is longer than the
    per-language line limit into multiple timed pieces at word
    boundaries, dividing the time proportionally to each piece's
    character length. A single word longer than the limit is hard-
    split. The pieces cover exactly the source time span."""
    text = str(segment.get("text") or "").strip()
    start = float(segment.get("start") or 0)
    end = float(segment.get("end") or 0)
    duration = max(end - start, 0.0)
    if len(text) <= limit or duration <= 0:
        return [{"start": round(start, 3), "end": round(end, 3), "text": text}]
    # Pack words into lines of at most `limit` characters.
    lines: list[str] = []
    current = ""
    for word in text.split():
        while len(word) > limit:
            # Hard-split an over-long word; flush the current line first.
            if current:
                lines.append(current)
                current = ""
            lines.append(word[:limit])
            word = word[limit:]
        candidate = f"{current} {word}".strip() if current else word
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) <= 1:
        return [{"start": round(start, 3), "end": round(end, 3), "text": text}]
    total_chars = sum(len(ln) for ln in lines) or 1
    out = []
    cursor = start
    for i, line in enumerate(lines):
        share = len(line) / total_chars
        piece_end = end if i == len(lines) - 1 else cursor + duration * share
        out.append({"start": round(cursor, 3), "end": round(piece_end, 3),
                    "text": line})
        cursor = piece_end
    return out


def split_long_segments(segments: list, language: str) -> list[dict]:
    """Apply the per-language line-length rule to every segment."""
    limit = line_limit(language)
    out: list[dict] = []
    for seg in segments or []:
        out.extend(_split_long_segment(seg, limit))
    return out


# --- the AI call ----------------------------------------------------------------

def estimate_tokens(prompt_chars: int, response_chars: int) -> int:
    """Rough token estimate (chars / 4) — used when the provider
    does not report usage, and for the pre-call cap check."""
    return max(1, int(math.ceil((max(0, prompt_chars) + max(0, response_chars)) / 4)))


def build_prompt(source_segments: list, source_lang_name: str,
                 target_lang_name: str) -> str:
    """ONE batched prompt: all segments, numbered, with their
    timestamps for context. The model must return the SAME segment
    order/count with translated text only — timestamps are never
    taken from the model."""
    lines = []
    for i, seg in enumerate(source_segments, 1):
        lines.append(
            f"{i}. [{float(seg.get('start') or 0):.2f}s - {float(seg.get('end') or 0):.2f}s] "
            f"{str(seg.get('text') or '').strip()}")
    numbered = "\n".join(lines)
    return (
        f"Translate the following {source_lang_name} video captions into {target_lang_name}. "
        f"These are spoken captions for short vertical videos: keep the meaning, keep it natural "
        f"spoken {target_lang_name}, do not add explanations, do not drop any segment.\n"
        f"Return ONLY a JSON array of strings, one translated string per segment, in the SAME "
        f"order and with the SAME count as the input ({len(source_segments)} strings). "
        f"Do not include timestamps, numbers, or any other text — just the JSON array.\n\n"
        f"{numbered}"
    )


def _strip_fences(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def parse_ai_response(text: str, expected_count: int) -> list[str]:
    """Parse the model's reply strictly: a JSON list of strings
    (or {"translations": [...]} / a list of {"text": ...} objects),
    same length as the input, every item non-empty. Anything else
    raises ValueError with plain words — no partial or fake
    translation is ever stored."""
    cleaned = _strip_fences(text)
    try:
        data = json.loads(cleaned)
    except (json.JSONDecodeError, ValueError):
        raise ValueError(
            "The AI translation came back in a form we could not read — nothing was saved. Please try again.") from None
    if isinstance(data, dict):
        data = data.get("translations")
    if not isinstance(data, list):
        raise ValueError(
            "The AI translation came back in a form we could not read — nothing was saved. Please try again.")
    if len(data) != expected_count:
        raise ValueError(
            f"The AI translation returned {len(data)} lines for {expected_count} caption lines — "
            "nothing was saved. Please try again.")
    out: list[str] = []
    for i, item in enumerate(data):
        if isinstance(item, dict):
            item = item.get("text")
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"The AI translation left caption line {i + 1} empty — nothing was saved. Please try again.")
        out.append(item.strip())
    return out


def translate_segments(source_segments: list, source_lang: str,
                       target_lang: str) -> dict:
    """Translate clip-relative source segments [{start, end, text}]
    into the target language. Returns {segments, tokens_used,
    tokens_estimated, provider_source, mixed_language}. Timestamps
    are copied EXACTLY from the source segments — never from the
    model. Raises ValueError (plain words) on any failure; a failed
    translation is never stored. ``source_lang`` / ``target_lang``
    are language codes; the prompt uses their display names."""
    from . import ai_providers as ai_providers_mod
    from . import captions as captions_mod

    if not isinstance(source_segments, list) or not source_segments:
        raise ValueError("There are no captions to translate for this clip.")
    cleaned: list[dict] = []
    for seg in source_segments:
        try:
            s, e = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("The caption lines for this clip are broken — translation cannot start.") from None
        text = str(seg.get("text") or "").strip()
        if not text or e <= s:
            raise ValueError("The caption lines for this clip are broken — translation cannot start.") from None
        cleaned.append({"start": round(s, 3), "end": round(e, 3), "text": text})
    source_name = (captions_mod.get_language(source_lang) or captions_mod.get_default_language()).name
    target_name = (captions_mod.get_language(target_lang) or captions_mod.get_default_language()).name
    prompt = build_prompt(cleaned, source_name, target_name)
    try:
        reply, source, usage = ai_providers_mod.generate_text_with_fallback(
            prompt, max_output_tokens=MAX_OUTPUT_TOKENS)
    except ValueError as e:
        raise ValueError(f"Translation failed: {e}") from e
    if not (reply or "").strip():
        raise ValueError("Translation failed: the AI provider returned an empty reply.")
    translated_texts = parse_ai_response(reply, len(cleaned))
    # Timestamps are copied from the source — the model never sets them.
    translated = [
        {"start": seg["start"], "end": seg["end"], "text": text}
        for seg, text in zip(cleaned, translated_texts)
    ]
    translated = split_long_segments(translated, target_lang)
    total_tokens = 0
    if isinstance(usage, dict):
        try:
            total_tokens = int(usage.get("total_tokens") or 0)
        except (TypeError, ValueError):
            total_tokens = 0
    estimated = False
    if total_tokens <= 0:
        total_tokens = estimate_tokens(len(prompt), len(reply))
        estimated = True
    return {
        "segments": translated,
        "tokens_used": total_tokens,
        "tokens_estimated": estimated,
        "provider_source": source,
        "mixed_language": detect_mixed_language(cleaned),
    }


# --- clip segments + cache ------------------------------------------------------

def get_clip_source(clip_id: str) -> tuple[str, dict, str, list[dict]]:
    """(project_id, clip, source_language, clip-relative source
    segments) for a clip. Raises ValueError when the clip is unknown
    or has no captions to translate."""
    from . import analysis as analysis_mod
    from . import render as render_mod

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    clip_segments = render_mod.clip_segments(
        segments, float(clip.get("start") or 0), float(clip.get("end") or 0))
    if not clip_segments:
        raise ValueError("This clip has no captions to translate.")
    source_lang = (clip.get("caption_code") or "en")
    return project_id, clip, source_lang, clip_segments


def estimate_translation_tokens(source_segments: list, source_lang: str,
                                target_lang: str) -> int:
    """Token estimate for a translation before the AI is called
    (prompt chars + source chars, / 4) — the cap pre-check uses this
    so an over-cap translation is refused with a 422 before any AI
    call is made."""
    from . import captions as captions_mod

    source_name = (captions_mod.get_language(source_lang)
                   or captions_mod.get_default_language()).name
    target_name = (captions_mod.get_language(target_lang)
                   or captions_mod.get_default_language()).name
    prompt_chars = len(build_prompt(source_segments, source_name, target_name))
    source_chars = sum(len(str(s.get("text") or "")) for s in (source_segments or []))
    return estimate_tokens(prompt_chars, source_chars)


def get_or_translate(clip_id: str, target_language: str, user_email: str,
                     source_segments: list | None = None,
                     source_lang: str | None = None) -> tuple[dict, bool]:
    """Return (record, cached). A stored translation whose hash
    matches the current transcript is returned WITHOUT calling the
    AI; otherwise the AI is called, the usage recorded against the
    weekly cap, and the new record stored. Raises ValueError on any
    failure (cap, AI error, bad reply) — nothing partial is stored."""
    target = validate_target_language(target_language)
    if source_segments is None or source_lang is None:
        _pid, _clip, source_lang, source_segments = get_clip_source(clip_id)
    if (source_lang or "").lower() == target.code.lower():
        raise ValueError(
            f"These captions are already in {target.name} — pick a different language to translate into.")
    h = transcript_hash(source_segments, target.code)
    existing = get_translation(clip_id, target.code)
    if existing is not None and existing.get("transcript_hash") == h:
        return existing, True
    # Pre-call cap check on the estimate (prompt + expected reply).
    estimate = estimate_translation_tokens(source_segments, source_lang, target.code)
    check_token_cap(user_email or "", estimate)
    result = translate_segments(source_segments, source_lang, target.code)
    # The pre-check used an estimate; the real usage is recorded
    # after the call (it may differ slightly from the estimate).
    record_token_usage(user_email or "", result["tokens_used"])
    now = _now_iso()
    record = {
        "clip_id": clip_id,
        "language": target.code,
        "source_language": source_lang,
        "segments": result["segments"],
        "status": "ready",
        "tokens_used": result["tokens_used"],
        "tokens_estimated": result["tokens_estimated"],
        "provider_source": result["provider_source"],
        "transcript_hash": h,
        "mixed_language": result["mixed_language"],
        "created_at": (existing or {}).get("created_at") or now,
        "updated_at": now,
        "edited": False,
    }
    save_translation(record)
    return record, False


# --- jobs (queue-worker steps, same shape as reframe / clips_editor) -----------

def trigger_translate(clip_id: str, user_email: str | None,
                      target_language: str) -> dict:
    """Queue a caption translation for one rendered clip. Returns
    {job, queue_position, clip} or raises ValueError (API maps to
    422). The worker checks the cache first — a cached translation
    finishes without any AI call."""
    from . import progress as progress_mod
    from . import queue as queue_mod
    from . import render as render_mod

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be translated — this one did not finish rendering.")
    validate_target_language(target_language)
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="translate",
    )
    progress_mod.JOBS[job["id"]]["translate"] = {
        "clip_id": clip_id, "project_id": project_id,
        "target_language": target_language,
    }
    progress_mod._save()
    queue_pos = queue_mod.enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_translate_job(job_id: str) -> None:
    """Queue-worker step: translate one clip's captions with real
    progress. Cache hit -> done with no AI call. A failed AI call
    fails the job with the real reason — never a fake translation."""
    from . import progress as progress_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("translate") or {}
    clip_id = spec.get("clip_id")
    target_language = spec.get("target_language")
    if not clip_id or not target_language:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Translation stopped: the job has no clip or language.",
                                     error="Translation job is missing its clip or target language.")
        return
    progress_mod.report_progress(job_id, "analysing", stage_fraction=0.2,
                                 message=f"Translating the captions into {target_language}…",
                                 current_clip=1, total_clips=1)
    try:
        _pid, clip, source_lang, source_segments = get_clip_source(clip_id)
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Translation stopped: {e}", error=str(e))
        return
    try:
        record, cached = get_or_translate(
            clip_id, target_language, job.get("user_email") or "",
            source_segments=source_segments, source_lang=source_lang)
    except ValueError as e:
        progress_mod.report_progress(job_id, "analysing", stage_fraction=1.0,
                                     message=f"Translation failed: {e}", error=str(e)[:300])
        return
    progress_mod.report_progress(job_id, "analysing", stage_fraction=1.0,
                                 message=("Translation ready from the saved copy — no AI call needed."
                                          if cached else "Translation ready — please review it before publishing."),
                                 current_clip=1, total_clips=1)
    progress_mod.mark_done(
        job_id,
        "Translation ready from the saved copy." if cached
        else "Translation ready — please review it before publishing.")


def trigger_translation_render(clip_id: str, user_email: str | None,
                               language: str,
                               reservation_id: str | None = None) -> dict:
    """Queue a re-render of ONE rendered clip with a stored
    translation as its captions. Returns {job, queue_position, clip}
    or raises ValueError (API maps to 422). NO re-transcribe, NO new
    AI call — the worker re-renders from the stored translation."""
    from . import progress as progress_mod
    from . import queue as queue_mod
    from . import render as render_mod

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    if (clip.get("status") or "") != "done":
        raise ValueError("Only a rendered clip can be re-rendered — this one did not finish rendering.")
    record = get_translation(clip_id, language)
    if record is None or (record.get("status") or "") != "ready":
        raise ValueError(
            f"No {language} translation is ready for this clip yet — translate the captions first.")
    job = progress_mod.create_job(
        video_name=(clip.get("title") or clip_id),
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(clip.get("duration_sec") or 0),
        size_mb=0,
        total_clips=1,
        demo=False,
        kind="translation_render",
    )
    progress_mod.JOBS[job["id"]]["translation_render"] = {
        "clip_id": clip_id, "project_id": project_id,
        "language": language, "reservation_id": reservation_id,
    }
    progress_mod._save()
    queue_pos = queue_mod.enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clip": clip}


def process_translation_render_job(job_id: str) -> None:
    """Queue-worker step: re-render one clip with a stored
    translation burned in as sentence captions (translated segments
    have no word timestamps). Renders to temp files; only on success
    replaces the clip's MP4 + SRT and updates the record
    (caption_code, caption_mode, caption_translation). A failure
    leaves the original clip untouched. No re-transcribe, no AI."""
    import time as _time

    from . import progress as progress_mod
    from . import render as render_mod

    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = job.get("translation_render") or {}
    clip_id = spec.get("clip_id")
    project_id = spec.get("project_id")
    language = spec.get("language")
    project = None
    try:
        from . import projects as projects_mod

        project = projects_mod.get_project(project_id) if project_id else None
    except Exception:  # noqa: BLE001
        project = None
    if project is None or not clip_id or not language:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: project, clip or language not found.",
                                     error="Project, clip or language not found.")
        return
    clips = render_mod._load_clips(project_id)
    clip = next((c for c in clips if c.get("id") == clip_id), None)
    if clip is None:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: clip not found.",
                                     error="Clip not found.")
        return
    record = get_translation(clip_id, language)
    if record is None or (record.get("status") or "") != "ready":
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Re-render stopped: no ready translation for this language.",
                                     error="No ready translation for this language.")
        return
    progress_mod.report_progress(job_id, "rendering", stage_fraction=0.2,
                                 message=f"Re-rendering '{clip.get('title') or clip_id}' with the {language} captions.",
                                 current_clip=1, total_clips=1)
    try:
        source_path = str(render_mod._source_path(project))
    except ValueError as e:
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Re-render stopped: {e}", error=str(e))
        return
    from . import analysis as analysis_mod
    from . import ratios as ratios_mod

    analysis = analysis_mod.load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    plan_slug = project.get("plan_slug") or "starter"
    try:
        from . import subscriptions as subscriptions_mod
        if job.get("user_email"):
            plan_slug = subscriptions_mod.effective_plan(job["user_email"]).slug
    except Exception:  # noqa: BLE001 — fall back to the recorded plan
        pass
    ratio = ratios_mod.get_ratio(clip.get("ratio") or "9:16") or ratios_mod.get_default_ratio()
    # Translated lines in clip_lines format (clip-relative, words=[]
    # — sentence captions, honestly, since translations carry no word
    # timestamps). Same shape restyle passes for edited lines.
    caption_lines = [{
        "start": float(s.get("start") or 0), "end": float(s.get("end") or 0),
        "text": str(s.get("text") or ""), "words": [],
    } for s in (record.get("segments") or [])]
    out_dir = render_mod.CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = str(out_dir / f"{clip_id}.translation.mp4")
    tmp_ass = str(out_dir / f"{clip_id}.translation.ass")
    tmp_srt = str(out_dir / f"{clip_id}.translation.srt")
    orig_mp4 = str(out_dir / f"{clip_id}.mp4")
    orig_srt = str(out_dir / f"{clip_id}.srt")
    started = _time.monotonic()
    try:
        facts = render_mod.render_clip(
            source_path,
            {"start": float(clip.get("start") or 0), "end": float(clip.get("end") or 0),
             "title": clip.get("title") or clip_id},
            ratio, plan_slug, language, segments, tmp_mp4, tmp_ass,
            user_email=job.get("user_email"),
            caption_lines=caption_lines,
            # Phase 7 (§5.6): a workspace project's translation render
            # applies the WORKSPACE brand kit, never the member's
            # personal kit.
            workspace_id=(project or {}).get("workspace_id"),
        )
        # Fair-use safety limits: a translation re-render is a
        # re-render of the same clip — record its real render time
        # so the per-clip re-render cap and the render-seconds
        # budget see it. Translation AI time is NOT recorded here.
        try:
            from . import usage_limits as _usage_mod

            _usage_mod.record_render(
                job.get("user_email") or "", project_id, clip_id,
                clip.get("title") or clip_id, _time.monotonic() - started,
                kind="rerender")
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001 — a failed re-render must not touch the original
        for p in (tmp_mp4, tmp_ass, tmp_srt):
            try:
                os.remove(p)
            except OSError:
                pass
        progress_mod.report_progress(job_id, "rendering", stage_fraction=1.0,
                                     message=f"Re-render failed: {e}", error=str(e)[:300])
        return
    os.replace(tmp_mp4, orig_mp4)
    if os.path.exists(tmp_srt):
        os.replace(tmp_srt, orig_srt)
    try:
        os.remove(tmp_ass)
    except OSError:
        pass
    for c in clips:
        if c.get("id") == clip_id:
            c["duration_sec"] = facts["duration_sec"]
            c["width"] = facts["width"]
            c["height"] = facts["height"]
            c["size_bytes"] = facts["size_bytes"]
            c["has_audio"] = facts["has_audio"]
            c["watermark_on"] = facts.get("watermark_on", c.get("watermark_on"))
            c["watermark_kind"] = facts.get("watermark_kind", c.get("watermark_kind"))
            c["caption_code"] = language
            c["caption_mode"] = facts.get("caption_mode", "sentence")
            c["caption_fallback"] = facts.get("caption_fallback", "")
            c["caption_translation"] = language
            break
    render_mod._save_clips(project_id, clips)
    progress_mod.report_progress(job_id, "subtitles", stage_fraction=1.0,
                                 message=f"Re-rendered '{clip.get('title') or clip_id}' with the {language} captions.",
                                 current_clip=1, total_clips=1)
    progress_mod.mark_done(job_id, f"Re-rendered '{clip.get('title') or clip_id}' with the {language} captions.")


# --- edited lines + SRT ---------------------------------------------------------

def save_translation_lines(clip_id: str, language: str, lines: list) -> dict:
    """Save edited lines for a stored translation (validated like
    the caption editor: inside the clip, ordered, non-empty).
    Sets edited=True and updates updated_at. Returns the record."""
    from . import clips_editor as clips_editor_mod
    from . import render as render_mod

    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or project_id is None:
        raise ValueError(f"Clip not found: {clip_id}.")
    record = get_translation(clip_id, language)
    if record is None:
        raise ValueError(f"No {language} translation exists for this clip yet.")
    cleaned = clips_editor_mod.validate_caption_lines(
        lines, float(clip.get("start") or 0), float(clip.get("end") or 0))
    record["segments"] = [{
        "start": ln["start"], "end": ln["end"], "text": ln["text"],
    } for ln in cleaned]
    record["edited"] = True
    record["updated_at"] = _now_iso()
    save_translation(record)
    return record


def build_translation_srt(clip_id: str, language: str, clip_duration: float) -> str:
    """SRT for one stored translation track (clip-relative times)."""
    from . import render as render_mod

    record = get_translation(clip_id, language)
    if record is None:
        raise ValueError(f"No {language} translation exists for this clip yet.")
    return render_mod.build_srt(record.get("segments") or [], 0, float(clip_duration or 0))
