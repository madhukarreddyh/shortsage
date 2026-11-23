"""Phase 4 — FFmpeg vertical render + subtitles (ShortSage).

Renders a project's selected highlight clips into real vertical MP4s:
cut -> crop/scale to the chosen ratio -> burn in subtitles (ASS, in the
caption language's own Noto font) -> burn in the watermark (Starter /
Creator only) -> H.264 + AAC at the plan's max quality -> FFprobe
validate -> SRT alongside. No fake renders: a clip only exists when
FFprobe validates a real MP4 on disk.

Pipeline (one clip):
  1. Source video (the project's uploaded file, local storage).
  2. Cut [start, end] with OUTPUT seeking (``-i src -ss start -t dur``)
     — slower than input seeking, but frame-accurate, so the burned-in
     subtitles (timed clip-relative) stay in sync. Input seeking lands
     on the nearest keyframe and would shift every subtitle.
  3. Ratio filter (``ratios.build_ffmpeg_ratio_filter``): centre-crop
     to the target aspect, scale DOWN to at most the ratio's canonical
     size — this step never upscales.
  4. Real-quality scale: the output long side is min(source long side,
     plan cap) — NEVER upscaled beyond the source (user order
     2026-11-23, superseding the 2026-11-22 "upscale EVERY video to
     plan max" order). A 4K source on Studio Pro / Enterprise renders
     true 2160x3840; a 1080p source on Enterprise renders 1080x1920;
     a 480p source stays ~480p. A 16:9 clip on Creator is at most
     1920x1080; a 9:16 clip on Starter at most 720x1280. The quality
     multiplier follows the ACTUAL output (4K = 2x minutes, 2K = 1.5x,
     1080p and below = 1x), never the plan alone.
  5. Subtitles: ASS burned in with the caption language's font
     (``captions.font_for_language`` — never a Latin-only fallback for
     a non-Latin script). The SRT is written alongside for download.
  6. Watermark (Starter / Creator only): the moving bold text + logo +
     diagonal tiles from ``watermark.build_ffmpeg_watermark_filters``,
     in the SAME filter chain — there is no clean original hidden in
     the file. Studio Pro / Enterprise get no watermark filters at all.
  7. FFprobe validation: file exists, non-empty, duration ~= clip
     length (+-0.6s), dimensions <= plan cap, has audio when the source
     has audio. A failed clip is recorded as failed and the job moves
     on to the next clip — partial results are honest, not hidden.

Honest limits (documented, never hidden):
- The invisible forensic code (``watermark.record_forensic_code``) is
  GENERATED and stored per clip, but its LSB embedding into the video
  is NOT implemented in Phase 4 — ``embedded`` stays False in the
  store. The visible watermark IS burned in. Do not claim forensic
  embedding works until a real embedder + reader exist.
- Credits are NOT deducted in Phase 4 (credits system is Phase 6).
- Rendered clips are local files (``backend/data/clips/``); R2 signed
  URLs are Phase 7. Clips inherit the project's retention and are
  deleted with the project.
"""
import json
import math
import os
import subprocess
import time
import uuid
from pathlib import Path

from . import captions as captions_mod
from . import caption_style as caption_style_mod
from . import clip_duration as clip_duration_mod
from . import job_timings as job_timings_mod
from . import plans as plans_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import ratios as ratios_mod
from . import watermark as watermark_mod
from .analysis import load_analysis
from .queue import enqueue

DATA_DIR = Path(os.environ["SHORTSAGE_DATA_DIR"]) if os.environ.get("SHORTSAGE_DATA_DIR") else Path(__file__).resolve().parent.parent / "data"
CLIPS_DIR = DATA_DIR / "clips"
LOCAL_UPLOADS = DATA_DIR / "uploads"
WORKER_FONTS = Path(__file__).resolve().parent.parent.parent / "worker" / "fonts"
SYSTEM_FONTS = Path("/usr/share/fonts/truetype/noto")

# Plan long-side caps (from plans.json quality "WxH": the long side).
# Starter 720x1280 -> 1280, Creator 1080x1920 -> 1920, Pro/Enterprise
# 2160x3840 -> 3840. Parsed from the plan at render time; these are the
# fallback when a plan has no parseable quality string.
QUALITY_LONG_SIDE = {"starter": 1280, "creator": 1920, "studio-pro": 3840, "enterprise": 3840}

# Caption availability by plan (docs/ARCHITECTURE.md): Starter — English
# only; Creator — EN/HI/TE; Studio Pro / Enterprise — all languages.
CAPTION_PLANS = {"starter": {"en"}, "creator": {"en", "hi", "te"}}


def _even(n: int) -> int:
    return n - (n % 2)


def _clean_score(raw: object) -> int | None:
    """Parse a virality score into an int 0-100, or None when the
    clip has none (manual clips). Mirrors ai_providers._clean_score."""
    try:
        value = int(round(float(raw)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return max(0, min(100, value))


def plan_long_side(plan_slug: str) -> int:
    """Longest side allowed for this plan's renders (pixels)."""
    plan = plans_mod.get_plan(plan_slug)
    if plan is not None and getattr(plan, "quality", None):
        try:
            w, h = (int(x) for x in str(plan.quality).lower().split("x"))
            return max(w, h)
        except (ValueError, AttributeError):
            pass
    return QUALITY_LONG_SIDE.get(plan_slug, 1280)


def caption_allowed_for_plan(code: str, plan_slug: str) -> tuple[bool, str]:
    """Caption language gate. Starter: English only. Creator: EN/HI/TE.
    Studio Pro / Enterprise: every enabled language."""
    code = (code or "").strip().lower()
    lang = captions_mod.get_language(code)
    if lang is None:
        return False, f"Unknown caption language: {code}."
    if not lang.is_active:
        return False, f"Caption language {code} is disabled by the admin."
    allowed = CAPTION_PLANS.get(plan_slug)
    if allowed is not None and code not in allowed:
        if plan_slug == "starter":
            return False, "Your Free plan includes English subtitles only. Creator and above unlock Hindi and Telugu captions."
        return False, f"Your plan includes English, Hindi and Telugu captions. Studio Pro and above unlock every language."
    return True, "OK"


def resolve_font(font_file: str) -> str:
    """Absolute path to a Noto font file. Checks worker/fonts/ first
    (the documented home), then the system Noto directory, then falls
    back to NotoSans-Regular.ttf in either place. Raises ValueError
    when no font can be found — a render must fail honestly, never
    burn subtitles in a wrong font."""
    name = (font_file or "").strip() or "NotoSans-Regular.ttf"
    for base in (WORKER_FONTS, SYSTEM_FONTS):
        p = base / name
        if p.exists():
            return str(p)
    for fallback in ("NotoSans-Regular.ttf",):
        for base in (WORKER_FONTS, SYSTEM_FONTS):
            p = base / fallback
            if p.exists():
                return str(p)
    raise ValueError(f"Caption font not found: {name} (checked worker/fonts and the system Noto directory).")


def ratio_output_dims(source_w: int, source_h: int, ratio: ratios_mod.VideoRatio) -> tuple[int, int]:
    """Output (w, h) of ``build_ffmpeg_ratio_filter`` for this source —
    mirrors its crop-then-scale math so the plan cap can be computed
    in Python instead of parsed out of the filter string."""
    if source_w <= 0 or source_h <= 0:
        raise ValueError("Source dimensions must be positive.")
    target_w, target_h = ratio.width, ratio.height
    target_aspect = target_w / target_h
    source_aspect = source_w / source_h
    if abs(source_aspect - target_aspect) < 1e-6:
        crop_w, crop_h = source_w, source_h
    elif source_aspect > target_aspect:
        crop_h = source_h
        crop_w = _even(int(source_h * target_aspect))
    else:
        crop_w = source_w
        crop_h = _even(int(source_w / target_aspect))
    scale = min(target_w / crop_w, target_h / crop_h, 1.0)
    return _even(max(2, int(crop_w * scale))), _even(max(2, int(crop_h * scale)))


def final_dims(source_w: int, source_h: int, ratio: ratios_mod.VideoRatio, plan_slug: str) -> tuple[int, int]:
    """Final render dimensions: the ratio's frame scaled so its longest
    side equals min(source long side, plan cap) — REAL quality, never
    fake (user order 2026-11-23, supersedes the 2026-11-22 "upscale
    EVERY video to plan max" order). A 4K source on Studio Pro /
    Enterprise renders true 2160x3840; a 1080p source on Enterprise
    renders 1080x1920 (NOT upscaled to 4K); a 480p source stays
    ~480p — no pixels are invented. Large sources are downscaled,
    never beyond the cap; the aspect is exactly the ratio's and the
    dims are even. Unknown/zero source dims fall back to the plan cap
    (defensive; callers normally pass probed dims)."""
    plan_cap = plan_long_side(plan_slug)
    source_long = max(int(source_w or 0), int(source_h or 0))
    cap = min(plan_cap, source_long) if source_long > 0 else plan_cap
    rw, rh = ratio.width, ratio.height
    # Integer math (not float): rw*cap/max(rw,rh) is exact, so the
    # longest side lands exactly on the cap — float truncation could
    # shave it to cap-2 (e.g. 720 -> 718 for 9:16 Starter).
    longest = max(rw, rh)
    return (_even(max(2, (rw * cap) // longest)),
            _even(max(2, (rh * cap) // longest)))


def output_quality(source_w: int, source_h: int, plan_slug: str, ratio=None) -> dict:
    """The honest output quality for rendering this source on this plan.

    Returns {source_width, source_height, source_label, output_width,
    output_height, output_label, quality_multiplier, is_true_4k}.
    output_* come from final_dims() (min(source, plan cap) — never
    upscaled); output_label is "True 4K" ONLY when the source really
    is 4K (long side >= 3840) and the plan allows it, else
    "up to {short_side}p" (e.g. "up to 1080p", "up to 480p"). The
    multiplier follows the ACTUAL output (credits.quality_multiplier
    on the output long side), so a 1080p source on Enterprise costs
    1x, not 2x. Unknown source dims fall back to the plan cap and the
    label never claims True 4K for an unknown source."""
    from . import credits as credits_mod

    ratio_obj = ratio
    if ratio_obj is None or isinstance(ratio_obj, str):
        ratio_obj = ratios_mod.get_ratio(ratio_obj or "9:16") or ratios_mod.get_default_ratio()
    sw, sh = int(source_w or 0), int(source_h or 0)
    source_known = sw > 0 and sh > 0
    source_long = max(sw, sh) if source_known else None
    out_w, out_h = final_dims(sw, sh, ratio_obj, plan_slug)
    out_long, out_short = max(out_w, out_h), min(out_w, out_h)
    is_true_4k = bool(source_known and source_long is not None
                      and source_long >= 3840 and out_long >= 3840)
    return {
        "source_width": sw if source_known else None,
        "source_height": sh if source_known else None,
        "source_label": f"{sw}×{sh}" if source_known else None,
        "output_width": out_w,
        "output_height": out_h,
        "output_label": "True 4K" if is_true_4k else f"up to {out_short}p",
        "quality_multiplier": credits_mod.quality_multiplier(out_long),
        "is_true_4k": is_true_4k,
    }


def source_dimensions(project: dict) -> tuple[int, int] | None:
    """(width, height) of a project's source video: from the stored
    record when validation already attached them, else one ffprobe of
    the stored source file, else None. Never raises."""
    w, h = int(project.get("width") or 0), int(project.get("height") or 0)
    if w > 0 and h > 0:
        return (w, h)
    try:
        path = _source_path(project)
        probe = _ffprobe(str(path))
        v = _video_stream(probe)
        if v and int(v.get("width") or 0) > 0 and int(v.get("height") or 0) > 0:
            return (int(v["width"]), int(v["height"]))
    except Exception:  # noqa: BLE001 — unknown dims is not fatal
        pass
    return None


# --- Subtitles (ASS burn-in + SRT download) --------------------------------

def _fmt_ass_time(t: float) -> str:
    """ASS timestamp H:MM:SS.cc (centiseconds)."""
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    cs = int(round((t - math.floor(t)) * 100))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _fmt_srt_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - math.floor(t)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def clip_segments(segments: list, start: float, end: float) -> list[dict]:
    """Transcript segments overlapping [start, end], clipped to the
    clip and shifted so the clip starts at 0. Drops empty/zero-length
    pieces. Returns [{start, end, text}]."""
    out = []
    for seg in segments or []:
        try:
            s, e = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            continue
        text = (seg.get("text") or "").strip()
        if not text or e <= start or s >= end:
            continue
        cs, ce = max(s, start) - start, min(e, end) - start
        if ce - cs < 0.05:
            continue
        out.append({"start": round(cs, 3), "end": round(ce, 3), "text": text})
    return out


def build_ass(segments: list, start: float, end: float, font_family: str, font_size: int,
              play_res_x: int = 1080, play_res_y: int = 1920) -> str:
    """ASS subtitle file for one clip. Segment-level lines, bottom
    centre, white text with a black outline so it reads on light and
    dark video. ``font_family`` is the caption language's own font —
    never a Latin-only fallback.
    ``play_res_x``/``play_res_y`` MUST be the output frame's dims:
    libass scales the PlayRes coordinate system onto the frame, so a
    fixed 1080x1920 PlayRes makes a font sized for the output height
    scale AGAIN by out_h/1920 — twice as big at 4K, half as big at
    720p (verified by frame measurement 2026-11-22). The renderer
    passes the real output dims, so the text stays the same
    proportion of the frame at every plan quality."""
    lines = clip_segments(segments, start, end)
    style = (
        "Style: Default,{font}, {size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
        "1,0,0,0,100,100,0,0,1,2,1,2,10,10,80,1"
    ).format(font=font_family, size=font_size)
    events = []
    for i, seg in enumerate(lines, 1):
        text = seg["text"].replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
        events.append(
            f"Dialogue: 0,{_fmt_ass_time(seg['start'])},{_fmt_ass_time(seg['end'])},"
            f"Default,,0,0,0,,{text}"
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
        style,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
        "",
    ])


def build_srt(segments: list, start: float, end: float) -> str:
    """SRT for the same clip (downloadable alongside the MP4)."""
    lines = clip_segments(segments, start, end)
    out = []
    for i, seg in enumerate(lines, 1):
        out.append(str(i))
        out.append(f"{_fmt_srt_time(seg['start'])} --> {_fmt_srt_time(seg['end'])}")
        out.append(seg["text"])
        out.append("")
    return "\n".join(out)


# --- Clip records ------------------------------------------------------------

def _clips_path(project_id: str) -> Path:
    return CLIPS_DIR / f"{project_id}.json"


def _load_clips(project_id: str) -> list[dict]:
    p = _clips_path(project_id)
    if p.exists():
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f).get("clips", [])
        except (json.JSONDecodeError, OSError):
            return []
    return []


def _save_clips(project_id: str, clips: list[dict]) -> None:
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _clips_path(project_id).with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"project_id": project_id, "clips": clips}, f, indent=2, ensure_ascii=False)
    os.replace(tmp, _clips_path(project_id))


def list_clips(project_id: str) -> list[dict]:
    """Clips in display order: explicit `order` first (Phase 5
    reorder), then clips without one by creation time."""
    clips = _load_clips(project_id)
    return sorted(clips, key=lambda c: (c.get("order") if isinstance(c.get("order"), int) else 10**9,
                                        c.get("created_at") or 0, c.get("id") or ""))


def get_clip(project_id: str, clip_id: str) -> dict | None:
    for clip in _load_clips(project_id):
        if clip.get("id") == clip_id:
            return clip
    return None


def find_clip(clip_id: str) -> tuple[str, dict] | tuple[None, None]:
    """Find a clip by id across projects (for the download endpoint).
    Returns (project_id, clip) or (None, None)."""
    if not CLIPS_DIR.exists():
        return None, None
    for path in CLIPS_DIR.glob("*.json"):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        for clip in data.get("clips", []):
            if clip.get("id") == clip_id:
                return data.get("project_id") or path.stem, clip
    return None, None


def _source_path(project: dict) -> Path:
    """Local path of the project's source video. Raises ValueError when
    the project has no local source (R2-only projects render in Phase 7)."""
    if (project.get("storage_backend") or "local") != "local":
        raise ValueError("This project's source is not on local storage — remote rendering is Phase 7.")
    key = project.get("storage_key") or ""
    if not key:
        raise ValueError("This project has no stored source video.")
    return LOCAL_UPLOADS / key


def _transparent_logo_path(src: str) -> str:
    """Return a transparent-PNG path for a logo file.

    A PNG that already carries real alpha is used as-is. Anything
    else (JPG, or a PNG with a solid background) is converted with
    ``watermark.make_transparent()`` and cached as
    ``<name>.transparent.png`` next to the source, reused until the
    source changes. Raises ValueError when transparency cannot be
    produced — the caller then skips the logo layer.
    """
    if src.lower().endswith(".png"):
        try:
            with open(src, "rb") as f:
                if watermark_mod.png_has_alpha(f.read()):
                    return src
        except OSError:
            pass
    base, _ = os.path.splitext(src)
    cached = f"{base}.transparent.png"
    try:
        if os.path.exists(cached) and os.path.getmtime(cached) >= os.path.getmtime(src):
            return cached
    except OSError:
        pass
    data = watermark_mod.make_transparent(src)
    with open(cached, "wb") as f:
        f.write(data)
    return cached


def _ffprobe(path: str) -> dict:
    import json as _json

    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0:
        raise ValueError(f"ffprobe failed on {os.path.basename(path)}: {(r.stderr or '').strip()[:200]}")
    return _json.loads(r.stdout or "{}")


def _has_audio(probe: dict) -> bool:
    return any(s.get("codec_type") == "audio" for s in probe.get("streams", []))


def _video_stream(probe: dict) -> dict | None:
    for s in probe.get("streams", []):
        if s.get("codec_type") == "video":
            return s
    return None


# --- The render --------------------------------------------------------------

def render_clip(
    source_path: str,
    clip: dict,
    ratio: ratios_mod.VideoRatio,
    plan_slug: str,
    caption_code: str,
    segments: list,
    out_path: str,
    ass_path: str,
    user_email: str | None = None,
    caption_style: dict | None = None,
    caption_lines: list | None = None,
    job_id: str | None = None,
    clip_id: str | None = None,
) -> dict:
    """Render ONE clip with FFmpeg. Returns the validated clip facts
    {width, height, duration_sec, size_bytes, has_audio}. Raises
    ValueError / RuntimeError on any failure — the caller records the
    clip as failed and moves on.

    ``job_id`` / ``clip_id`` (optional, timing only): when given, the
    final ffprobe validation is timed as the job's ``validation``
    stage — it never changes what is rendered or validated.

    Captions: animated word-highlight ASS when the style asks for it
    AND the transcript has usable word timestamps — otherwise the
    sentence ASS, with the reason recorded in the returned facts
    (``caption_mode`` "word"/"sentence", ``caption_fallback``). The
    SRT download is always the sentence text. ``caption_lines`` is
    the user's edited lines (from the caption editor) — when given,
    they replace the transcript segments for this render. Changing
    only the caption style or the lines re-renders; it never
    re-transcribes (this function never touches the transcript)."""
    start = float(clip["start"])
    end = float(clip["end"])
    duration = end - start
    if duration <= 0:
        raise ValueError(f"Clip '{clip.get('title', '')}' has no duration (start {start} >= end {end}).")
    if duration > 600:
        raise ValueError(f"Clip '{clip.get('title', '')}' is {duration:.0f}s — clips are capped at 10 minutes.")

    probe = _ffprobe(source_path)
    vstream = _video_stream(probe)
    if vstream is None:
        raise ValueError("Source video has no video stream.")
    src_w = int(vstream.get("width") or 0)
    src_h = int(vstream.get("height") or 0)
    if src_w <= 0 or src_h <= 0:
        raise ValueError("Source video has no usable dimensions.")
    has_audio = _has_audio(probe)

    out_w, out_h = final_dims(src_w, src_h, ratio, plan_slug)

    # Subtitles: ASS (burn-in) + SRT (download). Font from the caption
    # language — never a Latin-only fallback for a non-Latin script.
    # Edited caption lines (from the caption editor) replace the
    # transcript segments for this render — text, timing and words.
    font_family, font_file = captions_mod.font_for_language(caption_code)
    font_path = resolve_font(font_file)
    font_dir = str(Path(font_path).parent)
    if caption_lines:
        eff_segments = [{
            "start": float(ln.get("start") or 0),
            "end": float(ln.get("end") or 0),
            "text": str(ln.get("text") or ""),
            "words": [{
                "start": float(w.get("start") or 0),
                "end": float(w.get("end") or 0),
                "word": str(w.get("word") or ""),
            } for w in (ln.get("words") or [])],
        } for ln in caption_lines]
    else:
        eff_segments = segments
    style = {**caption_style_mod.get_caption_style(), **(caption_style or {})}
    # Word-highlight ASS only when the style asks for it AND the word
    # timestamps are good — otherwise sentence captions, and the
    # reason is recorded so the user is told (never a silent swap).
    caption_mode = "sentence"
    caption_fallback = ""
    if str(style.get("animation")) == "word_highlight":
        usable, reason = caption_style_mod.words_usable(eff_segments, start, end)
        if usable:
            caption_mode = "word"
        else:
            caption_fallback = reason or "Word timestamps are not available for this clip."
    if caption_mode == "word":
        ass_text = caption_style_mod.build_word_ass(
            eff_segments, start, end, style, font_family,
            play_res_x=out_w, play_res_y=out_h)
    else:
        font_size = max(28, round(54 * out_h / 1920))
        ass_text = build_ass(eff_segments, start, end, font_family, font_size,
                             play_res_x=out_w, play_res_y=out_h)
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass_text)
    srt_path = str(Path(out_path).with_suffix(".srt"))
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(build_srt(eff_segments, start, end))

    # Watermark fonts (Noto Sans regular + bold, same resolution).
    wm_font = resolve_font("NotoSans-Regular.ttf")
    wm_bold = resolve_font("NotoSans-Bold.ttf")

    # Face-centred crop (Opus-style): find where the speaker's face
    # is in this clip and centre the crop window on it instead of the
    # middle of the frame. Only when the source is wider than the
    # target (a horizontal crop); otherwise the centre is unused.
    # Detection never breaks a render — no face just means the plain
    # centre crop, and the clip record says so honestly.
    face = {"center_x": 0.5, "face_found": False, "frames_checked": 0, "frames_with_face": 0}
    if src_w / max(src_h, 1) > ratio.width / max(ratio.height, 1):
        try:
            from . import face_track as face_track_mod

            face = face_track_mod.detect_face_center(str(source_path), start, end)
        except Exception:  # noqa: BLE001 - detection unavailable, centre crop
            face = {"center_x": 0.5, "face_found": False, "frames_checked": 0, "frames_with_face": 0}

    ratio_filter = ratios_mod.build_ffmpeg_ratio_filter(ratio, src_w, src_h, center_x=face["center_x"])
    # Final scale to the output dims from final_dims() — never above
    # the source's long side (real quality, user order 2026-11-23:
    # no upscaling beyond the source). The ratio filter above only
    # ever scales DOWN to the ratio's canonical size; this step
    # downscales large sources to the plan cap and leaves small
    # sources at their true size (lanczos keeps the best quality
    # either way).
    ratio_w, ratio_h = ratio_output_dims(src_w, src_h, ratio)
    chain = f"[0:v]{ratio_filter}[vr]"
    if (ratio_w, ratio_h) != (out_w, out_h):
        chain += f";[vr]scale={out_w}:{out_h}:flags=lanczos[vr2]"
        sub_in = "[vr2]"
    else:
        sub_in = "[vr]"
    chain += f";{sub_in}subtitles='{ass_path}':fontsdir='{font_dir}'[vs]"
    # --- Watermark: the user's own logo REPLACES the ShortSage mark
    # (paid plans only, one mark only). The gate is re-checked here at
    # render time (plan + stored record), so a Free user never gets a
    # custom logo even if a file somehow exists. The stored logo is
    # already a transparent PNG; resolving it here also proves it is
    # still readable — if it is not, the render falls back to the
    # plan's ShortSage watermark instead of failing on a missing
    # [1:v] input. A watermark lookup/conversion never breaks a
    # render: any failure drops the custom logo, never the clip.
    custom_logo_input = None
    if user_email:
        try:
            from . import user_watermark as user_watermark_mod

            _custom = user_watermark_mod.resolve_logo_path(user_email, plan_slug)
            if _custom:
                custom_logo_input = _transparent_logo_path(_custom)
        except Exception:  # noqa: BLE001 - watermark lookup never breaks a render
            custom_logo_input = None
    if custom_logo_input:
        wm = watermark_mod.build_custom_logo_filters(
            width=out_w, height=out_h, input_label="[vs]",
        )
        watermark_kind = "custom"
    else:
        wm = watermark_mod.build_ffmpeg_watermark_filters(
            plan_slug, None, width=out_w, height=out_h,
            font_file=wm_font, bold_font_file=wm_bold, input_label="[vs]",
        )
        watermark_kind = "shortsage" if wm else "none"
    logo_input: list[str] = []
    if wm:
        chain += ";" + wm
        if "[1:v]" in wm:
            if custom_logo_input:
                logo_input = ["-i", custom_logo_input]
            else:
                settings = watermark_mod.load_settings()
                logo_src = settings.logo_url or settings.logo_key
                if logo_src and os.path.exists(logo_src):
                    # Auto-transparent: the logo is burned in ONLY as a
                    # transparent PNG (watermark.make_transparent) — never
                    # with its background box around it. The converted file
                    # is cached next to the source and reused until the
                    # source changes; a failed conversion skips the logo
                    # layer instead of breaking the render.
                    try:
                        logo_input = ["-i", _transparent_logo_path(logo_src)]
                    except Exception as e:  # noqa: BLE001
                        print(f"[render] logo transparency failed, skipping logo layer: {e}")
                        logo_input = []
    else:
        chain += ";[vs]null[vout]"

    cmd = [
        "ffmpeg", "-y",
        "-i", source_path,
        *logo_input,
        "-ss", str(start), "-t", str(round(duration, 3)),
        "-filter_complex", chain,
        "-map", "[vout]",
    ]
    if has_audio:
        cmd += ["-map", "0:a"]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p",
    ]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", "128k"]
    cmd += ["-movflags", "+faststart", out_path]

    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-3:]
        raise RuntimeError(f"FFmpeg render failed for '{clip.get('title', '')}': {' | '.join(tail)[:300]}")

    # FFprobe-validate the output (a clip only exists when this passes).
    # Benchmark: the validation probe is timed as the job's
    # `validation` stage (recorded even when a check fails, in the
    # finally — a failed validation still cost server time).
    _validation_t0 = time.monotonic() if job_id else None
    try:
        out_probe = _ffprobe(out_path)
        out_v = _video_stream(out_probe)
        if out_v is None:
            raise RuntimeError(f"Rendered clip '{clip.get('title', '')}' has no video stream.")
        ow, oh = int(out_v.get("width") or 0), int(out_v.get("height") or 0)
        if ow <= 0 or oh <= 0:
            raise RuntimeError(f"Rendered clip '{clip.get('title', '')}' has no dimensions.")
        if max(ow, oh) > plan_long_side(plan_slug):
            raise RuntimeError(f"Rendered clip is {ow}x{oh} — over the {plan_slug} plan's quality cap.")
        fmt = out_probe.get("format", {})
        out_dur = float(fmt.get("duration") or 0)
        if abs(out_dur - duration) > 0.6:
            raise RuntimeError(f"Rendered clip is {out_dur:.1f}s, expected {duration:.1f}s.")
    finally:
        if _validation_t0 is not None:
            job_timings_mod.record_stage(
                job_id, "validation", time.monotonic() - _validation_t0,
                meta={"clip_id": clip_id} if clip_id else None)
    size = os.path.getsize(out_path)
    if size <= 0:
        raise RuntimeError(f"Rendered clip '{clip.get('title', '')}' is empty.")
    return {
        "width": ow, "height": oh, "duration_sec": round(out_dur, 2),
        "size_bytes": size, "has_audio": _has_audio(out_probe),
        "watermark_on": watermark_kind != "none",
        "watermark_kind": watermark_kind,
        "face_center_x": round(float(face["center_x"]), 3),
        "face_found": bool(face["face_found"]),
        "face_frames_checked": int(face["frames_checked"]),
        "face_frames_with_face": int(face["frames_with_face"]),
        "caption_mode": caption_mode,
        "caption_fallback": caption_fallback,
        "caption_style": style,
    }


# --- Job API -----------------------------------------------------------------

def _settle_reservation(reservation_id: str | None, clips: int, minutes: float,
                        multiplier: float | None = None) -> None:
    """Phase 6: settle the credits hold for a render job. When clips
    and minutes are both 0 the whole hold is released (nothing
    rendered); otherwise the ACTUAL cost is committed and the rest
    released. A missing/expired reservation is a no-op (the job was
    started before Phase 6, or the server restarted) — the render
    itself never fails because of credits bookkeeping.
    Quality multiplier (2026-11-23: 4K = 2x minutes, 2K = 1.5x,
    720p/1080p = 1x; clips never multiplied): when ``multiplier`` is
    None the multiplier stored on the reservation at reserve time is
    used, so settle charges exactly what was held. ``minutes`` here
    is the RAW (unmultiplied) actual minutes."""
    if not reservation_id:
        return
    try:
        from . import credits as credits_mod
        if clips <= 0 and minutes <= 0:
            credits_mod.release(reservation_id)
        else:
            mult = multiplier if multiplier is not None else credits_mod.reservation_multiplier(reservation_id)
            credits_mod.commit(reservation_id, round(float(minutes) * float(mult), 2), clips)
    except Exception:  # noqa: BLE001 — credits must never break a render
        pass


def trigger_render(
    project_id: str,
    user_email: str | None,
    plan_slug: str,
    ratio_id: str | None = None,
    caption_code: str | None = None,
    clip_titles: list[str] | None = None,
    reservation_id: str | None = None,
) -> dict:
    """Queue a render for the project's SAVED selection. Returns
    {job, queue_position, clips} or raises ValueError (API maps to 422).
    Phase 6: reservation_id is the credits hold made before work
    started — the worker commits only the clips that actually render
    and releases the rest (a failed render deducts nothing)."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise ValueError("Project not found.")
    if (project.get("status") or "") not in ("ready", "analysed", "rendered"):
        raise ValueError("Render the video only after it has been checked and analysed.")
    analysis = load_analysis(project_id)
    if analysis is None:
        raise ValueError("Analyse the video first — there is no transcript or clip selection yet.")
    selected = analysis.get("selected") or []
    if clip_titles:
        wanted = set(clip_titles)
        selected = [c for c in selected if (c.get("title") or "") in wanted]
    if not selected:
        raise ValueError("No clips selected — pick at least one highlight (or add your own clip) and save the selection first.")
    # Plan clip cap (max clips per video) is enforced at selection time;
    # the render also refuses to render more than the plan allows.
    plan = plans_mod.get_plan(plan_slug)
    if plan is not None and len(selected) > int(plan.max_clips_per_video or 20):
        raise ValueError(
            f"Your {plan.name} plan renders at most {plan.max_clips_per_video} clips per video — "
            f"you selected {len(selected)}. Remove some clips or upgrade."
        )
    # Clip length cap: no saved clip may be longer than the project's
    # chosen max (default 60s). This catches a selection saved before
    # the max was lowered — the render refuses with a plain 422
    # instead of silently rendering an over-long clip. Re-analyse
    # (re-picks at the new max) or raise the clip length to proceed.
    max_clip_sec = clip_duration_mod.effective_max_clip_sec(project, analysis)
    for clip in selected:
        dur = float(clip.get("end") or 0) - float(clip.get("start") or 0)
        if dur > max_clip_sec:
            raise ValueError(
                f"Clip '{(clip.get('title') or 'Untitled').strip()}' is {dur:.0f}s — "
                f"longer than your {max_clip_sec}s clip maximum. Raise the clip length "
                "above, or re-analyse to re-pick shorter clips."
            )
    ratio = ratios_mod.get_ratio(ratio_id) if ratio_id else ratios_mod.get_default_ratio()
    if ratio is None:
        raise ValueError(f"Unknown video ratio: {ratio_id}.")
    ok, msg = ratios_mod.validate_ratio_for_plan(ratio.id, plan_slug)
    if not ok:
        raise ValueError(msg)
    explicit_code = (caption_code or "").strip().lower()
    detected = (analysis.get("language") or "en").strip().lower()
    fallback_from = None
    if explicit_code:
        # The user picked a caption language — validate it strictly.
        code = explicit_code
        ok, msg = caption_allowed_for_plan(code, plan_slug)
        if not ok:
            raise ValueError(msg)
    elif captions_mod.get_language(detected) is not None:
        # Auto-detected language is a configured caption language.
        code = detected
        ok, msg = caption_allowed_for_plan(code, plan_slug)
        if not ok:
            raise ValueError(msg)
    else:
        # Auto-detected language is NOT a configured caption language
        # (faster-whisper can detect ~99 languages; the admin only
        # configures a few, and mis-detection happens on noisy audio).
        # Render with the default language's font instead of failing
        # the whole job — the transcript text is still burned in, and
        # the fallback is recorded on the job and every clip so the UI
        # can tell the user which language the captions used.
        default_lang = captions_mod.get_default_language()
        code = (default_lang.code if default_lang else "en")
        fallback_from = detected

    job = progress_mod.create_job(
        video_name=project.get("name") or project.get("original_filename") or "Untitled video",
        user_email=user_email,
        project_id=project_id,
        duration_sec=float(project.get("duration_sec") or 0),
        size_mb=round(float(project.get("size_bytes") or 0) / (1024 * 1024), 2),
        total_clips=len(selected),
        demo=False,
        kind="render",
    )
    # The worker needs the render choices — store them on the job.
    progress_mod.JOBS[job["id"]]["render"] = {
        "ratio_id": ratio.id,
        "caption_code": code,
        "caption_language_fallback": fallback_from,
        "plan_slug": plan_slug,
        "clips": selected,
        "reservation_id": reservation_id,
    }
    progress_mod._save()
    queue_pos = enqueue(job["id"])
    return {"job": job, "queue_position": queue_pos, "clips": selected,
            "caption_code": code, "caption_language_fallback": fallback_from}


def process_render_job(job_id: str) -> None:
    """Queue-worker step: render every selected clip for the project,
    one at a time, reporting real progress. A failed clip is recorded
    as failed and the job moves on; the job only fails when NOTHING
    rendered. The job finishes with mark_done (never report_progress
    with stage 'done' — that raises and freezes the job). The
    ``finally`` closes out the job's timing record on every path
    (success or failure) so failed jobs are timed too."""
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    try:
        _process_render_job_inner(job_id)
    finally:
        job_timings_mod.finish_job(job_id)


def _process_render_job_inner(job_id: str) -> None:
    job = progress_mod.JOBS.get(job_id)
    if job is None:
        return
    spec = (job.get("render") or {})
    reservation_id = spec.get("reservation_id")
    user_email = job.get("user_email")
    project_id = job.get("project_id")
    project = projects_mod.get_project(project_id) if project_id else None
    if project is None:
        _settle_reservation(reservation_id, 0, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="Project not found — render stopped.", error="Project not found.")
        return
    plan_slug = spec.get("plan_slug") or project.get("plan_slug") or "starter"
    # Storage quota: renders write new clip files. A user already at or
    # over their plan limit gets no new renders — honest failure,
    # credits settled, nothing of theirs deleted. Demo/anonymous
    # renders (no email on the job) are never gated.
    if user_email:
        from . import storage_usage as storage_usage_mod

        _ok, _msg = storage_usage_mod.check_render_allowed(user_email, plan_slug)
        if not _ok:
            _settle_reservation(reservation_id, 0, 0.0)
            progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                         message=f"Render stopped: {_msg}", error=_msg)
            return
    ratio = ratios_mod.get_ratio(spec.get("ratio_id") or "9:16") or ratios_mod.get_default_ratio()
    caption_code = spec.get("caption_code") or "en"
    caption_language_fallback = spec.get("caption_language_fallback")
    selected = spec.get("clips") or []
    total = len(selected)
    if total == 0:
        _settle_reservation(reservation_id, 0, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message="No clips to render.", error="No clips selected.")
        return
    try:
        source_path = str(_source_path(project))
    except ValueError as e:
        _settle_reservation(reservation_id, 0, 0.0)
        progress_mod.report_progress(job_id, "validating", stage_fraction=1.0,
                                     message=f"Render stopped: {e}", error=str(e))
        return
    analysis = load_analysis(project_id) or {}
    segments = analysis.get("segments") or []
    out_dir = CLIPS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)

    existing = _load_clips(project_id)
    rendered: list[dict] = []
    failed: list[dict] = []
    for i, clip in enumerate(selected):
        title = (clip.get("title") or f"Clip {i + 1}").strip() or f"Clip {i + 1}"
        progress_mod.report_progress(
            job_id, "rendering", stage_fraction=(i + 0.5) / total,
            message=f"Rendering clip {i + 1} of {total}: {title}",
            current_clip=i + 1, total_clips=total,
        )
        clip_id = f"clip_{uuid.uuid4().hex[:12]}"
        out_path = str(out_dir / f"{clip_id}.mp4")
        ass_path = str(out_dir / f"{clip_id}.ass")
        render_started = time.monotonic()
        try:
            # Benchmark: the whole FFmpeg render of this clip, with
            # its resolution (known only after it returns) and length.
            clip_seconds = round(float(clip.get("end") or 0) - float(clip.get("start") or 0), 2)
            with job_timings_mod.stage_timer(
                    job_id, "clip_render", clip_id=clip_id, title=title,
                    clip_length_sec=clip_seconds) as clip_timer:
                facts = render_clip(
                    source_path, clip, ratio, plan_slug, caption_code,
                    segments, out_path, ass_path,
                    user_email=job.get("user_email"),
                    job_id=job_id, clip_id=clip_id,
                )
                clip_timer.set_meta(resolution=f"{facts['width']}x{facts['height']}")
            # Fair-use safety limits (2026-11-23): record the REAL
            # wall-clock render time per clip — the render-seconds
            # budget and the daily clip cap read this log. Never
            # breaks the render itself.
            try:
                from . import usage_limits as _usage_mod

                _usage_mod.record_render(
                    job.get("user_email") or "", project_id, clip_id, title,
                    time.monotonic() - render_started, kind="render")
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001 — one bad clip must not kill the job
            failed.append({"title": title, "error": str(e)[:300]})
            for p in (out_path, ass_path):
                try:
                    os.remove(p)
                except OSError:
                    pass
            continue
        finally:
            try:
                os.remove(ass_path)
            except OSError:
                pass
        forensic = watermark_mod.record_forensic_code(clip_id, job.get("user_email") or "")
        record = {
            "id": clip_id,
            "project_id": project_id,
            "title": title,
            "start": float(clip["start"]),
            "end": float(clip["end"]),
            "duration_sec": facts["duration_sec"],
            "ratio": ratio.id,
            "ratio_label": ratio.label,
            "caption_code": caption_code,
            "caption_language_fallback": caption_language_fallback,
            "width": facts["width"],
            "height": facts["height"],
            "size_bytes": facts["size_bytes"],
            "has_audio": facts["has_audio"],
            "watermark_on": facts.get("watermark_on", watermark_mod.watermark_applies(plan_slug)),
            "watermark_kind": facts.get("watermark_kind", "shortsage" if watermark_mod.watermark_applies(plan_slug) else "none"),
            "forensic_code": forensic["code"],
            "forensic_embedded": False,  # LSB embedding is NOT implemented in Phase 4
            "status": "done",
            "score": _clean_score(clip.get("virality_score") if clip.get("virality_score") is not None else clip.get("score")),
            "score_reason": str(clip.get("score_reason") or "")[:200],
            "virality_score": _clean_score(clip.get("virality_score") if clip.get("virality_score") is not None else clip.get("score")),
            "hook_score": _clean_score(clip.get("hook_score")),
            "context_score": _clean_score(clip.get("context_score")),
            "engagement_score": _clean_score(clip.get("engagement_score")),
            "caption_mode": facts.get("caption_mode", "sentence"),
            "caption_fallback": facts.get("caption_fallback", ""),
            "caption_style": facts.get("caption_style"),
            "face_center_x": facts.get("face_center_x"),
            "face_found": bool(facts.get("face_found")),
            "order": len(existing),
            "video_url": f"/api/clips/{clip_id}/download",
            "srt_url": f"/api/clips/{clip_id}/srt",
            "created_at": int(time.time()),
        }
        rendered.append(record)
        # Benchmark: persisting the rendered clip file + its record
        # is the job's `upload` stage (the clip becomes downloadable).
        with job_timings_mod.stage_timer(job_id, "upload", clip_id=clip_id, title=title):
            existing.append(record)
            _save_clips(project_id, existing)
        progress_mod.report_progress(
            job_id, "rendering", stage_fraction=(i + 1) / total,
            message=f"Rendered clip {i + 1} of {total}: {title}",
            current_clip=i + 1, total_clips=total,
        )
    if not rendered:
        first = failed[0]["error"] if failed else "Render failed."
        # Phase 6: nothing rendered — release the whole hold, so a
        # failed render never deducts credits.
        _settle_reservation(reservation_id, 0, 0.0)
        progress_mod.report_progress(
            job_id, "rendering", stage_fraction=1.0,
            message=f"Render failed: {first}", error=first,
        )
        return
    progress_mod.report_progress(
        job_id, "subtitles", stage_fraction=1.0,
        message=f"Subtitles written — {len(rendered)} clip{'s' if len(rendered) != 1 else ''} rendered"
                + (f", {len(failed)} failed" if failed else ""),
        current_clip=len(rendered), total_clips=total,
    )
    projects_mod.set_status(project_id, "rendered")
    # Phase 6: commit only what actually rendered — one clip per
    # rendered clip + the real rendered minutes. Failed clips were
    # never charged; the rest of the hold is released.
    _settle_reservation(
        reservation_id, len(rendered),
        round(sum(float(r.get("duration_sec") or 0) for r in rendered) / 60, 2))
    progress_mod.mark_done(
        job_id,
        f"Rendered {len(rendered)} clip{'s' if len(rendered) != 1 else ''}"
        + (f" — {len(failed)} failed: {failed[0]['title']}" if failed else ""),
    )
