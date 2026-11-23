"""Animated word-highlight captions for ShortSage.

Builds ASS subtitle files from faster-whisper's word-level timestamps:
each line holds at most ``max_words_per_line`` words, and the CURRENT
word is shown in the highlight colour while the rest of the line stays
in the text colour. That is done with one Dialogue event per word,
each spanning [word.start, next word.start) and showing the whole
line with only the current word colour-overridden — ASS karaoke
(\\kf) would leave every spoken word highlighted, which is not the
effect specified.

When word timestamps are missing or low quality, the renderer falls
back to sentence captions (the existing segment-level ASS in
render.build_ass) and records why, so the user is told.

Settings live in the shared ``backend/data/admin_settings.json``
under the "caption_style" section (same file billing / virality use)
— admins edit them from /handrika/captions
(PATCH /api/admin/caption-style, audit-logged). A clip can override
the style for one re-render (the "restyle" endpoint); the override
is stored on the clip record.

Position: bottom-centre in the lower-middle safe area — Alignment 2
with a bottom margin that keeps captions clear of platform UI at
1080x1920 (scaled with the output height). Fonts come from
captions.font_for_language — Noto Sans (English), Noto Sans Telugu,
Noto Sans Devanagari — bundled in worker/fonts/, never a Latin-only
fallback for a non-Latin script.
"""
import json
import math
import os
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SETTINGS_PATH = (
    Path(os.environ["SHORTSAGE_ADMIN_SETTINGS_FILE"])
    if os.environ.get("SHORTSAGE_ADMIN_SETTINGS_FILE")
    else DATA_DIR / "admin_settings.json"
)

ANIMATIONS = ("none", "word_highlight")
POSITIONS = ("bottom", "top")

DEFAULT_STYLE = {
    "max_words_per_line": 4,
    "font_size": 54,
    "text_color": "#FFFFFF",
    "highlight_color": "#FFD23F",
    "outline": 2,
    "shadow": 1,
    "background_box": False,
    "position": "bottom",
    "animation": "word_highlight",
}

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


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
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def validate_style(updates: dict) -> dict:
    """Validate caption-style updates. Returns the merged style, or
    raises ValueError (the endpoint answers 422)."""
    if not isinstance(updates, dict):
        raise ValueError("Caption style must be an object.")
    merged = dict(DEFAULT_STYLE)
    for key, value in updates.items():
        if key not in DEFAULT_STYLE:
            raise ValueError(f"Unknown caption style option: {key}.")
        merged[key] = value
    try:
        words = int(merged["max_words_per_line"])
    except (TypeError, ValueError):
        raise ValueError("max_words_per_line must be a whole number.") from None
    if words < 1 or words > 10:
        raise ValueError("max_words_per_line must be between 1 and 10.")
    merged["max_words_per_line"] = words
    try:
        size = int(merged["font_size"])
    except (TypeError, ValueError):
        raise ValueError("font_size must be a whole number.") from None
    if size < 20 or size > 120:
        raise ValueError("font_size must be between 20 and 120.")
    merged["font_size"] = size
    for key in ("text_color", "highlight_color"):
        if not isinstance(merged.get(key), str) or not _HEX_RE.match(merged[key]):
            raise ValueError(f"{key} must be a hex colour like #FFFFFF.")
    for key in ("outline", "shadow"):
        try:
            value = int(merged[key])
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a whole number.") from None
        if value < 0 or value > 5:
            raise ValueError(f"{key} must be between 0 and 5.")
        merged[key] = value
    if not isinstance(merged.get("background_box"), bool):
        raise ValueError("background_box must be true or false.")
    if str(merged.get("position")) not in POSITIONS:
        raise ValueError('position must be "bottom" or "top".')
    if str(merged.get("animation")) not in ANIMATIONS:
        raise ValueError('animation must be "none" or "word_highlight".')
    return merged


def get_caption_style() -> dict:
    """The admin's caption style merged over the defaults."""
    section = _load_all().get("caption_style") or {}
    merged = dict(DEFAULT_STYLE)
    if isinstance(section, dict):
        for key in DEFAULT_STYLE:
            if key in section:
                merged[key] = section[key]
    try:
        return validate_style(merged)
    except ValueError:
        return dict(DEFAULT_STYLE)


def set_caption_style(updates: dict) -> dict:
    """Store admin caption-style updates (validated). Partial
    updates keep the previously stored values. Returns the merged
    style."""
    if not isinstance(updates, dict):
        raise ValueError("Caption style must be an object.")
    current = get_caption_style()
    merged = validate_style({**current, **updates})
    data = _load_all()
    data["caption_style"] = merged
    _save_all(data)
    return dict(merged)


def hex_to_ass(color: str) -> str:
    """#RRGGBB -> ASS colour &HBBGGRR (alpha 00 = opaque)."""
    color = (color or "#FFFFFF").lstrip("#")
    r, g, b = color[0:2], color[2:4], color[4:6]
    return f"&H00{b}{g}{r}".upper()


def _fmt_ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    cs = int(round((t - math.floor(t)) * 100))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def clip_words(segments: list, start: float, end: float) -> list[dict]:
    """Word timestamps overlapping [start, end], shifted so the clip
    starts at 0. Returns [{start, end, word}] sorted by time, or []
    when the transcript has no word timestamps at all."""
    out = []
    for seg in segments or []:
        for w in (seg.get("words") or []):
            try:
                ws, we = float(w["start"]), float(w["end"])
            except (KeyError, TypeError, ValueError):
                continue
            word = str(w.get("word") or "").strip()
            if not word or we <= start or ws >= end:
                continue
            cs, ce = max(ws, start) - start, min(we, end) - start
            if ce - cs < 0.01:
                continue
            out.append({"start": round(cs, 3), "end": round(ce, 3), "word": word})
    out.sort(key=lambda x: x["start"])
    return out


def words_usable(segments: list, start: float, end: float) -> tuple[bool, str]:
    """Are the word timestamps good enough for word highlighting?
    Returns (usable, reason). Fails when there are no words, when
    timestamps are broken (end <= start, out of order, overlapping
    badly), or when the words cover too little of the spoken time —
    that means the timestamps are low quality and the sentence
    fallback is the honest choice."""
    words = clip_words(segments, start, end)
    if not words:
        return False, "No word timestamps in this transcript."
    prev_end = None
    for w in words:
        if w["end"] <= w["start"]:
            return False, "Word timestamps are broken (a word ends before it starts)."
        if prev_end is not None and w["start"] < prev_end - 0.05:
            return False, "Word timestamps overlap — they are not reliable."
        prev_end = w["end"]
    speech = 0.0
    for seg in segments or []:
        try:
            s, e = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            continue
        speech += max(0.0, min(e, end) - max(s, start))
    word_time = sum(w["end"] - w["start"] for w in words)
    if speech > 0 and word_time / speech < 0.3:
        return False, "Word timestamps cover too little of the speech to highlight reliably."
    return True, ""


def word_lines(segments: list, start: float, end: float, max_words: int) -> list[list[dict]]:
    """Group the clip's words into lines of at most ``max_words``
    words each. A line never crosses a segment (sentence) boundary —
    a new sentence starts a new line, so a highlight never jumps
    mid-sentence."""
    words = clip_words(segments, start, end)
    if not words:
        return []
    # Segment boundaries inside the clip (clip-relative).
    bounds = []
    for seg in segments or []:
        try:
            s, e = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if e > start and s < end:
            bounds.append((max(s, start) - start, min(e, end) - start))
    bounds.sort()
    lines: list[list[dict]] = []
    current: list[dict] = []
    for w in words:
        boundary = any(abs(w["start"] - b[0]) < 0.05 for b in bounds if b[0] > 0)
        if current and (len(current) >= max(1, int(max_words)) or boundary):
            lines.append(current)
            current = []
        current.append(w)
    if current:
        lines.append(current)
    return lines


def build_word_ass(segments: list, start: float, end: float, style: dict,
                   font_family: str, play_res_x: int = 1080,
                   play_res_y: int = 1920) -> str:
    """ASS with word-by-word highlighting for one clip.

    Every word gets its own Dialogue event spanning [word.start,
    next word.start) showing the whole line, with only the current
    word in the highlight colour — so the highlight moves word to
    word and the rest of the line stays in the text colour. The
    last word of a line runs to the line's end so the line never
    flickers out between words.

    ``play_res_x``/``play_res_y`` MUST be the output frame's dims
    (same rule as render.build_ass — libass scales the PlayRes
    coordinate system onto the frame, so a fixed PlayRes would scale
    the font again at other resolutions).
    """
    style = {**DEFAULT_STYLE, **(style or {})}
    max_words = int(style.get("max_words_per_line") or 4)
    base_size = int(style.get("font_size") or 54)
    font_size = max(28, round(base_size * play_res_y / 1920))
    alignment = 2 if str(style.get("position")) == "bottom" else 8
    # Bottom margin: lower-middle safe area. 140px at 1920 high
    # keeps captions clear of platform UI; scaled with the output.
    margin_v = max(24, round(140 * play_res_y / 1920))
    border_style = 3 if style.get("background_box") else 1
    text_ass = hex_to_ass(str(style.get("text_color") or "#FFFFFF"))
    hl_ass = hex_to_ass(str(style.get("highlight_color") or "#FFD23F"))
    outline = int(style.get("outline") or 0)
    shadow = int(style.get("shadow") or 0)
    style_line = (
        "Style: Default,{font},{size},{primary},&H000000FF,&H00000000,&H80000000,"
        "1,0,0,0,100,100,0,0,{border},{outline},{shadow},{align},10,10,{margin},1"
    ).format(font=font_family, size=font_size, primary=text_ass,
             border=border_style, outline=outline, shadow=shadow,
             align=alignment, margin=margin_v)
    events = []
    for line in word_lines(segments, start, end, max_words):
        line_end = line[-1]["end"]
        for i, word in enumerate(line):
            ev_start = word["start"]
            ev_end = line[i + 1]["start"] if i + 1 < len(line) else line_end
            if ev_end - ev_start < 0.05:
                ev_end = ev_start + 0.05
            parts = []
            for j, w in enumerate(line):
                text = _escape(w["word"])
                if j == i:
                    parts.append("{\\1c" + hl_ass + "&}" + text + "{\\1c" + text_ass + "&}")
                else:
                    parts.append(text)
            events.append(
                f"Dialogue: 0,{_fmt_ass_time(ev_start)},{_fmt_ass_time(ev_end)},"
                f"Default,,0,0,0,,{' '.join(parts)}"
            )
    return "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
        "",
    ])


def caption_lines_for_clip(segments: list, start: float, end: float,
                           max_words: int = 4) -> list[dict]:
    """Editable caption lines for one clip: [{start, end, text,
    words: [{start, end, word}]}]. Lines come from the word grouping
    when words are usable, else from the sentence segments. The
    editor saves edits to these lines; the renderer burns them."""
    usable, _ = words_usable(segments, start, end)
    if usable:
        out = []
        for line in word_lines(segments, start, end, max_words):
            out.append({
                "start": line[0]["start"],
                "end": line[-1]["end"],
                "text": " ".join(w["word"] for w in line),
                "words": [dict(w) for w in line],
            })
        return out
    from .render import clip_segments

    return [{
        "start": seg["start"],
        "end": seg["end"],
        "text": seg["text"],
        "words": [],
    } for seg in clip_segments(segments, start, end)]
