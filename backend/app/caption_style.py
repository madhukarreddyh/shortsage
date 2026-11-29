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

ANIMATIONS = ("none", "word_highlight", "fade_in")
POSITIONS = ("bottom", "top")

DEFAULT_STYLE = {
    "max_words_per_line": 4,
    # Readable by default: big bold text with a thick outline and a
    # real shadow so captions read on light and dark video alike.
    # 72px at 1080x1920 is ~3.8% of the frame height (short-form
    # caption size); it scales with the output height in
    # build_word_ass, with a 36px floor so small renders stay legible.
    "font_size": 72,
    "text_color": "#FFFFFF",
    "highlight_color": "#FFD23F",
    "outline": 4,
    "shadow": 2,
    "background_box": False,
    "position": "bottom",
    "animation": "word_highlight",
}

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# libass renders ASS font sizes (and outline/shadow) at ~0.75x the
# nominal size on this FFmpeg/libass build. Measured 2026-11-24 by
# rendering the same text through libass (the `ass` filter) vs
# drawtext/PIL at the same size and font: at 36px, libass ink was
# 229x20px vs drawtext/PIL 313x27px.
#
# The TRUE mechanism (CORRECTED 2026-11-24 — the earlier hhea
# explanation was wrong): libass makes the requested size equal the
# font's LINE HEIGHT as given by its WIN metrics (OS/2 usWinAscent +
# usWinDescent), NOT hhea ascent+descent — so the rendered glyph size
# is ASS_size * upem / (usWinAscent + usWinDescent). The two agree
# for every bundled Noto font (e.g. Noto Sans Telugu: upem 1000,
# win sum 1352, i.e. 1000/1352 = 0.74, the measured 0.75), which is
# why the hhea rule looked right. They diverge widely elsewhere:
# cap-height renders on this build give Tajawal 0.675 (hhea 1.00,
# win 0.6775), Inter 0.716 (hhea 0.8265, win 0.6992), Lateef 0.475
# (hhea 0.692, win 0.484), Markazi Text 0.776 (hhea 0.833, win
# 0.771), Manrope 0.738 (win 0.7321), DM Sans 0.744 (win 0.7564).
# The factor is FONT-DEPENDENT, not a universal constant, and it
# MUST be measured from the WIN metrics: using hhea would render
# Tajawal/Tiro/Lateef captions up to 45% small. Baloo Tammudu 2
# (line height 2.3x its em) would need a 2.3x compensation AND its
# line boxes would be 2.3x too tall (libass has no line-spacing
# override) — that is why it was rejected as a Telugu caption font.
# Any future font change MUST re-measure its factor from the font's
# WIN metrics before use.
# The ASS writers below divide the
# intended size by this factor so libass renders the size the admin
# asked for. Re-measure if the FFmpeg/libass build changes: render
# the same text via the `ass` filter and via `drawtext` at the same
# size and compare ink heights. This is why Telugu (whose conjunct
# subscripts are a fraction of the main glyph) was unreadable at
# the old sizes while Latin still read: the text rendered 25%
# smaller than intended, and the subscripts shrank to ~10px.
LIBASS_FONT_SCALE = 0.75


def libass_factor_for_font(font_file: str) -> float:
    """The libass size factor for one font file: its measured factor
    from the font registry when listed there, else the 0.75 default.
    The factor is FONT-DEPENDENT — libass makes the requested size
    equal the font's line height, so a font with a taller line height
    renders smaller at the same ASS size and needs a bigger
    compensation. The line height libass uses is the font's WIN
    metrics (OS/2 usWinAscent + usWinDescent), NOT hhea
    ascent+descent: verified 2026-11-24 by cap-height renders of 9
    fonts on this FFmpeg 8.1.2 build (e.g. Tajawal hhea 1.00 vs win
    0.6775, measured effective 0.675; Inter hhea 0.8265 vs win 0.6992,
    measured 0.716; Lateef hhea 0.692 vs win 0.484, measured 0.475).
    The two agree for the Noto Indic fonts (hence the old 0.75 rule),
    but using hhea would render Tajawal/Tiro/Lateef captions up to
    45% small. Never returns a factor outside [0.6, 1.0]: such fonts
    are rejected for caption use and fall back to the default here."""
    try:
        from . import captions as _captions_mod

        factor = _captions_mod.font_libass_factor(font_file or "")
    except Exception:  # noqa: BLE001 — registry unreadable: default, never crash a render
        factor = None
    if factor is None:
        return LIBASS_FONT_SCALE
    return factor


def ass_px(intended: int, factor: float | None = None) -> int:
    """Nominal ASS size that renders at ``intended`` px through
    libass (compensates the font's libass factor). ``factor`` is
    the per-font factor from libass_factor_for_font(); when omitted
    the 0.75 default is used (correct for the Noto Indic defaults;
    pass the real factor whenever the font is known)."""
    try:
        f = float(factor) if factor is not None else LIBASS_FONT_SCALE
    except (TypeError, ValueError):
        f = LIBASS_FONT_SCALE
    if not 0.6 <= f <= 1.0:
        f = LIBASS_FONT_SCALE
    return max(1, round(int(intended) / f))


# Per-language caption size multipliers. Telugu ONLY, for now:
# its conjunct subscripts are a fraction of the main glyph, so at
# the same size as English/Hindi some letters are not
# distinguishable — the user asked for Telugu "simple and bold".
# 4/3 takes the 72px default to 96px at 1080x1920 (48px at 720p,
# 48px at 360p — the multiplier applies AFTER the 36px floor, so
# small renders benefit too). Verified 2026-11-24 at real 1080x1920:
# every vowel, consonant, vowel sign and common conjunct renders
# clearly at 96px ExtraBold, where 72px Bold left subscripts
# unreadable. Hindi and English are good at the default size and
# stay exactly as they are — do not add languages here without the
# same render-and-view proof.
LANGUAGE_FONT_SIZE_MULT = {"te": 4 / 3}


def font_size_mult(code: str) -> float:
    """Caption size multiplier for a caption language code
    (1.0 unless the language is listed above)."""
    return LANGUAGE_FONT_SIZE_MULT.get((code or "").strip().lower(), 1.0)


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
        raise ValueError('animation must be "none", "word_highlight" or "fade_in".')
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
                   play_res_y: int = 1920, font_size_mult: float = 1.0,
                   libass_factor: float | None = None) -> str:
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
    base_size = int(style.get("font_size") or 72)
    # 36px floor: a 360p render must stay legible on a phone.
    # ass_px() compensates the font's libass factor so the text
    # actually renders at this intended size (see LIBASS_FONT_SCALE
    # / libass_factor_for_font — the factor is per-font, not a
    # universal 0.75). font_size_mult applies AFTER the floor:
    # Telugu is 4/3, so it is bigger at every resolution (96px at
    # 1080p, 48px at 720p) instead of only above the floor.
    factor = libass_factor if libass_factor is not None else LIBASS_FONT_SCALE
    font_size = ass_px(max(1, round(
        max(36, round(base_size * play_res_y / 1920)) * float(font_size_mult or 1.0))),
        factor=factor)
    alignment = 2 if str(style.get("position")) == "bottom" else 8
    # Bottom margin: lower-middle safe area. 140px at 1920 high
    # keeps captions clear of platform UI; scaled with the output.
    margin_v = max(24, round(140 * play_res_y / 1920))
    border_style = 3 if style.get("background_box") else 1
    text_ass = hex_to_ass(str(style.get("text_color") or "#FFFFFF"))
    hl_ass = hex_to_ass(str(style.get("highlight_color") or "#FFD23F"))
    # Outline/shadow scale with the output height like the font, so
    # the text reads the same at every resolution — a fixed 2px
    # outline is a hairline at 1080p. Floors keep small renders
    # legible (3px outline / 1px shadow at 360p). ass_px() applies
    # the same per-font libass compensation as the font size.
    outline = ass_px(max(3, round(int(style.get("outline") or 0) * play_res_y / 1920)), factor=factor)
    shadow = ass_px(max(1, round(int(style.get("shadow") or 0) * play_res_y / 1920)), factor=factor)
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
