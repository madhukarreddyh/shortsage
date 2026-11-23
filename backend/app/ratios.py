"""Video aspect ratios for ShortSage.

Ratios live in ``backend/data/ratios.json`` (tracked config, like
plans.json — admins edit it via PATCH /api/admin/ratios/{id}).
The chosen ratio per clip lives in ``backend/data/clip_ratios.json``
(gitignored user data; in production it is a column on generated_clips).

Rules:
- DEFAULT is 9:16 (1080x1920, Shorts / Reels). A clip with no ratio
  chosen renders 9:16 — the user never has to pick anything.
- Plan gating is by ``min_plan``: 9:16 is on every plan; 16:9 and 1:1
  need Creator or above; 4:5 needs Studio Pro or above. A user on a
  lower plan asking for a locked ratio gets a 422 naming the plan they
  need — the frontend shows those ratios with a lock, but the server
  is the real gate (never trust frontend state).
- Exactly one ratio is the default. The default cannot be disabled —
  set another ratio as default first.
- Rendering (``build_ffmpeg_ratio_filter``): centre-crop the source to
  the target aspect, then scale DOWN to the target size — never upscale
  beyond the source. Output dimensions are forced even (H.264). Real
  FFmpeg rendering is Phase 4; this helper only builds the filter
  string the worker will use, so it is unit-testable now.
"""
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field, computed_field

from .plans import get_plan

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_RATIOS_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
RATIOS_PATH = DATA_DIR / "ratios.json"
CLIP_RATIOS_PATH = DATA_DIR / "clip_ratios.json"

DEFAULT_RATIO_ID = "9:16"

# Plan order for gating: a ratio whose min_plan is "creator" is open to
# creator, studio-pro and enterprise — never to starter.
PLAN_RANK = {"starter": 0, "creator": 1, "studio-pro": 2, "enterprise": 3}


class VideoRatio(BaseModel):
    id: str
    label: str
    width: int = Field(..., gt=0)
    height: int = Field(..., gt=0)
    is_default: bool = False
    enabled: bool = True
    min_plan: str = "starter"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def aspect(self) -> str:
        return self.id

    @computed_field  # type: ignore[prop-decorator]
    @property
    def plans_allowed(self) -> list[str]:
        rank = PLAN_RANK.get(self.min_plan, 0)
        return [slug for slug, r in PLAN_RANK.items() if r >= rank]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def min_plan_name(self) -> str:
        plan = get_plan(self.min_plan)
        return plan.name if plan else self.min_plan


class RatioUpdate(BaseModel):
    """Fields an admin may change. All optional; only given fields update."""
    label: str | None = Field(default=None, min_length=1, max_length=100)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    is_default: bool | None = None
    enabled: bool | None = None
    min_plan: str | None = None


_SEED: list[dict] = [
    {"id": "9:16", "label": "Shorts / Reels", "width": 1080, "height": 1920,
     "is_default": True, "enabled": True, "min_plan": "starter"},
    {"id": "16:9", "label": "YouTube", "width": 1920, "height": 1080,
     "is_default": False, "enabled": True, "min_plan": "creator"},
    {"id": "1:1", "label": "Feed", "width": 1080, "height": 1080,
     "is_default": False, "enabled": True, "min_plan": "creator"},
    {"id": "4:5", "label": "Feed portrait", "width": 1080, "height": 1350,
     "is_default": False, "enabled": True, "min_plan": "studio-pro"},
]


def _read_raw() -> list[dict]:
    if RATIOS_PATH.exists():
        with open(RATIOS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data["ratios"] if isinstance(data, dict) else data
    return [dict(x) for x in _SEED]


def load_ratios() -> list[VideoRatio]:
    return [VideoRatio(**x) for x in _read_raw()]


def load_enabled_ratios() -> list[VideoRatio]:
    return [x for x in load_ratios() if x.enabled]


def get_ratio(ratio_id: str) -> VideoRatio | None:
    ratio_id = (ratio_id or "").strip()
    for ratio in load_ratios():
        if ratio.id == ratio_id:
            return ratio
    return None


def get_default_ratio() -> VideoRatio:
    for ratio in load_ratios():
        if ratio.is_default and ratio.enabled:
            return ratio
    return get_ratio(DEFAULT_RATIO_ID) or load_ratios()[0]


def _save(ratios: list[VideoRatio]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "note": "Admin-editable video-ratio store. See docs/ARCHITECTURE.md (Video ratios). "
                "Default is 9:16 (Shorts / Reels); wider ratios are plan-gated via min_plan.",
        "ratios": [x.model_dump(exclude={"aspect", "plans_allowed", "min_plan_name"}) for x in ratios],
    }
    tmp = RATIOS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, RATIOS_PATH)


def update_ratio(ratio_id: str, body: RatioUpdate) -> VideoRatio | None:
    """Admin edit. Returns None for an unknown ratio id. Setting a new
    default unsets the previous one; disabling the default is a 422."""
    ratio_id = (ratio_id or "").strip()
    ratios = load_ratios()
    for i, ratio in enumerate(ratios):
        if ratio.id != ratio_id:
            continue
        changes = body.model_dump(exclude_unset=True)
        if changes.get("min_plan") is not None and changes["min_plan"] not in PLAN_RANK:
            raise ValueError(f"Unknown plan for min_plan: {changes['min_plan']}. Use starter, creator, studio-pro or enterprise.")
        if changes.get("is_default") is True:
            for other in ratios:
                other.is_default = False
        if changes.get("enabled") is False and ratio.is_default:
            raise ValueError("Cannot disable the default video ratio. Set another ratio as default first.")
        merged = ratio.model_dump(exclude={"aspect", "plans_allowed", "min_plan_name"})
        merged.update(changes)
        updated = VideoRatio(**merged)
        ratios[i] = updated
        _save(ratios)
        return updated
    return None


def validate_ratio_for_plan(ratio_id: str, plan_slug: str) -> tuple[bool, str]:
    """Return (ok, message). Unknown / disabled / plan-locked ratios fail
    (422 in the API) with a message naming the plan the user needs."""
    ratio = get_ratio(ratio_id)
    if ratio is None:
        return False, f"Unknown video ratio: {ratio_id}. Choose 9:16, 16:9, 1:1 or 4:5."
    if not ratio.enabled:
        return False, f"The {ratio.id} ({ratio.label}) ratio is disabled by the admin."
    plan = get_plan(plan_slug)
    if plan is None:
        return False, f"Unknown plan: {plan_slug}."
    if PLAN_RANK.get(plan_slug, 0) < PLAN_RANK.get(ratio.min_plan, 0):
        return False, (
            f"Your {plan.name} plan only includes the 9:16 Shorts / Reels ratio. "
            f"The {ratio.id} ({ratio.label}) ratio needs the {ratio.min_plan_name} plan or above. "
            f"Upgrade to unlock it."
        )
    return True, "OK"


# --- Chosen ratio per clip (user content) -----------------------------------

def _load_clip_ratios() -> dict:
    if CLIP_RATIOS_PATH.exists():
        try:
            with open(CLIP_RATIOS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {"clips": {}}
    return {"clips": {}}


def _save_clip_ratios(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CLIP_RATIOS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, CLIP_RATIOS_PATH)


def set_clip_ratio(clip_id: str, ratio_id: str, plan_slug: str) -> dict:
    """Store the chosen ratio for a clip, after plan validation.
    Raises ValueError (API maps to 422) for unknown / disabled /
    plan-locked ratios. The default is never stored — a clip with no
    entry simply renders 9:16."""
    ok, message = validate_ratio_for_plan(ratio_id, plan_slug)
    if not ok:
        raise ValueError(message)
    ratio = get_ratio(ratio_id)
    store = _load_clip_ratios()
    store["clips"][clip_id] = {"ratio": ratio.id, "width": ratio.width, "height": ratio.height}
    _save_clip_ratios(store)
    return {"clip_id": clip_id, "ratio": ratio.id, "label": ratio.label,
            "width": ratio.width, "height": ratio.height}


def ratio_for_clip(clip_id: str) -> dict:
    """The clip's chosen ratio, or the default 9:16 when none is chosen."""
    entry = _load_clip_ratios()["clips"].get(clip_id)
    if entry:
        ratio = get_ratio(entry["ratio"])
        if ratio is not None and ratio.enabled:
            return {"clip_id": clip_id, "ratio": ratio.id, "label": ratio.label,
                    "width": ratio.width, "height": ratio.height}
    default = get_default_ratio()
    return {"clip_id": clip_id, "ratio": default.id, "label": default.label,
            "width": default.width, "height": default.height, "is_default": True}


# --- Render spec: FFmpeg crop + scale, never upscale ------------------------

def _even(n: int) -> int:
    """Round down to the nearest even number (H.264 needs even dims)."""
    return n - (n % 2)


def build_ffmpeg_ratio_filter(ratio: VideoRatio, source_width: int, source_height: int,
                              center_x: float = 0.5) -> str:
    """Crop the source to the target aspect, then scale DOWN to the
    target size — never upscale beyond the source. Returns the
    FFmpeg filter string the Phase 4 worker puts in its filter chain
    (before subtitles / watermark), e.g. for a 1920x1080 source to 9:16:
    ``crop=606:1080:657:0,scale=606:1080`` — the vertical clip is only
    606px wide because the source simply has no more pixels to give.
    For a 3840x2160 source to 9:16: ``crop=1214:2160:1313:0,scale=1078:1920``
    (1078, not 1080 — dimensions are rounded down to even numbers).
    Same-aspect sources are not cropped at all (``scale=1920:1080``).

    ``center_x`` (0-1, default 0.5 = the old centre crop) is the
    Opus-style face centre: when the source is wider than the target,
    the crop window is centred on ``center_x`` of the source width
    instead of the middle, so an off-centre speaker stays in frame.
    Clamped to the source edges. Only the horizontal crop uses it —
    a vertical crop keeps the full width, so there is nothing to
    centre horizontally."""
    if source_width <= 0 or source_height <= 0:
        raise ValueError("Source dimensions must be positive.")
    target_w, target_h = ratio.width, ratio.height
    target_aspect = target_w / target_h
    source_aspect = source_width / source_height
    try:
        cx = max(0.0, min(1.0, float(center_x)))
    except (TypeError, ValueError):
        cx = 0.5
    if abs(source_aspect - target_aspect) < 1e-6:
        crop_w, crop_h, crop_x, crop_y = source_width, source_height, 0, 0
    elif source_aspect > target_aspect:
        # Source is wider: crop the width, keep the full height.
        # The crop window follows the face centre (default: middle).
        # No even-rounding on crop_x: the old centre crop is 657 on
        # 1920x1080, and existing tests + renders rely on that exact
        # value (odd offsets are fine for the crop filter).
        crop_h = source_height
        crop_w = _even(int(source_height * target_aspect))
        crop_x = max(0, min(source_width - crop_w, int(round(cx * source_width - crop_w / 2))))
        crop_y = 0
    else:
        # Source is taller: crop the height, keep the full width.
        crop_w = source_width
        crop_h = _even(int(source_width / target_aspect))
        crop_x, crop_y = 0, (source_height - crop_h) // 2
    scale = min(target_w / crop_w, target_h / crop_h, 1.0)
    out_w = _even(max(2, int(crop_w * scale)))
    out_h = _even(max(2, int(crop_h * scale)))
    if crop_w == source_width and crop_h == source_height:
        return f"scale={out_w}:{out_h}"
    return f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y},scale={out_w}:{out_h}"
