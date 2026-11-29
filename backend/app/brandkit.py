"""Phase 6 — Brand Kit (server-side only).

Per-user brand assets: logos, brand colours, custom fonts, caption
templates (plus 6 shipped presets) and intro/outro clips. Everything
here is plain functions the coordinator wires into ``main.py``; an
``APIRouter`` is also exposed (it resolves identity through a deferred
import of ``main._identity_email``, the same pattern
``live_watch.py`` uses, so there is no circular import at load time).

Trust model — EVERY upload is untrusted:
- Logos: PNG/JPG/SVG only, max 2 MB. The REAL type is checked by
  magic bytes, never the filename or Content-Type. Raster images are
  re-encoded with Pillow to PNG (RGBA, metadata stripped). SVGs are
  sanitised as XML first (no <script>, no event handlers, no external
  hrefs, no <foreignObject>/<iframe>, no external <image>) and then
  converted to PNG server-side with cairosvg. A raw SVG is NEVER
  stored or served — only the converted PNG.
- Fonts: TTF/OTF/WOFF2 only, max 5 MB. fontTools must open the file
  and its sfntVersion must match the claimed type; a renamed
  executable or a corrupt file is rejected.
- Intro/outro: MP4/MOV only, ffprobe-checked (must have a video
  stream, at most 5 s). They are normalised to the rendered clip's
  dimensions/audio at post-process time and concatenated — a
  re-render only, never a re-transcribe.
- Plan gates are enforced here, server-side, from the user's
  effective plan (read tolerantly with getattr + defaults, so this
  module works before ``plans.py`` gains the real fields — the
  coordinator adds ``brandkit_max_logos`` / ``brandkit_max_fonts`` /
  ``brandkit_max_templates`` / ``brandkit_intro_outro`` there).

Free gets 0 logos because the ShortSage watermark is forced ON for
Free plans — a Free user can never put their own logo on a clip.

Caption safe area: captions sit bottom-centre in the lower-middle
of a 1080x1920 frame (see ``caption_style.build_word_ass``: bottom
margin 140px at 1920 high, 72px font, Alignment 2). The safe area
below is that band, in frame fractions. A logo rect that intersects
it is rejected with a clear message — so bottom-centre placements
are rejected, top corners always pass, and a bottom corner passes
only while it stays clear of the centred caption band.

Storage: per-user files under ``backend/data/brandkit/<sha256(email)>``.
``brandkit_usage()`` sums them for storage accounting;
``delete_user_brandkit()`` removes them all (account deletion).
"""
import hashlib
import io
import json
import os
import re
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from .ffmpeg_errors import ffmpeg_error_summary

# ---------------------------------------------------------------------------
# Paths / store
# ---------------------------------------------------------------------------

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_BRANDKIT_DATA_DIR")
_DATA_DIR_FALLBACK = os.environ.get("SHORTSAGE_DATA_DIR")
DATA_DIR = (Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else
            Path(_DATA_DIR_FALLBACK) if _DATA_DIR_FALLBACK else
            Path(__file__).resolve().parent.parent / "data")
STORE_PATH = DATA_DIR / "brandkit.json"
FILES_DIR = DATA_DIR / "brandkit"

MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_FONT_BYTES = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 100 * 1024 * 1024  # intro/outro sanity cap (ffprobe is the real gate)
MAX_INTRO_OUTRO_SEC = 5.0
MAX_LOGO_PIXELS = 16_000_000  # decompression-bomb guard (Pillow also enforces its own)
LOGO_CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")
CROP_MODES = ("center", "face_track", "manual", "two_person", "fit_blur")

# Captions sit bottom-centre, lower-middle: margin_v 140px at 1920
# high + a 72px font, up to two lines, centred, ~70% of frame width.
# Fractions of a 1080x1920 frame. A logo rect intersecting this band
# is rejected (see logo_rect_overlaps_caption()).
CAPTION_SAFE_AREA = {"x_min": 0.15, "x_max": 0.85, "y_min": 0.84, "y_max": 0.96}

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# Per-plan limits. Read tolerantly from the plan object (getattr +
# defaults) so this works before plans.py gains the real fields.
# Free gets 0 logos: the ShortSage watermark is forced ON for Free.
BRANDKIT_LIMITS = {
    "starter": {"logos": 0, "fonts": 0, "templates": 0, "intro_outro": False},
    "creator": {"logos": 1, "fonts": 2, "templates": 3, "intro_outro": True},
    "studio-pro": {"logos": 3, "fonts": 5, "templates": 10, "intro_outro": True},
    "enterprise": {"logos": 10, "fonts": 10, "templates": 100, "intro_outro": True},
}
# Unknown slugs fall back to the Free values — never to a paid tier.
_DEFAULT_LIMITS = dict(BRANDKIT_LIMITS["starter"])


def _plan_slug(plan) -> str:
    if plan is None:
        return "starter"
    if isinstance(plan, str):
        return plan.strip().lower() or "starter"
    if isinstance(plan, dict):
        return str(plan.get("slug") or "starter").strip().lower()
    return str(getattr(plan, "slug", None) or "starter").strip().lower()


def _plan_name(plan) -> str:
    if isinstance(plan, dict):
        return str(plan.get("name") or _plan_slug(plan))
    return str(getattr(plan, "name", None) or _plan_slug(plan))


def _plan_field(plan, field: str, default):
    """Tolerant plan-field read: dict key, then attribute, then default."""
    if isinstance(plan, dict):
        value = plan.get(field)
    else:
        value = getattr(plan, field, None)
    return default if value is None else value


def brandkit_limits(plan) -> dict:
    """{logos, fonts, templates, intro_outro} for this plan.

    Prefers the real plan fields when present
    (``brandkit_max_logos`` etc. — the coordinator adds them to
    plans.py); otherwise the per-slug table above. A plan object
    that carries neither falls back to the Free values."""
    slug = _plan_slug(plan)
    table = BRANDKIT_LIMITS.get(slug, _DEFAULT_LIMITS)
    return {
        "logos": int(_plan_field(plan, "brandkit_max_logos", table["logos"])),
        "fonts": int(_plan_field(plan, "brandkit_max_fonts", table["fonts"])),
        "templates": int(_plan_field(plan, "brandkit_max_templates", table["templates"])),
        "intro_outro": bool(_plan_field(plan, "brandkit_intro_outro", table["intro_outro"])),
    }


def _require(plan, kind: str, limit: int) -> None:
    """Plan gate for one brand-kit feature. Raises PermissionError
    (the router maps it to 403) naming the plan needed."""
    if limit > 0:
        return
    need = {"logos": "Creator", "fonts": "Creator",
            "templates": "Creator", "intro_outro": "Creator"}.get(kind, "Creator")
    raise PermissionError(
        f"Brand-kit {kind} need the {need} plan or above. Your "
        f"{_plan_name(plan)} plan does not include them — upgrade to "
        f"{need} to use brand kits.")


# ---------------------------------------------------------------------------
# Presets (shipped in code, served by the API)
# ---------------------------------------------------------------------------

PRESETS = [
    {"id": "bold-pop", "name": "Bold Pop", "bold": True,
     "caption_style": {"font_size": 72, "outline": 4, "shadow": 2,
                       "highlight_color": "#FFD60A", "text_color": "#FFFFFF",
                       "max_words_per_line": 4, "position": "bottom",
                       "animation": "word_highlight", "background_box": False},
     "crop_mode": "center",
     "colours": {"primary": "#FFD60A", "secondary": "#FFFFFF", "caption_highlight": "#FFD60A"}},
    {"id": "clean-minimal", "name": "Clean Minimal", "bold": True,
     "caption_style": {"font_size": 56, "outline": 2, "shadow": 1,
                       "highlight_color": "#FFFFFF", "text_color": "#FFFFFF",
                       "max_words_per_line": 4, "position": "bottom",
                       "animation": "word_highlight", "background_box": False},
     "crop_mode": "center",
     "colours": {"primary": "#FFFFFF", "secondary": "#FFFFFF", "caption_highlight": "#FFFFFF"}},
    {"id": "cinema", "name": "Cinema", "bold": True,
     "caption_style": {"font_size": 60, "outline": 3, "shadow": 2,
                       "highlight_color": "#FFE8B3", "text_color": "#FFFFFF",
                       "max_words_per_line": 4, "position": "bottom",
                       "animation": "word_highlight", "background_box": False},
     "crop_mode": "center",
     "colours": {"primary": "#FFE8B3", "secondary": "#FFFFFF", "caption_highlight": "#FFE8B3"}},
    {"id": "neon-night", "name": "Neon Night", "bold": True,
     "caption_style": {"font_size": 72, "outline": 4, "shadow": 2,
                       "highlight_color": "#22D3EE", "text_color": "#FFFFFF",
                       "max_words_per_line": 4, "position": "bottom",
                       "animation": "word_highlight", "background_box": False},
     "crop_mode": "center",
     "colours": {"primary": "#22D3EE", "secondary": "#FFFFFF", "caption_highlight": "#22D3EE"}},
    {"id": "news-lower-third", "name": "News Lower-Third", "bold": True,
     "caption_style": {"font_size": 52, "outline": 3, "shadow": 2,
                       "highlight_color": "#FFFFFF", "text_color": "#FFFFFF",
                       "max_words_per_line": 4, "position": "bottom",
                       "animation": "word_highlight", "background_box": False},
     "crop_mode": "center",
     "colours": {"primary": "#FFFFFF", "secondary": "#FFFFFF", "caption_highlight": "#FFFFFF"}},
]
_PRESETS_BY_ID = {p["id"]: p for p in PRESETS}

DEFAULT_COLOURS = {"primary": "#FFD60A", "secondary": "#FFFFFF",
                   "caption_highlight": "#FFD60A"}


def list_presets() -> list[dict]:
    """The 6 shipped presets (deep copies — callers must not mutate them)."""
    return json.loads(json.dumps(PRESETS))


# ---------------------------------------------------------------------------
# Store helpers
# ---------------------------------------------------------------------------

def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def _user_key(email: str) -> str:
    """Filesystem key for a user — a hash, never the raw email, so no
    email characters can steer a path."""
    return hashlib.sha256(_norm_email(email).encode()).hexdigest()[:16]


def _user_dir(email: str) -> Path:
    return FILES_DIR / _user_key(email)


def _load_store() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                # Phase 7: the "workspaces" section sits beside
                # "users"; a store written before it existed backfills
                # to an empty section.
                if not isinstance(data.get("workspaces"), dict):
                    data["workspaces"] = {}
                return data
        except (json.JSONDecodeError, OSError):
            return {"users": {}, "workspaces": {}}
    return {"users": {}, "workspaces": {}}


def _save_store(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _default_user_state() -> dict:
    return {"colours": dict(DEFAULT_COLOURS), "logos": [], "fonts": [],
            "templates": [], "default_template_id": None,
            "intro": None, "outro": None}


def _get_user(email: str, store: dict | None = None) -> dict:
    store = store if store is not None else _load_store()
    state = store["users"].get(_norm_email(email))
    if not isinstance(state, dict):
        return _default_user_state()
    merged = _default_user_state()
    merged.update(state)
    return merged


def _put_user(email: str, state: dict) -> None:
    store = _load_store()
    store["users"][_norm_email(email)] = state
    _save_store(store)


# ---------------------------------------------------------------------------
# Workspace brand kits (Phase 7 team workspaces, §1.7 / §5.6)
# ---------------------------------------------------------------------------
# A workspace has ONE brand kit, shared by all members, with exactly
# the same shape as a user brand kit. It lives in the same
# brandkit.json under a "workspaces" section beside "users", and its
# files live under brandkit/ws_<hash>/, mirroring the per-user
# brandkit/<hash>/ layout. Limits resolve from the OWNER's plan,
# never from the acting member's plan — callers pass the owner's
# plan to brandkit_limits() / get_workspace_brandkit().

def _ws_key(workspace_id: str) -> str:
    """Filesystem key for a workspace — a hash, never the raw id."""
    return "ws_" + hashlib.sha256(str(workspace_id).encode()).hexdigest()[:16]


def _ws_dir(workspace_id: str) -> Path:
    return FILES_DIR / _ws_key(workspace_id)


def _get_ws(workspace_id: str, store: dict | None = None) -> dict:
    store = store if store is not None else _load_store()
    state = (store.get("workspaces") or {}).get(str(workspace_id))
    if not isinstance(state, dict):
        return _default_user_state()
    merged = _default_user_state()
    merged.update(state)
    return merged


def _put_ws(workspace_id: str, state: dict) -> None:
    store = _load_store()
    store.setdefault("workspaces", {})[str(workspace_id)] = state
    _save_store(store)


def get_workspace_brandkit(workspace_id: str, plan=None) -> dict:
    """The full brand-kit state for a workspace (same shape as
    get_brandkit, with the OWNER's plan limits)."""
    state = _get_ws(workspace_id)
    logos = [_public_logo(r) for r in state["logos"]]
    return {
        "colours": dict(state["colours"]),
        "logo": logos[0] if logos else None,
        "logos": logos,
        "fonts": [_public_font(r) for r in state["fonts"]],
        "templates": [_public_template(r) for r in state["templates"]],
        "default_template_id": state.get("default_template_id"),
        "intro": state.get("intro"),
        "outro": state.get("outro"),
        "limits": brandkit_limits(plan),
        "presets": list_presets(),
    }


def workspace_logo_path(workspace_id: str, logo_id: str | None = None) -> str | None:
    """Stored PNG path of the workspace's logo (first logo when no
    id is given), or None."""
    state = _get_ws(workspace_id)
    recs = state["logos"]
    if not recs:
        return None
    rec = next((r for r in recs if logo_id and r["id"] == logo_id),
               recs[0] if logo_id is None else None)
    if rec is None:
        return None
    path = rec.get("path") or ""
    return path if path and os.path.isfile(path) else None


def workspace_font_path(workspace_id: str, font_id: str) -> str | None:
    """Stored path of one of the workspace's fonts, or None."""
    state = _get_ws(workspace_id)
    for rec in state["fonts"]:
        if rec["id"] == font_id:
            path = rec.get("path") or ""
            return path if path and os.path.isfile(path) else None
    return None


def apply_workspace_template(workspace_id: str, template_id: str) -> dict:
    """Resolve a workspace template (preset or saved) to the values
    a render uses — the workspace mirror of apply_template()."""
    state = _get_ws(workspace_id)
    preset = _PRESETS_BY_ID.get(template_id)
    if preset is not None:
        return {"template_id": preset["id"], "name": preset["name"],
                "caption_style": _resolve_caption_style(preset["caption_style"]),
                "crop_mode": preset["crop_mode"],
                "colours": dict(preset["colours"]),
                "logo_id": None, "font_id": None, "preset_id": preset["id"]}
    rec = next((r for r in state["templates"] if r["id"] == template_id), None)
    if rec is None:
        raise ValueError(f"No template or preset with id {template_id}.")
    return {"template_id": rec["id"], "name": rec["name"],
            "caption_style": _resolve_caption_style(rec["caption_style"]),
            "crop_mode": rec["crop_mode"],
            "colours": dict(rec["colours"]),
            "logo_id": rec.get("logo_id"), "font_id": rec.get("font_id"),
            "preset_id": None}


def workspace_brandkit_usage(workspace_id: str) -> int:
    """Bytes of brand-kit files owned by a workspace (sum of its
    brandkit/ws_<hash>/ directory)."""
    total = 0
    ws_dir = _ws_dir(workspace_id)
    try:
        if ws_dir.is_dir():
            for p in ws_dir.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    try:
                        total += p.stat().st_size
                    except OSError:
                        continue
    except OSError:
        pass
    return total


def delete_workspace_brandkit(workspace_id: str) -> dict:
    """Remove ALL of a workspace's brand assets (files + store
    record) — the hook workspace deletion calls. Missing assets are
    not an error."""
    import shutil

    ws_dir = _ws_dir(workspace_id)
    freed = workspace_brandkit_usage(workspace_id)
    files_deleted = 0
    if ws_dir.is_dir():
        try:
            files_deleted = sum(1 for _ in ws_dir.rglob("*") if _.is_file())
            shutil.rmtree(ws_dir)
        except OSError:
            pass
    store = _load_store()
    if str(workspace_id) in (store.get("workspaces") or {}):
        del store["workspaces"][str(workspace_id)]
        _save_store(store)
    return {"deleted_bytes": freed, "files_deleted": files_deleted}


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _public_logo(rec: dict) -> dict:
    return {"id": rec["id"], "filename": rec.get("filename", ""),
            "width": rec.get("width"), "height": rec.get("height"),
            "size_bytes": rec.get("size_bytes"),
            "url": "/api/brandkit/logo/file",
            "corner": rec.get("corner", "top-right"),
            "size": rec.get("size", 0.14), "opacity": rec.get("opacity", 1.0),
            "created_at": rec.get("created_at")}


def _public_font(rec: dict) -> dict:
    return {"id": rec["id"], "filename": rec.get("filename", ""),
            "format": rec.get("format"), "family": rec.get("family"),
            "size_bytes": rec.get("size_bytes"),
            "created_at": rec.get("created_at")}


def _public_template(rec: dict) -> dict:
    return {"id": rec["id"], "name": rec.get("name", ""),
            "caption_style": rec.get("caption_style", {}),
            "crop_mode": rec.get("crop_mode", "center"),
            "colours": rec.get("colours", {}),
            "logo_id": rec.get("logo_id"), "font_id": rec.get("font_id"),
            "preset_id": rec.get("preset_id"),
            "created_at": rec.get("created_at")}


def get_brandkit(user_email: str, plan=None) -> dict:
    """The full brand-kit state for the GET /api/brandkit response."""
    state = _get_user(user_email)
    logos = [_public_logo(r) for r in state["logos"]]
    return {
        "colours": dict(state["colours"]),
        "logo": logos[0] if logos else None,
        "logos": logos,
        "fonts": [_public_font(r) for r in state["fonts"]],
        "templates": [_public_template(r) for r in state["templates"]],
        "default_template_id": state.get("default_template_id"),
        "intro": state.get("intro"),
        "outro": state.get("outro"),
        "limits": brandkit_limits(plan),
        "presets": list_presets(),
    }


# ---------------------------------------------------------------------------
# Colours
# ---------------------------------------------------------------------------

def validate_colours(colours: dict) -> dict:
    """Validate {primary, secondary, caption_highlight} hex colours."""
    if not isinstance(colours, dict):
        raise ValueError("Colours must be an object with primary, secondary and caption_highlight.")
    out = {}
    for key in ("primary", "secondary", "caption_highlight"):
        value = colours.get(key)
        if not isinstance(value, str) or not _HEX_RE.match(value):
            raise ValueError(f"{key} must be a hex colour like #FFFFFF.")
        out[key] = value.upper()
    return out


def set_colours(user_email: str, colours: dict) -> dict:
    """Store the user's brand colours (all plans — colours are just
    defaults for new projects). Returns the stored colours."""
    validated = validate_colours(colours)
    state = _get_user(user_email)
    state["colours"] = validated
    _put_user(user_email, state)
    return dict(validated)


def get_brand_colours(user_email: str) -> dict:
    """Brand colours for a user — the render path's defaults for new
    projects. Never raises: missing state means the defaults."""
    try:
        return dict(_get_user(user_email)["colours"])
    except Exception:  # noqa: BLE001 - colours must never break a render
        return dict(DEFAULT_COLOURS)


# ---------------------------------------------------------------------------
# Logo placement vs the caption safe area
# ---------------------------------------------------------------------------

def logo_rect(corner: str, size_frac: float, logo_w: int, logo_h: int,
              frame_w: int = 1080, frame_h: int = 1920, margin: int = 20) -> dict:
    """Logo rect in frame pixels for a corner + size (fraction of
    frame width). The logo keeps its aspect ratio."""
    w = max(1, int(round(float(size_frac) * frame_w)))
    h = max(1, int(round(w * (float(logo_h) / max(float(logo_w), 1)))))
    if corner.endswith("left"):
        x = margin
    else:
        x = frame_w - margin - w
    if corner.startswith("top"):
        y = margin
    else:
        y = frame_h - margin - h
    return {"x": x, "y": y, "w": w, "h": h}


def rect_overlaps_caption(rect: dict, frame_w: int = 1080, frame_h: int = 1920) -> bool:
    """True when a pixel rect intersects CAPTION_SAFE_AREA."""
    area = CAPTION_SAFE_AREA
    ax0, ay0 = area["x_min"] * frame_w, area["y_min"] * frame_h
    ax1, ay1 = area["x_max"] * frame_w, area["y_max"] * frame_h
    rx0, ry0 = float(rect["x"]), float(rect["y"])
    rx1, ry1 = rx0 + float(rect["w"]), ry0 + float(rect["h"])
    return rx0 < ax1 and rx1 > ax0 and ry0 < ay1 and ry1 > ay0


def validate_logo_placement(corner: str, size_frac: float, logo_w: int, logo_h: int,
                            frame_w: int = 1080, frame_h: int = 1920) -> dict:
    """Validate a logo placement. Returns the rect, or raises
    ValueError naming the clash with the caption safe area."""
    if corner not in LOGO_CORNERS:
        raise ValueError(f"Logo corner must be one of: {', '.join(LOGO_CORNERS)}.")
    try:
        size_frac = float(size_frac)
    except (TypeError, ValueError):
        raise ValueError("Logo size must be a number (fraction of frame width).") from None
    if not (0.05 <= size_frac <= 0.30):
        raise ValueError("Logo size must be between 0.05 and 0.30 of the frame width.")
    rect = logo_rect(corner, size_frac, logo_w, logo_h, frame_w, frame_h)
    if rect_overlaps_caption(rect, frame_w, frame_h):
        raise ValueError(
            "That logo placement would cover the captions. Captions sit "
            "bottom-centre in the lower-middle of the frame — move the logo "
            "to a top corner, or make it smaller, so it stays clear of them.")
    return rect


def _validate_opacity(opacity) -> float:
    try:
        value = float(opacity)
    except (TypeError, ValueError):
        raise ValueError("Logo opacity must be a number between 0.1 and 1.") from None
    if not (0.1 <= value <= 1.0):
        raise ValueError("Logo opacity must be between 0.1 and 1.")
    return value


# ---------------------------------------------------------------------------
# Logo upload (PNG/JPG/SVG — magic bytes, re-encode, sanitise)
# ---------------------------------------------------------------------------

def _detect_logo_type(data: bytes) -> str:
    """Real logo type from magic bytes. 'png' | 'jpg' | 'svg' | ''."""
    if len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(data) >= 3 and data[:3] == b"\xff\xd8\xff":
        return "jpg"
    stripped = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped[:5].lower() == b"<?xml" or stripped[:4].lower() == b"<svg":
        return "svg"
    return ""


def _sanitise_svg(data: bytes) -> bytes:
    """Parse an SVG as XML and reject anything dangerous, then return
    the serialised (sanitised) bytes. Rejects: DOCTYPE/ENTITY
    declarations (XXE / billion-laughs), <script>, <foreignObject>,
    <iframe>, event-handler attributes (on*), javascript: URLs, and
    external hrefs on <image>/<use>/<a> (only #fragment and
    data:image: references are allowed). A <style> with @import or
    url( is rejected — it could pull remote content at render time."""
    text_head = data[:4096].decode("utf-8", errors="ignore").lower()
    if "<!doctype" in text_head or "<!entity" in text_head:
        raise ValueError("SVG with a DOCTYPE or ENTITY declaration is not allowed.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"SVG is not valid XML: {e}") from e
    tag_local = root.tag.rsplit("}", 1)[-1].lower()
    if tag_local != "svg":
        raise ValueError("SVG file must have an <svg> root element.")
    bad_tags = {"script", "foreignobject", "iframe", "object", "embed", "link", "meta"}
    for el in root.iter():
        local = el.tag.rsplit("}", 1)[-1].lower()
        if local in bad_tags:
            raise ValueError(f"SVG contains a forbidden <{local}> element.")
        for attr, value in list(el.attrib.items()):
            attr_local = attr.rsplit("}", 1)[-1].lower()
            if attr_local.startswith("on"):
                raise ValueError(f"SVG contains a forbidden event-handler attribute: {attr_local}.")
            val = (value or "").strip().lower()
            if "javascript:" in val or "vbscript:" in val:
                raise ValueError("SVG contains a forbidden script URL.")
            if attr_local in ("href", "xlink:href"):
                if val.startswith(("http://", "https://", "//", "ftp://", "file://")):
                    raise ValueError("SVG contains an external link — external references are not allowed.")
                if local == "image" and not (val.startswith("#") or val.startswith("data:image/") or val == ""):
                    raise ValueError("SVG <image> must reference an embedded image or a fragment, not an external file.")
                if local == "use" and not val.startswith("#"):
                    raise ValueError("SVG <use> must reference a fragment inside the same file.")
        if local == "style":
            style_text = "".join(el.itertext()).lower()
            if "@import" in style_text or "url(" in style_text:
                raise ValueError("SVG <style> must not import or reference external content.")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _svg_to_png(svg_bytes: bytes) -> bytes:
    try:
        import cairosvg
    except ImportError as e:  # pragma: no cover
        raise ValueError("SVG conversion is unavailable on this server (cairosvg is not installed).") from e
    try:
        return cairosvg.svg2png(bytestring=svg_bytes)
    except Exception as e:
        raise ValueError(f"SVG could not be converted to PNG: {e}") from e


def _raster_to_png(data: bytes) -> tuple[bytes, int, int]:
    """Re-encode a raster logo to PNG (RGBA), metadata stripped.
    Returns (png_bytes, width, height)."""
    try:
        from PIL import Image
    except ImportError as e:  # pragma: no cover
        raise ValueError("Image conversion is unavailable on this server (Pillow is not installed).") from e
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as e:
        raise ValueError(f"Logo image could not be read: {e}") from e
    if img.format not in ("PNG", "JPEG"):
        raise ValueError("Logo image must be a PNG or JPG file.")
    if (img.width * img.height) > MAX_LOGO_PIXELS:
        raise ValueError("Logo image is too large (over 16 megapixels).")
    img = img.convert("RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG")  # Pillow PNG save carries no EXIF/metadata
    return buf.getvalue(), img.width, img.height


def convert_logo_upload(data: bytes, filename: str = "") -> tuple[bytes, int, int, str]:
    """Validate + convert an uploaded logo. Returns (png_bytes,
    width, height, detected_type). Raises ValueError on anything
    that is not a real PNG/JPG/SVG — including a renamed executable
    or a scripted SVG. The stored file is always a real PNG."""
    if not data:
        raise ValueError("Uploaded logo is empty.")
    if len(data) > MAX_LOGO_BYTES:
        raise ValueError("Logo is too big — max 2 MB.")
    kind = _detect_logo_type(data)
    if kind == "":
        raise ValueError("Logo must be a PNG, JPG or SVG file — this file is not one of those.")
    if kind == "svg":
        clean = _sanitise_svg(data)
        png = _svg_to_png(clean)
        try:
            from PIL import Image

            with Image.open(io.BytesIO(png)) as img:
                return png, img.width, img.height, "svg"
        except Exception as e:
            raise ValueError(f"SVG conversion produced an unreadable image: {e}") from e
    png, w, h = _raster_to_png(data)
    return png, w, h, kind


def upload_logo(user_email: str, plan, data: bytes, filename: str = "") -> dict:
    """Store a validated logo for the user (plan-gated, count-gated).
    Returns the public logo record. The default placement is
    top-right at 0.14 of the frame width — clear of the captions."""
    limits = brandkit_limits(plan)
    _require(plan, "logos", limits["logos"])
    state = _get_user(user_email)
    if len(state["logos"]) >= limits["logos"]:
        raise ValueError(
            f"Your {_plan_name(plan)} plan allows at most {limits['logos']} "
            f"brand logo(s) — delete one before uploading another, or upgrade.")
    png, w, h, _kind = convert_logo_upload(data, filename)
    user_dir = _user_dir(user_email)
    user_dir.mkdir(parents=True, exist_ok=True)
    logo_id = _new_id()
    path = user_dir / f"logo_{logo_id}.png"
    with open(path, "wb") as f:
        f.write(png)
    rec = {"id": logo_id, "filename": (filename or "logo.png")[:120],
           "path": str(path), "width": w, "height": h,
           "size_bytes": len(png), "corner": "top-right", "size": 0.14,
           "opacity": 1.0,
           "created_at": int(time.time())}
    # The default placement must itself clear the safe area.
    validate_logo_placement(rec["corner"], rec["size"], w, h)
    state["logos"].append(rec)
    _put_user(user_email, state)
    return _public_logo(rec)


def logo_path(user_email: str, logo_id: str | None = None) -> str | None:
    """Stored PNG path of the user's logo (first logo when no id is
    given), or None. The path is only ever one this module wrote."""
    state = _get_user(user_email)
    recs = state["logos"]
    if not recs:
        return None
    rec = next((r for r in recs if logo_id and r["id"] == logo_id),
               recs[0] if logo_id is None else None)
    if rec is None:
        return None
    path = rec.get("path") or ""
    return path if path and os.path.isfile(path) else None


def set_logo_settings(user_email: str, logo_id: str, settings: dict) -> dict:
    """Update a logo's corner/size/opacity. The new rect must clear
    the caption safe area. Returns the public logo record."""
    if not isinstance(settings, dict):
        raise ValueError("Logo settings must be an object.")
    state = _get_user(user_email)
    rec = next((r for r in state["logos"] if r["id"] == logo_id), None)
    if rec is None:
        raise ValueError(f"No logo with id {logo_id} on this account.")
    corner = str(settings.get("corner", rec["corner"]))
    size = settings.get("size", rec["size"])
    opacity = settings.get("opacity", rec["opacity"])
    validate_logo_placement(corner, size, int(rec["width"]), int(rec["height"]))
    rec["corner"] = corner
    rec["size"] = float(size)
    rec["opacity"] = _validate_opacity(opacity)
    _put_user(user_email, state)
    return _public_logo(rec)


def delete_logo(user_email: str, logo_id: str | None = None) -> dict:
    """Delete a logo (the given id, or the first one). Returns
    {deleted, logo_id}. Missing file / missing id is not an error."""
    state = _get_user(user_email)
    deleted = False
    logo_id_out = logo_id
    remaining = []
    for rec in state["logos"]:
        if (logo_id is None and not deleted) or rec["id"] == logo_id:
            deleted = True
            logo_id_out = rec["id"]
            try:
                os.unlink(rec["path"])
            except OSError:
                pass
            continue
        remaining.append(rec)
    state["logos"] = remaining
    _put_user(user_email, state)
    return {"deleted": deleted, "logo_id": logo_id_out}


# ---------------------------------------------------------------------------
# Custom fonts (plan-gated, fontTools-validated, glyph coverage)
# ---------------------------------------------------------------------------

_FONT_MAGIC = {
    b"\x00\x01\x00\x00": "ttf",  # TrueType
    b"true": "ttf",
    b"OTTO": "otf",
    b"wOF2": "woff2",
}
_FONT_SFNT = {"ttf": b"\x00\x01\x00\x00", "otf": b"OTTO", "woff2": b"wOF2"}


def _detect_font_type(data: bytes) -> str:
    for magic, kind in _FONT_MAGIC.items():
        if data[:len(magic)] == magic:
            return kind
    return ""


def validate_font(data: bytes, filename: str = "") -> dict:
    """Validate a font upload. Returns {format, family, cmap_size}.
    Raises ValueError on anything that is not a real font of the
    claimed type — a renamed executable, a corrupt file, or a font
    whose sfntVersion does not match its extension."""
    if not data:
        raise ValueError("Uploaded font is empty.")
    if len(data) > MAX_FONT_BYTES:
        raise ValueError("Font is too big — max 5 MB.")
    ext = (os.path.splitext(filename or "")[1] or "").lower().lstrip(".")
    if ext not in ("ttf", "otf", "woff2"):
        raise ValueError("Font must be a TTF, OTF or WOFF2 file.")
    detected = _detect_font_type(data)
    if detected == "":
        raise ValueError("This file is not a valid font — its contents do not match any font format.")
    if detected != ext:
        raise ValueError(
            f"This file is a {detected.upper()} font, not a {ext.upper()} file — "
            "rename it to match its real format and upload again.")
    try:
        from fontTools.ttLib import TTFont
    except ImportError as e:  # pragma: no cover
        raise ValueError("Font validation is unavailable on this server (fontTools is not installed).") from e
    try:
        font = TTFont(io.BytesIO(data), fontNumber=0)
    except Exception as e:
        raise ValueError(f"Font could not be opened — it is corrupt or not a real font: {e}") from e
    try:
        sfnt = font.sfntVersion
        if isinstance(sfnt, str):
            sfnt = sfnt.encode("latin-1")
        if bytes(sfnt) != _FONT_SFNT[detected]:
            raise ValueError("Font header does not match its claimed format.")
        cmap = font.getBestCmap() or {}
        if not cmap:
            raise ValueError("Font has no character map — it cannot render text.")
        family = ""
        try:
            name_table = font["name"]
            family = str(name_table.getDebugName(1) or name_table.getDebugName(16) or "")
        except Exception:  # noqa: BLE001 - family name is best-effort
            family = ""
        return {"format": detected, "family": family, "cmap_size": len(cmap)}
    finally:
        try:
            font.close()
        except Exception:  # noqa: BLE001
            pass


def check_font_coverage(font_path: str, text: str) -> dict:
    """Glyph-coverage check: using the font's cmap, which characters
    of ``text`` the font cannot render. Returns {missing, warning} —
    ``missing`` is the list of distinct missing characters, and
    ``warning`` names them (especially for Telugu/Hindi captions,
    where a Latin-only font silently drops whole words)."""
    text = text or ""
    if not text:
        return {"missing": [], "warning": None}
    try:
        from fontTools.ttLib import TTFont
    except ImportError as e:  # pragma: no cover
        raise ValueError("Font check is unavailable on this server (fontTools is not installed).") from e
    try:
        font = TTFont(font_path, fontNumber=0)
    except Exception as e:
        raise ValueError(f"Font could not be opened: {e}") from e
    try:
        cmap = font.getBestCmap() or {}
        missing = sorted({ch for ch in text if ord(ch) not in cmap and not ch.isspace()})
    finally:
        try:
            font.close()
        except Exception:  # noqa: BLE001
            pass
    warning = None
    if missing:
        shown = "".join(missing[:20])
        warning = (f"This font is missing {len(missing)} character(s) needed by "
                   f"this caption: {shown!r}. Text in those characters will not "
                   f"render — pick a font that covers the caption language.")
    return {"missing": missing, "warning": warning}


def upload_font(user_email: str, plan, data: bytes, filename: str = "") -> dict:
    """Store a validated font for the user (plan-gated, count-gated).
    Returns the public font record."""
    limits = brandkit_limits(plan)
    _require(plan, "fonts", limits["fonts"])
    state = _get_user(user_email)
    if len(state["fonts"]) >= limits["fonts"]:
        raise ValueError(
            f"Your {_plan_name(plan)} plan allows at most {limits['fonts']} "
            f"custom font(s) — delete one before uploading another, or upgrade.")
    info = validate_font(data, filename)
    user_dir = _user_dir(user_email)
    user_dir.mkdir(parents=True, exist_ok=True)
    font_id = _new_id()
    path = user_dir / f"font_{font_id}.{info['format']}"
    with open(path, "wb") as f:
        f.write(data)
    rec = {"id": font_id, "filename": (filename or f"font.{info['format']}")[:120],
           "path": str(path), "format": info["format"], "family": info.get("family", ""),
           "size_bytes": len(data), "created_at": int(time.time())}
    state["fonts"].append(rec)
    _put_user(user_email, state)
    return _public_font(rec)


def delete_font(user_email: str, font_id: str) -> dict:
    """Delete a custom font. Returns {deleted, font_id}."""
    state = _get_user(user_email)
    deleted = False
    remaining = []
    for rec in state["fonts"]:
        if rec["id"] == font_id:
            deleted = True
            try:
                os.unlink(rec["path"])
            except OSError:
                pass
            continue
        remaining.append(rec)
    state["fonts"] = remaining
    _put_user(user_email, state)
    return {"deleted": deleted, "font_id": font_id}


def font_path(user_email: str, font_id: str) -> str | None:
    """Stored path of one of the user's fonts, or None."""
    state = _get_user(user_email)
    for rec in state["fonts"]:
        if rec["id"] == font_id:
            path = rec.get("path") or ""
            return path if path and os.path.isfile(path) else None
    return None


# ---------------------------------------------------------------------------
# Templates + presets
# ---------------------------------------------------------------------------

def _resolve_caption_style(style: dict | None) -> dict:
    """Validate a template's caption style through the shared
    caption-style validator (same bounds as the admin style)."""
    from . import caption_style as caption_style_mod

    base = caption_style_mod.get_caption_style()
    merged = {**base, **(style or {})}
    return caption_style_mod.validate_style(merged)


def _resolve_colours(colours: dict | None, fallback: dict | None = None) -> dict:
    if colours is None:
        return dict(fallback or DEFAULT_COLOURS)
    return validate_colours({**(fallback or DEFAULT_COLOURS), **colours})


def create_template(user_email: str, plan, body: dict) -> dict:
    """Save {name, caption_style, crop_mode, colours, logo_id, font_id}
    as a user template (plan-gated, count-gated)."""
    limits = brandkit_limits(plan)
    _require(plan, "templates", limits["templates"])
    if not isinstance(body, dict):
        raise ValueError("Template must be an object.")
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Template needs a name (1-80 characters).")
    state = _get_user(user_email)
    if len(state["templates"]) >= limits["templates"]:
        raise ValueError(
            f"Your {_plan_name(plan)} plan allows at most {limits['templates']} "
            f"brand template(s) — delete one before saving another, or upgrade.")
    crop_mode = str(body.get("crop_mode") or "center")
    if crop_mode not in CROP_MODES:
        raise ValueError(f"Unknown crop mode: {crop_mode}.")
    logo_id = body.get("logo_id")
    if logo_id is not None and not any(r["id"] == logo_id for r in state["logos"]):
        raise ValueError(f"No logo with id {logo_id} on this account.")
    font_id = body.get("font_id")
    if font_id is not None and not any(r["id"] == font_id for r in state["fonts"]):
        raise ValueError(f"No font with id {font_id} on this account.")
    rec = {"id": _new_id(), "name": name,
           "caption_style": _resolve_caption_style(body.get("caption_style")),
           "crop_mode": crop_mode,
           "colours": _resolve_colours(body.get("colours"), state["colours"]),
           "logo_id": logo_id, "font_id": font_id, "preset_id": None,
           "created_at": int(time.time())}
    state["templates"].append(rec)
    _put_user(user_email, state)
    return _public_template(rec)


def delete_template(user_email: str, template_id: str) -> dict:
    """Delete a user template (also clears it as the default)."""
    state = _get_user(user_email)
    deleted = False
    remaining = []
    for rec in state["templates"]:
        if rec["id"] == template_id:
            deleted = True
            continue
        remaining.append(rec)
    state["templates"] = remaining
    if state.get("default_template_id") == template_id:
        state["default_template_id"] = None
    _put_user(user_email, state)
    return {"deleted": deleted, "template_id": template_id}


def set_default_template(user_email: str, template_id: str) -> dict:
    """Set a user's default template (a preset id or a saved template id)."""
    state = _get_user(user_email)
    if template_id not in _PRESETS_BY_ID and not any(
            r["id"] == template_id for r in state["templates"]):
        raise ValueError(f"No template or preset with id {template_id}.")
    state["default_template_id"] = template_id
    _put_user(user_email, state)
    return {"default_template_id": template_id}


def apply_template(user_email: str, template_id: str) -> dict:
    """Resolve a template (preset or saved) to the values a render
    uses: {caption_style, crop_mode, colours, logo_id, font_id}.
    A preset resolves from the shipped definitions; a saved template
    resolves from the store. Unknown ids raise ValueError."""
    state = _get_user(user_email)
    preset = _PRESETS_BY_ID.get(template_id)
    if preset is not None:
        return {"template_id": preset["id"], "name": preset["name"],
                "caption_style": _resolve_caption_style(preset["caption_style"]),
                "crop_mode": preset["crop_mode"],
                "colours": dict(preset["colours"]),
                "logo_id": None, "font_id": None, "preset_id": preset["id"]}
    rec = next((r for r in state["templates"] if r["id"] == template_id), None)
    if rec is None:
        raise ValueError(f"No template or preset with id {template_id}.")
    return {"template_id": rec["id"], "name": rec["name"],
            "caption_style": _resolve_caption_style(rec["caption_style"]),
            "crop_mode": rec["crop_mode"],
            "colours": dict(rec["colours"]),
            "logo_id": rec.get("logo_id"), "font_id": rec.get("font_id"),
            "preset_id": None}


def _spec_from_state(state: dict, logo_path_for, font_path_for, template_for) -> dict:
    """The render brand spec from one brand-kit state (per-user or
    per-workspace): default template resolved, plus the active logo,
    intro/outro and colours. Never raises — a missing piece just
    means 'no brand applied'; the render must never fail because of
    branding."""
    spec: dict = {"logo_path": None, "logo_corner": "top-right",
                  "logo_size": 0.14, "logo_opacity": 1.0,
                  "intro_path": None, "outro_path": None,
                  "colours": dict(DEFAULT_COLOURS),
                  "caption_style": None, "crop_mode": None,
                  "font_id": None, "font_path": None}
    try:
        spec["colours"] = dict(state["colours"])
        logos = state["logos"]
        if logos:
            rec = logos[0]
            path = rec.get("path") or ""
            if path and os.path.isfile(path):
                spec.update({"logo_path": path, "logo_corner": rec.get("corner", "top-right"),
                             "logo_size": float(rec.get("size", 0.14)),
                             "logo_opacity": float(rec.get("opacity", 1.0))})
        for kind in ("intro", "outro"):
            rec = state.get(kind)
            if isinstance(rec, dict):
                path = rec.get("path") or ""
                if path and os.path.isfile(path):
                    spec[f"{kind}_path"] = path
        default_id = state.get("default_template_id")
        if default_id:
            resolved = template_for(default_id)
            spec["caption_style"] = resolved["caption_style"]
            spec["crop_mode"] = resolved["crop_mode"]
            spec["colours"] = resolved["colours"]
            if resolved.get("font_id"):
                spec["font_id"] = resolved["font_id"]
                spec["font_path"] = font_path_for(resolved["font_id"])
            if resolved.get("logo_id"):
                lp = logo_path_for(resolved["logo_id"])
                if lp:
                    spec["logo_path"] = lp
                    logo_rec = next((r for r in logos if r["id"] == resolved["logo_id"]), None)
                    if logo_rec:
                        spec.update({"logo_corner": logo_rec.get("corner", "top-right"),
                                     "logo_size": float(logo_rec.get("size", 0.14)),
                                     "logo_opacity": float(logo_rec.get("opacity", 1.0))})
    except Exception:  # noqa: BLE001 - branding never breaks a render
        pass
    return spec


def default_brand_spec_for_render(user_email: str, plan=None, workspace_id: str | None = None) -> dict:
    """The brand spec the render path uses for this user: the default
    template (or preset) resolved, plus the active logo, intro/outro
    and colours. Never raises — a missing piece just means 'no brand
    applied'; the render must never fail because of branding. With
    workspace_id the WORKSPACE kit is applied instead of the acting
    member's personal kit (§5.6)."""
    if workspace_id:
        state = _get_ws(workspace_id)
        return _spec_from_state(
            state,
            lambda logo_id: workspace_logo_path(workspace_id, logo_id),
            lambda font_id: workspace_font_path(workspace_id, font_id),
            lambda template_id: apply_workspace_template(workspace_id, template_id))
    state = _get_user(user_email)
    return _spec_from_state(
        state,
        lambda logo_id: logo_path(user_email, logo_id),
        lambda font_id: font_path(user_email, font_id),
        lambda template_id: apply_template(user_email, template_id))


# ---------------------------------------------------------------------------
# Intro / outro (ffprobe-checked, max 5 s)
# ---------------------------------------------------------------------------

def _ffprobe(path: str) -> dict:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format",
         "-of", "json", path],
        capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise ValueError(f"ffprobe failed: {(r.stderr or '').strip()[:200]}")
    return json.loads(r.stdout or "{}")


def _video_stream(probe: dict) -> dict | None:
    for s in probe.get("streams", []):
        if s.get("codec_type") == "video":
            return s
    return None


def _audio_stream(probe: dict) -> dict | None:
    for s in probe.get("streams", []):
        if s.get("codec_type") == "audio":
            return s
    return None


def validate_brand_video(data: bytes, filename: str = "", kind: str = "intro") -> dict:
    """Validate an intro/outro upload (bytes). Returns
    {duration_sec, width, height, has_audio}. Raises ValueError when
    it is not an MP4/MOV, has no video stream, or is longer than 5 s."""
    if not data:
        raise ValueError(f"{kind.capitalize()} video is empty.")
    if len(data) > MAX_VIDEO_BYTES:
        raise ValueError(f"{kind.capitalize()} video is too big — max 100 MB.")
    ext = (os.path.splitext(filename or "")[1] or "").lower()
    if ext not in (".mp4", ".mov"):
        raise ValueError(f"{kind.capitalize()} must be an MP4 or MOV file.")
    # MP4/MOV magic: 'ftyp' at offset 4.
    if len(data) < 12 or data[4:8] != b"ftyp":
        raise ValueError(f"This file is not a real MP4/MOV video.")
    tmp = Path(f"/tmp/brandkit_{kind}_{uuid.uuid4().hex[:8]}{ext}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        probe = _ffprobe(str(tmp))
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"{kind.capitalize()} video could not be read: {e}") from e
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    v = _video_stream(probe)
    if v is None:
        raise ValueError(f"{kind.capitalize()} video has no video stream.")
    try:
        duration = float(probe.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ValueError(f"{kind.capitalize()} video has no readable duration.")
    if duration > MAX_INTRO_OUTRO_SEC:
        raise ValueError(
            f"{kind.capitalize()} is {duration:.1f}s — intros and outros must be "
            f"at most {MAX_INTRO_OUTRO_SEC:.0f} seconds.")
    return {"duration_sec": round(duration, 3),
            "width": int(v.get("width") or 0), "height": int(v.get("height") or 0),
            "has_audio": _audio_stream(probe) is not None}


def upload_brand_video(user_email: str, plan, data: bytes, filename: str = "",
                       kind: str = "intro") -> dict:
    """Store an intro or outro for the user (plan-gated). Replaces
    any previous one of the same kind. Returns the stored record."""
    if kind not in ("intro", "outro"):
        raise ValueError("kind must be 'intro' or 'outro'.")
    limits = brandkit_limits(plan)
    _require(plan, "intro_outro", 1 if limits["intro_outro"] else 0)
    info = validate_brand_video(data, filename, kind)
    state = _get_user(user_email)
    user_dir = _user_dir(user_email)
    user_dir.mkdir(parents=True, exist_ok=True)
    ext = (os.path.splitext(filename or "")[1] or ".mp4").lower()
    path = user_dir / f"{kind}{ext}"
    old = state.get(kind)
    if isinstance(old, dict) and old.get("path") and old["path"] != str(path):
        try:
            os.unlink(old["path"])
        except OSError:
            pass
    with open(path, "wb") as f:
        f.write(data)
    rec = {"kind": kind, "filename": (filename or f"{kind}{ext}")[:120],
           "path": str(path), "size_bytes": len(data),
           "duration_sec": info["duration_sec"], "width": info["width"],
           "height": info["height"], "has_audio": info["has_audio"],
           "created_at": int(time.time())}
    state[kind] = rec
    _put_user(user_email, state)
    return dict(rec)


def delete_brand_video(user_email: str, kind: str) -> dict:
    """Delete an intro or outro. Returns {deleted, kind}."""
    if kind not in ("intro", "outro"):
        raise ValueError("kind must be 'intro' or 'outro'.")
    state = _get_user(user_email)
    rec = state.get(kind)
    deleted = False
    if isinstance(rec, dict):
        deleted = True
        try:
            os.unlink(rec.get("path") or "")
        except OSError:
            pass
    state[kind] = None
    _put_user(user_email, state)
    return {"deleted": deleted, "kind": kind}


def normalise_brand_video(src: str, dst: str, ref_path: str) -> dict:
    """Normalise an intro/outro to the REFERENCE clip's dimensions
    and audio (scale/pad to the clip frame, resample audio to the
    clip's sample rate/channels, add silent audio when the brand
    clip has none so the concat keeps A/V in sync). The canonical
    Short frame is 1080x1920 — when the reference clip is 1080x1920
    that is exactly what comes out. Returns {width, height,
    duration_sec, has_audio}. Re-render only: the source clip is
    never re-transcribed, and this never touches the transcript."""
    probe = _ffprobe(ref_path)
    ref_v = _video_stream(probe)
    if ref_v is None:
        raise ValueError("Reference clip has no video stream.")
    w, h = int(ref_v.get("width") or 1080), int(ref_v.get("height") or 1920)
    ref_a = _audio_stream(probe)
    rate = "48000"
    channels = "stereo"
    if ref_a is not None:
        rate = str(ref_a.get("sample_rate") or "48000")
        channels = str(ref_a.get("channel_layout") or "stereo")
    src_probe = _ffprobe(src)
    src_v = _video_stream(src_probe)
    if src_v is None:
        raise ValueError("Brand video has no video stream.")
    try:
        duration = float(src_probe.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0 or duration > MAX_INTRO_OUTRO_SEC:
        raise ValueError("Brand video must be longer than 0s and at most 5s.")
    has_audio = _audio_stream(src_probe) is not None
    # Video: scale to cover the frame, crop to it (never stretched),
    # force the clip's fps when known.
    fps = ref_v.get("r_frame_rate") or ref_v.get("avg_frame_rate") or "30/1"
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,"
          f"crop={w}:{h},setsar=1,fps={fps},format=yuv420p")
    if has_audio:
        cmd = ["ffmpeg", "-y", "-i", src, "-vf", vf,
               "-af", f"aresample={rate}:ochl='{channels}'",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
               "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k",
               "-movflags", "+faststart", dst]
    else:
        # No audio in the brand clip: mix in silence at the clip's
        # rate/channels so the concat never drops the audio track.
        cmd = ["ffmpeg", "-y", "-i", src, "-f", "lavfi", "-i",
               f"anullsrc=r={rate}:cl={channels}",
               "-vf", vf, "-map", "0:v", "-map", "1:a",
               "-t", str(duration), "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "20", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", dst]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"Brand video normalisation failed: {ffmpeg_error_summary(r.stderr)}")
    return {"width": w, "height": h, "duration_sec": round(duration, 3),
            "has_audio": True}


# ---------------------------------------------------------------------------
# Brand post-process: logo overlay + intro/outro concat
# ---------------------------------------------------------------------------

def apply_brand_to_clip(rendered_clip_path: str, brand_spec: dict, out_path: str) -> dict:
    """Post-process ONE rendered clip with the user's brand, as a pure
    function render.py can call with one line:

        facts = brandkit_mod.apply_brand_to_clip(rendered, spec, branded_path)

    Steps: (1) normalise intro/outro to the clip's dims/audio and
    concat them around the clip (concat demuxer + re-encode, so A/V
    stay in sync); (2) overlay the user logo at its corner/size/
    opacity with an FFmpeg overlay filter — AFTER captions and the
    watermark, because the input is already rendered, so the logo
    sits on top; audio is copied untouched in that step. With no
    logo and no intro/outro the file is copied unchanged. The output
    is ffprobe-validated (video stream, duration ≈ clip + intro +
    outro, audio present when the clip had audio). Returns
    {width, height, duration_sec, size_bytes, has_audio,
    logo_applied, intro_applied, outro_applied}. Raises ValueError /
    RuntimeError on failure — the caller keeps the unbranded clip."""
    spec = brand_spec or {}
    clip = str(rendered_clip_path)
    if not os.path.isfile(clip):
        raise ValueError(f"Rendered clip not found: {clip}.")
    probe = _ffprobe(clip)
    v = _video_stream(probe)
    if v is None:
        raise ValueError("Rendered clip has no video stream.")
    clip_w, clip_h = int(v.get("width") or 0), int(v.get("height") or 0)
    try:
        clip_dur = float(probe.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        clip_dur = 0.0
    clip_has_audio = _audio_stream(probe) is not None

    logo_path = spec.get("logo_path")
    logo_applied = bool(logo_path and os.path.isfile(str(logo_path)))
    intro_path = spec.get("intro_path")
    outro_path = spec.get("outro_path")
    intro_ok = bool(intro_path and os.path.isfile(str(intro_path)))
    outro_ok = bool(outro_path and os.path.isfile(str(outro_path)))

    work = clip
    tmp_files: list[Path] = []
    try:
        # --- Step 1: intro/outro concat (re-encode, A/V in sync). ---
        if intro_ok or outro_ok:
            segments: list[str] = []
            expected_dur = clip_dur
            for kind, path in (("intro", intro_path), ("outro", outro_path)):
                if not path or not os.path.isfile(str(path)):
                    continue
                norm = Path(out_path).parent / f".brandkit_{kind}_{uuid.uuid4().hex[:8]}.mp4"
                norm.parent.mkdir(parents=True, exist_ok=True)
                info = normalise_brand_video(str(path), str(norm), clip)
                segments.append((kind, str(norm)))
                tmp_files.append(norm)
                expected_dur += float(info["duration_sec"])
            ordered = ([s for s in segments if s[0] == "intro"]
                       + [("clip", clip)]
                       + [s for s in segments if s[0] == "outro"])
            concat_list = Path(out_path).parent / f".brandkit_concat_{uuid.uuid4().hex[:8]}.txt"
            tmp_files.append(concat_list)
            with open(concat_list, "w", encoding="utf-8") as f:
                for _kind, p in ordered:
                    f.write(f"file '{p}'\n")
            concat_out = Path(out_path).parent / f".brandkit_concat_{uuid.uuid4().hex[:8]}.mp4"
            tmp_files.append(concat_out)
            cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
                   "-i", str(concat_list), "-c:v", "libx264", "-preset", "veryfast",
                   "-crf", "20", "-pix_fmt", "yuv420p"]
            if clip_has_audio or intro_ok or outro_ok:
                cmd += ["-c:a", "aac", "-b:a", "128k"]
            cmd += ["-movflags", "+faststart", str(concat_out)]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise RuntimeError(f"Brand intro/outro concat failed: {ffmpeg_error_summary(r.stderr)}")
            work = str(concat_out)
            clip_dur = expected_dur

        # --- Step 2: logo overlay (on top of everything rendered). ---
        if logo_applied:
            corner = str(spec.get("logo_corner") or "top-right")
            size_frac = float(spec.get("logo_size") or 0.14)
            opacity = float(spec.get("logo_opacity") or 1.0)
            if corner not in LOGO_CORNERS:
                raise ValueError(f"Unknown logo corner: {corner}.")
            if not (0.05 <= size_frac <= 0.30):
                raise ValueError("Logo size must be between 0.05 and 0.30 of the frame width.")
            if not (0.1 <= opacity <= 1.0):
                raise ValueError("Logo opacity must be between 0.1 and 1.")
            logo_w = max(2, int(round(size_frac * clip_w)))
            margin = 20
            ox = str(margin) if corner.endswith("left") else f"W-w-{margin}"
            oy = str(margin) if corner.startswith("top") else f"H-h-{margin}"
            filt = (f"[1:v]scale={logo_w}:-1:flags=lanczos,"
                    f"format=rgba,colorchannelmixer=aa={opacity}[logo];"
                    f"[0:v][logo]overlay=x={ox}:y={oy}:format=auto[vout]")
            cmd = ["ffmpeg", "-y", "-i", work, "-i", str(logo_path),
                   "-filter_complex", filt, "-map", "[vout]"]
            if clip_has_audio:
                cmd += ["-map", "0:a", "-c:a", "copy"]
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise RuntimeError(f"Brand logo overlay failed: {ffmpeg_error_summary(r.stderr)}")
        elif work != clip:
            import shutil

            shutil.copyfile(work, out_path)
        else:
            import shutil

            if os.path.abspath(work) != os.path.abspath(out_path):
                shutil.copyfile(work, out_path)

        # --- ffprobe-validate the output. ---
        out_probe = _ffprobe(out_path)
        out_v = _video_stream(out_probe)
        if out_v is None:
            raise RuntimeError("Branded clip has no video stream.")
        out_dur = float(out_probe.get("format", {}).get("duration") or 0)
        if clip_dur > 0 and abs(out_dur - clip_dur) > 0.6:
            raise RuntimeError(
                f"Branded clip is {out_dur:.1f}s, expected {clip_dur:.1f}s.")
        out_has_audio = _audio_stream(out_probe) is not None
        if clip_has_audio and not out_has_audio:
            raise RuntimeError("Branded clip lost its audio track.")
        return {
            "width": int(out_v.get("width") or 0),
            "height": int(out_v.get("height") or 0),
            "duration_sec": round(out_dur, 2),
            "size_bytes": os.path.getsize(out_path),
            "has_audio": out_has_audio,
            "logo_applied": logo_applied,
            "intro_applied": intro_ok,
            "outro_applied": outro_ok,
        }
    finally:
        for tmp in tmp_files:
            try:
                tmp.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Storage accounting + account deletion
# ---------------------------------------------------------------------------

def brandkit_usage(user_email: str) -> int:
    """Bytes of brand-kit files owned by this user (sum of their
    brandkit directory). The shared brandkit.json is not counted —
    it holds every user's records."""
    total = 0
    user_dir = _user_dir(user_email)
    try:
        if user_dir.is_dir():
            for p in user_dir.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    try:
                        total += p.stat().st_size
                    except OSError:
                        continue
    except OSError:
        pass
    return total


def delete_user_brandkit(user_email: str) -> dict:
    """Remove ALL of a user's brand assets (files + store record) —
    the hook account deletion calls. Returns {deleted_bytes,
    files_deleted}. Missing assets are not an error."""
    import shutil

    email = _norm_email(user_email)
    user_dir = _user_dir(email)
    freed = brandkit_usage(email)
    files_deleted = 0
    if user_dir.is_dir():
        try:
            files_deleted = sum(1 for _ in user_dir.rglob("*") if _.is_file())
            shutil.rmtree(user_dir)
        except OSError:
            pass
    store = _load_store()
    if email in store["users"]:
        del store["users"][email]
        _save_store(store)
    return {"deleted_bytes": freed, "files_deleted": files_deleted}


# ---------------------------------------------------------------------------
# APIRouter (coordinator wires it into main.py with
# app.include_router(brandkit_mod.router)).
# Identity is resolved through a deferred import of
# main._identity_email — the same pattern live_watch.py uses — so
# importing this module never imports main.py.
# ---------------------------------------------------------------------------

try:
    from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
    from fastapi.responses import FileResponse
    from pydantic import BaseModel

    router = APIRouter()

    def _current_user(x_user_email: str | None = Header(default=None, alias="X-User-Email"),
                      authorization: str | None = Header(default=None, alias="Authorization")) -> str:
        from .main import _identity_email

        return _identity_email(x_user_email, authorization)

    def _plan_for(email: str):
        from . import subscriptions as subscriptions_mod

        return subscriptions_mod.effective_plan(email)

    class ColoursBody(BaseModel):
        primary: str
        secondary: str
        caption_highlight: str

    class LogoSettingsBody(BaseModel):
        corner: str | None = None
        size: float | None = None
        opacity: float | None = None

    class TemplateBody(BaseModel):
        name: str
        caption_style: dict | None = None
        crop_mode: str = "center"
        colours: dict | None = None
        logo_id: str | None = None
        font_id: str | None = None

    class CoverageBody(BaseModel):
        font_id: str
        text: str

    def _brandkit_error(e: Exception) -> HTTPException:
        if isinstance(e, PermissionError):
            return HTTPException(status_code=403, detail=str(e))
        if isinstance(e, ValueError):
            return HTTPException(status_code=422, detail=str(e))
        return HTTPException(status_code=500, detail=str(e))

    @router.get("/api/brandkit")
    def api_get_brandkit(user_email: str = Depends(_current_user)) -> dict:
        return get_brandkit(user_email, _plan_for(user_email))

    @router.post("/api/brandkit/logo")
    async def api_upload_logo(file: UploadFile = File(...),
                              user_email: str = Depends(_current_user)) -> dict:
        data = await file.read()
        try:
            return upload_logo(user_email, _plan_for(user_email), data,
                               file.filename or "")
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.post("/api/brandkit/logo/settings")
    def api_logo_settings(body: LogoSettingsBody,
                          logo_id: str | None = None,
                          user_email: str = Depends(_current_user)) -> dict:
        state = _get_user(user_email)
        target = logo_id or (state["logos"][0]["id"] if state["logos"] else None)
        if target is None:
            raise HTTPException(status_code=404, detail="No logo uploaded yet.")
        try:
            return set_logo_settings(user_email, target,
                                     {k: v for k, v in body.model_dump().items()
                                      if v is not None})
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.delete("/api/brandkit/logo")
    def api_delete_logo(logo_id: str | None = None,
                        user_email: str = Depends(_current_user)) -> dict:
        return delete_logo(user_email, logo_id)

    @router.get("/api/brandkit/logo/file")
    def api_logo_file(user_email: str = Depends(_current_user)):
        """Serve the user's own logo PNG (owner-checked). The frontend
        uses this as the <img> src — the raw upload is never served."""
        path = logo_path(user_email)
        if not path or not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="No logo uploaded yet.")
        return FileResponse(path, media_type="image/png")

    @router.post("/api/brandkit/colours")
    def api_set_colours(body: ColoursBody,
                        user_email: str = Depends(_current_user)) -> dict:
        try:
            return {"colours": set_colours(user_email, body.model_dump())}
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.post("/api/brandkit/fonts")
    async def api_upload_font(file: UploadFile = File(...),
                              user_email: str = Depends(_current_user)) -> dict:
        data = await file.read()
        try:
            return upload_font(user_email, _plan_for(user_email), data,
                               file.filename or "")
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.delete("/api/brandkit/fonts/{font_id}")
    def api_delete_font(font_id: str,
                        user_email: str = Depends(_current_user)) -> dict:
        return delete_font(user_email, font_id)

    @router.post("/api/brandkit/fonts/coverage")
    def api_font_coverage(body: CoverageBody,
                          user_email: str = Depends(_current_user)) -> dict:
        path = font_path(user_email, body.font_id)
        if path is None:
            raise HTTPException(status_code=404, detail="No font with that id on this account.")
        try:
            return check_font_coverage(path, body.text)
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.get("/api/brandkit/presets")
    def api_list_presets(user_email: str = Depends(_current_user)) -> dict:
        return {"presets": list_presets()}

    @router.post("/api/brandkit/templates")
    def api_create_template(body: TemplateBody,
                            user_email: str = Depends(_current_user)) -> dict:
        try:
            return create_template(user_email, _plan_for(user_email), body.model_dump())
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.delete("/api/brandkit/templates/{template_id}")
    def api_delete_template(template_id: str,
                            user_email: str = Depends(_current_user)) -> dict:
        return delete_template(user_email, template_id)

    @router.post("/api/brandkit/templates/{template_id}/set-default")
    def api_set_default_template(template_id: str,
                                 user_email: str = Depends(_current_user)) -> dict:
        try:
            return set_default_template(user_email, template_id)
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.post("/api/brandkit/templates/{template_id}/apply")
    def api_apply_template(template_id: str,
                           user_email: str = Depends(_current_user)) -> dict:
        try:
            return apply_template(user_email, template_id)
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.post("/api/brandkit/intro")
    async def api_upload_intro(file: UploadFile = File(...),
                               user_email: str = Depends(_current_user)) -> dict:
        data = await file.read()
        try:
            return upload_brand_video(user_email, _plan_for(user_email), data,
                                      file.filename or "", "intro")
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.post("/api/brandkit/outro")
    async def api_upload_outro(file: UploadFile = File(...),
                               user_email: str = Depends(_current_user)) -> dict:
        data = await file.read()
        try:
            return upload_brand_video(user_email, _plan_for(user_email), data,
                                      file.filename or "", "outro")
        except Exception as e:
            raise _brandkit_error(e) from e

    @router.get("/api/brandkit/intro/file")
    def api_intro_file(user_email: str = Depends(_current_user)):
        """Serve the user's own intro clip (owner-checked)."""
        rec = _get_user(user_email).get("intro")
        path = rec.get("path") if isinstance(rec, dict) else None
        if not path or not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="No intro uploaded yet.")
        media = "video/quicktime" if str(path).lower().endswith(".mov") else "video/mp4"
        return FileResponse(path, media_type=media)

    @router.get("/api/brandkit/outro/file")
    def api_outro_file(user_email: str = Depends(_current_user)):
        """Serve the user's own outro clip (owner-checked)."""
        rec = _get_user(user_email).get("outro")
        path = rec.get("path") if isinstance(rec, dict) else None
        if not path or not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="No outro uploaded yet.")
        media = "video/quicktime" if str(path).lower().endswith(".mov") else "video/mp4"
        return FileResponse(path, media_type=media)

    @router.delete("/api/brandkit/intro")
    def api_delete_intro(user_email: str = Depends(_current_user)) -> dict:
        return delete_brand_video(user_email, "intro")

    @router.delete("/api/brandkit/outro")
    def api_delete_outro(user_email: str = Depends(_current_user)) -> dict:
        return delete_brand_video(user_email, "outro")

except ImportError:  # pragma: no cover - FastAPI is always present in the app
    router = None  # type: ignore[assignment]
