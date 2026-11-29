"""Hard-to-remove watermark for ShortSage.

The watermark is BURNED INTO the video pixels at render time (Phase 4
worker, FFmpeg drawtext/overlay) — it is NOT a player overlay, NOT a
separate metadata layer, and NOT a subtitle track. A player overlay can
be hidden with one click; a burned-in watermark can only be removed by
re-encoding the pixels, and this design makes that visibly damaging:

- BOLD text watermark (Gemini style): bold font, small but clear,
  semi-transparent, light text with a dark outline/shadow so it stays
  readable on light AND dark video. It MOVES: every 2 seconds it jumps
  to the next corner (bottom-right -> bottom-left -> top-right ->
  top-left, cycling), with a slight drift inside each corner — so a
  fixed crop box or a fixed blur spot can never cover it. Bottom-right
  is its home corner.
- LOGO in the SAME bottom-right cluster, just above the text: text +
  logo read as one brand mark, so cropping the corner takes out a
  chunk of the frame.
- TILED faint repeat, DIAGONAL: the same text repeats faintly across
  the whole frame at low opacity, scrolling diagonally, so cropping
  one corner still leaves marks everywhere.
- INVISIBLE FORENSIC watermark (spec + helper, Phase 4 embeds it):
  every clip also carries a hidden per-user/per-clip code
  (``generate_forensic_code()`` / ``record_forensic_code()``) embedded
  in the video itself, so even if the visible mark is attacked the clip
  can still be traced to the account that rendered it.
- LOGO AUTO-TRANSPARENT: an uploaded logo (JPG/PNG with a white or
  solid background) is converted to a transparent PNG before it ever
  touches a video — ``make_transparent()`` removes the background
  (PIL + numpy: background colour sampled from the corners, distance
  threshold with a soft edge) and stores the transparent version. A
  logo is NEVER burned in with a white box around it; if transparency
  cannot be produced, the logo layer is skipped and the admin is told.
- All layers are rendered at the same time as the clip itself, in the
  same FFmpeg filter chain — there is no clean "original" hidden in the
  file.

Honest limit (documented, never hidden): NO watermark is 100%
unremovable. A determined attacker with time and AI inpainting can
attack any watermark. This design makes removal very hard, slow, and
visibly degrading — a blurred / cropped / AI-cleaned copy looks
obviously damaged, which is the point.

FORENSIC (invisible) watermark — SPEC, not yet embedded:
``generate_forensic_code()`` makes a per-user/per-clip code
(``SS-<userhash><cliphash>``) and ``record_forensic_code()`` stores it.
The Phase 4 worker will embed the code's bits invisibly: 12 hex chars
= 48 bits, written into the luma (Y) channel's least-significant bit
of a fixed 48-pixel strip in one frame per second, with a 8-bit sync
pattern first so the reader can find it. Verification reads the strip
back, checks the sync pattern, and looks the code up in the store —
tracing the clip to the account even if every visible mark was
attacked. LSB embedding is invisible at normal viewing and survives
re-encoding at reasonable bitrates; it does NOT survive heavy
downscaling or aggressive re-encode, and it is NOT claimed to.
Until the worker implements it, ``embedded`` stays False in the store.


Which plans get it (``backend/data/plans.json``, field ``watermark``):
Free (₹0) ships with the watermark FORCED ON; Creator (₹799/mo),
Studio Pro (₹2,500/mo) and Business (contact-only) ship with it OFF.
An admin can toggle ``watermark`` per plan (PATCH
/api/admin/plans/{slug}), but the renderer always checks the plan —
a Free user can never turn their own watermark off from the dashboard.

Admin settings live in ``backend/data/watermark.json`` (tracked config,
like plans.json). Text and logo are SEPARATELY enable/disable-able:
``text_enabled`` and ``logo_enabled`` are independent toggles. The logo
is a URL/path for now (``logo_url`` / ``logo_key``); real R2 upload of
the logo file is Phase 2 — until then the admin pastes a URL or an
R2 key and the worker fetches it at render time.
"""
import io
import json
import os
import re
from pathlib import Path

from pydantic import BaseModel, Field

from .plans import get_plan

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_WATERMARK_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
WATERMARK_PATH = DATA_DIR / "watermark.json"

# Default ShortSage watermark logo (user-supplied lockup, 2026-11-24):
# the play-mark + "Shortsage" text, Gemini sparkle removed, upscaled
# 2x, black background removed to a real alpha channel. Shipped in
# the repo so a fresh deploy (no watermark.json yet) already carries
# the mark; the admin can still replace it via logo_url/logo_key.
DEFAULT_LOGO_PATH = str(
    Path(__file__).resolve().parent / "assets" / "shortsage-watermark.png"
)

POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")

_SEED: dict = {
    # Defaults (user decision 2026-11-22): ONE moving mark only — the
    # logo moves corner to corner; the text is OFF unless the admin
    # turns it on; the tiles are OFF (they made the frame look
    # crowded). When the text is on, it moves on the same cycle.
    "text_enabled": False,
    "logo_enabled": True,
    "text": "ShortSage",
    "logo_url": DEFAULT_LOGO_PATH,
    "logo_key": "",
    "text_position": "bottom-right",
    "logo_position": "top-left",
    "opacity": 0.5,
    "font_size": 28,
    "text_color": "white",
    "move_enabled": True,
    "move_interval_sec": 2,
    "tile_enabled": False,
    "tile_opacity": 0.12,
}


class WatermarkSettings(BaseModel):
    """Full admin settings (GET/PATCH /api/admin/watermark)."""
    text_enabled: bool = True
    logo_enabled: bool = True
    text: str = Field(default="ShortSage", min_length=1, max_length=60)
    logo_url: str = ""
    logo_key: str = ""
    text_position: str = Field(default="bottom-right", pattern="^(top-left|top-right|bottom-left|bottom-right)$")
    logo_position: str = Field(default="top-left", pattern="^(top-left|top-right|bottom-left|bottom-right)$")
    opacity: float = Field(default=0.5, ge=0.3, le=0.8)
    font_size: int = Field(default=28, ge=12, le=96)
    text_color: str = "white"
    # The main text MOVES: it jumps to the next corner every
    # move_interval_sec seconds (default 2), with a slight drift inside
    # each corner. Bottom-right is its home corner. A fixed crop/blur
    # box can never cover a moving mark.
    move_enabled: bool = True
    move_interval_sec: int = Field(default=2, ge=2, le=30)
    tile_enabled: bool = True
    tile_opacity: float = Field(default=0.12, ge=0.05, le=0.3)


class WatermarkSettingsUpdate(BaseModel):
    """Admin patch — every field optional; only given fields update."""
    text_enabled: bool | None = None
    logo_enabled: bool | None = None
    text: str | None = Field(default=None, min_length=1, max_length=60)
    logo_url: str | None = None
    logo_key: str | None = None
    text_position: str | None = Field(default=None, pattern="^(top-left|top-right|bottom-left|bottom-right)$")
    logo_position: str | None = Field(default=None, pattern="^(top-left|top-right|bottom-left|bottom-right)$")
    opacity: float | None = Field(default=None, ge=0.3, le=0.8)
    font_size: int | None = Field(default=None, ge=12, le=96)
    text_color: str | None = None
    move_enabled: bool | None = None
    move_interval_sec: int | None = Field(default=None, ge=2, le=30)
    tile_enabled: bool | None = None
    tile_opacity: float | None = Field(default=None, ge=0.05, le=0.3)


class WatermarkPublicSettings(BaseModel):
    """What the renderer needs — and all a non-admin may see.
    No admin secrets, no upload internals."""
    watermark_on: bool = True
    text_enabled: bool = True
    logo_enabled: bool = True
    text: str = "ShortSage"
    logo_url: str = ""
    text_position: str = "bottom-right"
    logo_position: str = "top-left"
    opacity: float = 0.5
    font_size: int = 28
    text_color: str = "white"
    move_enabled: bool = True
    move_interval_sec: int = 5
    tile_enabled: bool = True
    tile_opacity: float = 0.12


def _read_raw() -> dict:
    if WATERMARK_PATH.exists():
        try:
            with open(WATERMARK_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                merged = dict(_SEED)
                merged.update(data)
                return merged
        except (json.JSONDecodeError, OSError):
            pass
    return dict(_SEED)


def load_settings() -> WatermarkSettings:
    return WatermarkSettings(**_read_raw())


def public_settings(plan_slug: str | None = None) -> WatermarkPublicSettings:
    """Renderer-facing settings. ``watermark_on`` is False when the
    plan has no watermark — the renderer must then apply NO watermark
    filters at all, whatever the admin toggles say."""
    settings = load_settings()
    on = True
    if plan_slug:
        plan = get_plan(plan_slug)
        on = bool(plan.watermark) if plan is not None else True
    return WatermarkPublicSettings(
        watermark_on=on,
        text_enabled=settings.text_enabled,
        logo_enabled=settings.logo_enabled,
        text=settings.text,
        logo_url=settings.logo_url or settings.logo_key,
        text_position=settings.text_position,
        logo_position=settings.logo_position,
        opacity=settings.opacity,
        font_size=settings.font_size,
        text_color=settings.text_color,
        move_enabled=settings.move_enabled,
        move_interval_sec=settings.move_interval_sec,
        tile_enabled=settings.tile_enabled,
        tile_opacity=settings.tile_opacity,
    )


def watermark_applies(plan_slug: str) -> bool:
    """True when this plan's clips must carry the watermark."""
    plan = get_plan(plan_slug)
    return bool(plan.watermark) if plan is not None else False


def _save(settings: WatermarkSettings) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = dict(settings.model_dump())
    payload["_note"] = (
        "Admin-editable watermark settings. Text and logo are separately "
        "enable/disable-able. The watermark is burned into the video pixels "
        "by FFmpeg at render time (see build_ffmpeg_watermark_filters) — "
        "never a player overlay. No watermark is 100% unremovable."
    )
    tmp = WATERMARK_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, WATERMARK_PATH)


def update_settings(body: WatermarkSettingsUpdate) -> WatermarkSettings:
    merged = load_settings().model_dump()
    merged.update(body.model_dump(exclude_unset=True))
    # Text is fixed bottom-right and the logo sits just above it in the
    # same bottom-right cluster — positions are no longer auto-derived.
    updated = WatermarkSettings(**merged)
    _save(updated)
    return updated


# --- Logo auto-transparency (Phase 2 upload / worker) ----------------------

def make_transparent(input_path: str | os.PathLike, near: int = 32, far: int = 96) -> bytes:
    """Convert an uploaded logo to a transparent PNG.

    JPGs and PNGs with a white (or any solid-colour) background come
    back with that background removed — only the logo stays, with a
    real alpha channel. The converted PNG bytes are what gets stored
    (``logo_key``) and burned into the video; the original is never
    rendered, so a white box can never appear on a clip.

    Method (PIL + numpy — no paid service, no network):
    1. If the image already has a real alpha channel and its borders
       are mostly transparent, it is already transparent — re-encode
       as PNG and return it unchanged.
    2. Otherwise sample the background colour from the four corners
       (the most common corner colour wins — logos sit on a solid
       background, not on the logo itself).
    3. For every pixel, alpha = 0 when its colour is within ``near``
       of the background, 255 when it is beyond ``far``, and a smooth
       ramp in between (soft edge, no jagged halo). Existing alpha is
       preserved (new alpha = min(old, computed)).

    Fallback: if the background cannot be detected (e.g. a full-bleed
    photo with no solid background), the corners are not uniform — in
    that case raise ValueError and the caller must SKIP the logo layer
    and tell the admin, never render the logo with its background.
    Raises ValueError on unreadable/unsupported files.
    """
    try:
        from PIL import Image
    except ImportError as e:  # pragma: no cover
        raise ValueError("Pillow is not installed — cannot convert the logo. Install Pillow.") from e
    try:
        import numpy as np
    except ImportError as e:  # pragma: no cover
        raise ValueError("numpy is not installed — cannot convert the logo. Install numpy.") from e

    try:
        img = Image.open(input_path)
        img.load()
    except Exception as e:
        raise ValueError(f"Could not read logo image: {e}") from e
    if img.mode not in ("RGBA", "LA", "PA"):
        img = img.convert("RGBA")
    else:
        img = img.convert("RGBA")

    # int32, NOT int16: (255-0)**2 = 65025 overflows int16 (max 32767),
    # which made saturated logo colours compute a negative distance and
    # turn transparent. This was caught by the white-bg logo test.
    arr = np.asarray(img).astype(np.int32)
    rgb = arr[:, :, :3]
    alpha = arr[:, :, 3]
    h, w = rgb.shape[:2]
    if h < 2 or w < 2:
        raise ValueError("Logo image is too small to convert.")

    # 1. Already transparent? Borders mostly transparent -> keep as-is.
    border = np.concatenate([
        alpha[0, :], alpha[-1, :], alpha[:, 0], alpha[:, -1],
    ])
    if float(np.mean(border < 128)) > 0.9:
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()

    # 2. Background colour: most common colour among the corner patches.
    patch = 4
    corners = np.concatenate([
        rgb[:patch, :patch].reshape(-1, 3),
        rgb[:patch, -patch:].reshape(-1, 3),
        rgb[-patch:, :patch].reshape(-1, 3),
        rgb[-patch:, -patch:].reshape(-1, 3),
    ])
    # 2. Background colour: the MEDIAN corner colour (robust to the
    # ±1-2 dithering noise real logos carry — with a noisy near-black
    # background the exact mode can be a tiny minority even though
    # every corner pixel is visually the same colour). Uniformity is
    # judged by SPREAD: every corner pixel must sit within a tight
    # ball around the median, otherwise there is no solid background
    # to remove (e.g. a full-bleed photo).
    bg = np.median(corners, axis=0).astype(np.int32)
    spread = np.sqrt(np.sum((corners.astype(np.int32) - bg) ** 2, axis=1))
    if float(np.max(spread)) > 32:
        raise ValueError(
            "Logo background is not a solid colour — automatic removal "
            "is not possible. Upload a logo on a white or solid background, "
            "or a PNG that is already transparent."
        )

    # 3. Distance-to-background -> alpha, with a soft edge.
    dist = np.sqrt(np.sum((rgb - bg) ** 2, axis=2))
    ramp = np.clip((dist - near) / max(far - near, 1), 0.0, 1.0)
    new_alpha = np.minimum(alpha, (ramp * 255).astype(np.int32)).astype("uint8")
    out_arr = np.dstack([rgb.astype("uint8"), new_alpha])
    out_img = Image.fromarray(out_arr, mode="RGBA")
    buf = io.BytesIO()
    out_img.save(buf, format="PNG")
    return buf.getvalue()


def png_has_alpha(png_bytes: bytes) -> bool:
    """True when PNG bytes carry a real alpha channel with at least
    one fully transparent and one fully opaque pixel (i.e. the
    background was actually removed, not just stored as RGBA)."""
    try:
        from PIL import Image
    except ImportError:
        return False
    try:
        img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    except Exception:
        return False
    import numpy as _np
    a = _np.asarray(img)[:, :, 3]
    return bool(_np.any(a == 0) and _np.any(a == 255))


# --- Invisible forensic watermark (spec + helper; Phase 4 embeds) --------

FORENSIC_PATH = DATA_DIR / "forensic_codes.json"


def generate_forensic_code(user_id: str, clip_id: str) -> str:
    """Hidden per-user/per-clip code, e.g. ``SS-9F3C2A7B1E4D``.

    Deterministic: the same (user, clip) always yields the same code,
    so a clip found in the wild can be traced back without a lookup
    table — but the code is ALSO stored (see record_forensic_code).
    First 6 hex chars identify the user, last 6 the clip.
    The code itself is invisible: Phase 4 embeds its bits into the
    video (luma LSB of one frame per second — see the spec in the
    module docstring below). This helper only generates + stores the
    code; it does NOT embed anything, and must never be described as
    the embedding itself.
    """
    import hashlib

    user_hash = hashlib.sha256(f"user:{(user_id or '').strip().lower()}".encode()).hexdigest()[:6]
    clip_hash = hashlib.sha256(f"clip:{(clip_id or '').strip()}".encode()).hexdigest()[:6]
    return f"SS-{user_hash.upper()}{clip_hash.upper()}"


def record_forensic_code(clip_id: str, user_id: str) -> dict:
    """Generate the forensic code for a clip and store it (local dev:
    ``backend/data/forensic_codes.json``; production: a ``clip_forensics``
    table). Returns the stored record. Re-recording the same clip
    returns the same code (deterministic)."""
    import hashlib
    import time

    code = generate_forensic_code(user_id, clip_id)
    store: dict = {"codes": []}
    if FORENSIC_PATH.exists():
        try:
            with open(FORENSIC_PATH, encoding="utf-8") as f:
                store = json.load(f)
        except (json.JSONDecodeError, OSError):
            store = {"codes": []}
    for rec in store.get("codes", []):
        if rec.get("clip_id") == clip_id:
            return rec
    record = {
        "clip_id": clip_id,
        "code": code,
        # Only a hash of the user id is stored — never the raw email.
        "user_id_hash": hashlib.sha256((user_id or "").strip().lower().encode()).hexdigest()[:12],
        "created_at": int(time.time()),
        "embedded": False,  # becomes True when the Phase 4 worker embeds it
    }
    store.setdefault("codes", []).append(record)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = FORENSIC_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, FORENSIC_PATH)
    return record


def get_forensic_code(clip_id: str) -> dict | None:
    """Look up the stored forensic record for a clip, or None."""
    if not FORENSIC_PATH.exists():
        return None
    try:
        with open(FORENSIC_PATH, encoding="utf-8") as f:
            store = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None
    for rec in store.get("codes", []):
        if rec.get("clip_id") == clip_id:
            return rec
    return None


# --- FFmpeg render spec (Phase 4 worker calls this) -------------------------

def _escape_drawtext(text: str) -> str:
    """Escape a drawtext value: backslash, colon, single-quote, %."""
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def _corner_value(position: str, axis: str, margin: int) -> str:
    """Static corner value for drawtext/overlay (no commas)."""
    if axis == "x":
        return str(margin) if position.endswith("left") else f"W-tw-{margin}"
    return str(margin) if position.startswith("top") else f"H-th-{margin}"


def _overlay_corner_value(position: str, axis: str, margin: int) -> str:
    """Static corner value for an overlay input: same corners as
    ``_corner_value`` but the overlaid image's own size is ``w``/``h``
    (drawtext's text size is ``tw``/``th``)."""
    if axis == "x":
        return str(margin) if position.endswith("left") else f"W-w-{margin}"
    return str(margin) if position.startswith("top") else f"H-h-{margin}"


def _moving_overlay_expr(position: str, axis: str, interval: int, margin: int) -> str:
    """Moving corner expression for an overlay input: ONE logo that
    jumps to the next corner every ``interval`` seconds, cycling
    bottom-right -> bottom-left -> top-right -> top-left — and
    disappears from the old corner, because there is only ever one
    overlay instance. Same cycle as ``_moving_corner_expr`` (the
    text), so logo and text never share a corner when their home
    positions differ. Contains commas — the caller MUST single-quote
    it in the filter."""
    corners = ["bottom-right", "bottom-left", "top-right", "top-left"]
    start = corners.index(position) if position in corners else 0
    ordered = [corners[(start + i) % 4] for i in range(4)]
    step = f"mod(floor(t/{interval}),4)"
    values = [_overlay_corner_value(c, axis, margin) for c in ordered]
    expr = values[3]
    for i in (2, 1, 0):
        expr = f"if(eq({step},{i}),{values[i]},{expr})"
    drift = "mod(t*3,10)" if axis == "x" else "mod(t*2,8)"
    return f"({expr})+{drift}"


def _moving_corner_expr(position: str, axis: str, interval: int, margin: int) -> str:
    """Moving corner expression: the mark jumps to the next corner
    every ``interval`` seconds, cycling bottom-right -> bottom-left ->
    top-right -> top-left, with a slight drift inside each corner
    (``+mod(t*3,10)`` on x, ``+mod(t*2,8)`` on y) so even a blur box
    that covers one corner exactly still misses the mark as it drifts.
    FFmpeg evaluates this per frame. The returned string contains
    commas — the caller MUST single-quote it in the filter, or
    FFmpeg's filtergraph parser splits it into broken filters."""
    corners = ["bottom-right", "bottom-left", "top-right", "top-left"]
    start = corners.index(position) if position in corners else 0
    ordered = [corners[(start + i) % 4] for i in range(4)]
    step = f"mod(floor(t/{interval}),4)"
    values = [_corner_value(c, axis, margin) for c in ordered]
    expr = values[3]
    for i in (2, 1, 0):
        expr = f"if(eq({step},{i}),{values[i]},{expr})"
    drift = "mod(t*3,10)" if axis == "x" else "mod(t*2,8)"
    return f"({expr})+{drift}"


def build_ffmpeg_watermark_filters(
    plan_slug: str,
    settings: WatermarkSettings | None = None,
    width: int = 1080,
    height: int = 1920,
    font_file: str = "",
    bold_font_file: str = "",
    input_label: str = "[0:v]",
) -> str:
    """Build the FFmpeg filter_complex string that burns the watermark
    into a clip, or "" when no watermark applies.

    Layout (Gemini style, but MOVING — maximum anti-removal):
    - Text on -> a BOLD drawtext, light text with a dark shadow so it
      stays readable on light AND dark video (auto-contrast note: the
      shadow is what keeps it readable on bright frames; the white
      text is what keeps it readable on dark frames — Phase 4 may
      additionally sample frame luma and flip to dark text + light
      shadow on very bright scenes). It MOVES: every
      ``move_interval_sec`` seconds (default 2) it jumps to the next
      corner — bottom-right (home) -> bottom-left -> top-right ->
      top-left, cycling — with a slight drift inside each corner, so
      a fixed crop box or blur spot can never cover it.
    - Logo on AND a logo source set (logo_url/logo_key) -> an overlay
      taking input [1:v] (the logo image, already converted to a
      transparent PNG by ``make_transparent()`` — never with a white
      box). It MOVES: ONE logo that jumps to the next corner every
      ``move_interval_sec`` seconds — bottom-right -> bottom-left ->
      top-right -> top-left — and disappears from the old corner,
      because there is only ever one overlay instance. When the text
      is also on, logo and text run the same cycle from different
      home corners, so they never share a corner. Logo on with no
      source -> logo skipped (a missing image must never break a
      render).
    - Tile on (and text on) -> TWO faint drawtext layers, repeated
      text, low opacity, scrolling DIAGONALLY across the whole frame
      in opposite directions. This is the anti-removal layer: cropping
      any corner still leaves faint marks everywhere. Tiles are OFF
      by default (they make the frame look crowded) — the admin can
      turn them on.

    Rules (unit-checkable):
    - Plan without watermark (Studio Pro / Enterprise) -> "".
    - Both text and logo disabled -> "".

    The caller runs it as filter_complex with input 0 = clip video and
    input 1 = logo image (only when the returned string mentions
    "[1:v]"). Output label is [vout]. ``font_file`` is the regular font
    (Noto Sans) and ``bold_font_file`` the bold font (Noto Sans Bold)
    — the worker downloads Noto fonts once into worker/fonts/ and
    passes both. The main text uses the BOLD font; the faint tile uses
    the regular font. Pass them whenever rendering for real — drawtext
    has no reliable default font. ``input_label`` is the video the
    watermark draws on (default "[0:v]") — the Phase 4 renderer passes
    the label of its subtitles output ("[vs]") so the watermark sits
    at the END of the chain, after the ratio crop and the subtitles.
    """
    settings = settings or load_settings()
    if not watermark_applies(plan_slug):
        return ""
    if not settings.text_enabled and not settings.logo_enabled:
        return ""

    scale = max(height, 1) / 1080.0
    fontsize = max(12, round(settings.font_size * scale))
    alpha = settings.opacity
    color = settings.text_color or "white"
    text = _escape_drawtext(settings.text or "ShortSage")
    # Bottom-right margin: exactly 20px (x=W-tw-20, y=H-th-20).
    margin = 20
    shadow = 2

    font_opt = f"fontfile={font_file}:" if font_file else ""
    bold_opt = f"fontfile={bold_font_file}:" if bold_font_file else font_opt

    filters: list[str] = []
    current = input_label
    idx = 0

    if settings.text_enabled:
        # BOLD text, light on dark shadow (readable on light AND dark
        # video), MOVING: jumps to the next corner every
        # move_interval_sec seconds with a slight drift inside each
        # corner. Bottom-right is the home corner. The if(...) corner
        # expressions contain commas, so they are single-quoted.
        if settings.move_enabled:
            x = "'" + _moving_corner_expr(settings.text_position, "x", settings.move_interval_sec, margin) + "'"
            y = "'" + _moving_corner_expr(settings.text_position, "y", settings.move_interval_sec, margin) + "'"
        else:
            x = f"W-tw-{margin}"
            y = f"H-th-{margin}"
        filters.append(
            f"{current}drawtext={bold_opt}text='{text}':fontsize={fontsize}:"
            f"fontcolor={color}@{alpha}:"
            f"shadowcolor=black@0.6:shadowx={shadow}:shadowy={shadow}:"
            f"x={x}:y={y}[v{idx}]"
        )
        current = f"[v{idx}]"
        idx += 1

        if settings.tile_enabled:
            # TWO faint tiled repeats, scrolling DIAGONALLY across the
            # whole frame in opposite directions, so no single blur
            # spot or corner crop can hide them.
            tile_text = _escape_drawtext("  •  ".join([settings.text or "ShortSage"] * 3))
            tile_fontsize = max(10, round(fontsize * 0.6))
            filters.append(
                f"{current}drawtext={font_opt}text='{tile_text}':fontsize={tile_fontsize}:"
                f"fontcolor={color}@{settings.tile_opacity}:"
                f"x='mod(t*40,W)':y='mod(t*40,W)*H/W-th/2'[v{idx}]"
            )
            current = f"[v{idx}]"
            idx += 1
            filters.append(
                f"{current}drawtext={font_opt}text='{tile_text}':fontsize={tile_fontsize}:"
                f"fontcolor={color}@{settings.tile_opacity}:"
                f"x='mod(t*40+W/2,W)':y='H-mod(t*40+W/2,W)*H/W-th/2'[v{idx}]"
            )
            current = f"[v{idx}]"
            idx += 1

    if settings.logo_enabled and (settings.logo_url or settings.logo_key):
        # Logo MOVING (default): ONE logo that jumps to the next corner
        # every move_interval_sec seconds — bottom-right -> bottom-left
        # -> top-right -> top-left — and disappears from the old
        # corner, because there is only ever one overlay instance.
        # Scaled to ~12% of frame width. Input [1:v] MUST be the
        # transparent PNG produced by make_transparent(). When
        # move_enabled is off, the logo sits FIXED at its home corner.
        logo_w = max(48, round(width * 0.14))
        if settings.move_enabled:
            ox = "'" + _moving_overlay_expr(settings.logo_position, "x", settings.move_interval_sec, margin) + "'"
            oy = "'" + _moving_overlay_expr(settings.logo_position, "y", settings.move_interval_sec, margin) + "'"
        else:
            ox = f"W-w-{margin}"
            oy = f"H-h-{margin}"
        filters.append(
            f"[1:v]scale={logo_w}:-1:flags=lanczos[logo];"
            f"{current}[logo]overlay=x={ox}:y={oy}:format=auto[v{idx}]"
        )
        current = f"[v{idx}]"
        idx += 1

    if not filters:
        return ""
    # Rename the final output label to [vout] for the caller.
    out = ";".join(filters)
    return re.sub(r"\[v\d+\]$", "[vout]", out)


def build_custom_logo_filters(
    width: int = 1080,
    height: int = 1920,
    move_enabled: bool = True,
    move_interval_sec: int = 2,
    input_label: str = "[0:v]",
) -> str:
    """Logo-only moving watermark for a USER's own logo.

    Same treatment as the ShortSage logo: ONE logo that jumps to the
    next corner every ``move_interval_sec`` seconds (bottom-right
    home -> bottom-left -> top-right -> top-left), scaled to ~14% of
    frame width, input [1:v] MUST be the transparent PNG produced by
    ``make_transparent()``. No text, no tiles — the user's mark is the
    only mark on the clip, and it REPLACES the ShortSage watermark
    (the caller uses this instead of
    ``build_ffmpeg_watermark_filters`` when a custom logo applies).
    Output label is [vout]."""
    margin = 20
    logo_w = max(48, round(width * 0.14))
    if move_enabled:
        ox = "'" + _moving_overlay_expr("bottom-right", "x", move_interval_sec, margin) + "'"
        oy = "'" + _moving_overlay_expr("bottom-right", "y", move_interval_sec, margin) + "'"
    else:
        ox = f"W-w-{margin}"
        oy = f"H-h-{margin}"
    return (
        f"[1:v]scale={logo_w}:-1:flags=lanczos[logo];"
        f"{input_label}[logo]overlay=x={ox}:y={oy}:format=auto[vout]"
    )
